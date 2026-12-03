"""Measure a dynamic ARM call/return lookup loop on two symbol-compatible FastDyn QEMUs."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import select
import statistics
import subprocess
import tempfile
import time

from fixture import LAYOUTS, assemble_guest


def phase(proc, marker):
    deadline = time.monotonic() + 30
    data = bytearray()
    while marker not in data:
        timeout = max(0, deadline - time.monotonic())
        if not select.select([proc.stdout], [], [], timeout)[0]:
            raise TimeoutError(f"guest missed {marker!r}: {data[-250:]!r}")
        chunk = os.read(proc.stdout.fileno(), 4096)
        if not chunk or b"LOOP-FAIL" in data:
            raise RuntimeError(f"guest stopped before {marker!r}: {data[-250:]!r}")
        data.extend(chunk)


def release_read(proc):
    proc.stdin.write(b"x")
    proc.stdin.flush()


def vcpu_running_time(task):
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        if (task / "stat").read_bytes().rsplit(b") ", 1)[1][:1] in (b"S", b"D"):
            return int((task / "schedstat").read_text().split()[0])
    raise TimeoutError("vCPU did not block in semihosting SYS_READ")


def lookup_environment(mode, replay=None):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("QEMU_SC", "QEMU_TB", "QEMU_TCG_HELPER"))}
    env.update(QEMU_TB_DIRECT_BL="on", QEMU_TCG_HELPER_SPECIALIZE="on",
               QEMU_TB_FIRMWARE_INDEX=mode)
    env.update(replay or {})
    return env


def lookup_command(qemu, elf, cache=None):
    accelerator = "tcg,thread=single,tb-size=32"
    if cache is not None:
        accelerator += f",supercache={cache}"
    return [qemu, "-name", "lookup-bench,debug-threads=on",
            "-M", "cortexm,memory-backend=ram0", "-cpu", "cortex-m4", "-m", "32M",
            "-object", "memory-backend-ram,id=ram0,size=32M",
            "-global", "cortexm-soc.ram_baseaddr0=0x20000000",
            "-global", "armv7m.init-nsvtor=0x08004000", "-display", "none",
            "-serial", "none", "-monitor", "none", "-icount", "shift=4,sleep=off,align=off",
            "-semihosting-config", "enable=on,target=native", "-accel", accelerator,
            "-kernel", elf]


def sample(qemu, elf, mode, *, cache=None, replay=None):
    argv = ["setarch", "x86_64", "-R", *lookup_command(qemu, elf, cache)]
    env = lookup_environment(mode, replay)
    with subprocess.Popen(argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT) as proc:
        try:
            phase(proc, b"TABLE-INIT")
            release_read(proc)
            phase(proc, b"LOOP-READY")
            tasks = Path(f"/proc/{proc.pid}/task")
            cpu, = [t for t in tasks.iterdir()
                    if (t / "comm").read_text().strip() in ("CPU 0/TCG", "ALL CPUs/TCG")]
            if os.sched_getaffinity(int(cpu.name)) != os.sched_getaffinity(0):
                raise RuntimeError("vCPU and sampler affinity differ")
            begin = vcpu_running_time(cpu)
            release_read(proc)
            phase(proc, b"LOOP-DONE")
            elapsed = vcpu_running_time(cpu) - begin
            release_read(proc)
            if proc.wait(timeout=3) != 0:
                raise RuntimeError("guest exit code indicates failure")
            return elapsed
        finally:
            if proc.poll() is None:
                proc.kill()


def prepare_replays(ref, alt, elf, cache_mode):
    if cache_mode == "none":
        return {}
    starts = {}
    for line in subprocess.check_output(["arm-none-eabi-nm", elf], text=True).splitlines():
        address, _, name = line.split()
        starts[name] = int(address, 16)
    entries = (starts["source"], starts["jump0" if "jump0" in starts else "target"])
    ranges = ",".join(f"{address:x}-{address + 2:x}" for address in entries)
    replays = {}
    for arm, qemu in (("control", ref), ("candidate", alt)):
        for index in ("on", "off"):
            cache = elf.parent / f"{arm}-{index}.sc"
            producer = {}
            if cache_mode in ("exact-pc", "sealed-icount"):
                producer = {"QEMU_SCOPT_SEALED_RANGES": ranges,
                            "QEMU_SCOPT_SEALED_TRACE": str(cache.with_suffix(".trace"))}
            sample(qemu, elf, index, cache=cache, replay=producer)
            replay = producer
            if cache_mode == "sealed-icount":
                replay = {"QEMU_SC_SEALED": "icount", "QEMU_SC_IMMUTABLE_FIRMWARE": "1"}
            stats = cache.with_suffix(".json")
            sample(qemu, elf, index, cache=cache, replay=replay | {"QEMU_SC_V7_STATS": str(stats)})
            observed = json.loads(stats.read_bytes())["sealed_runtime"]
            expected = "icount" if cache_mode == "sealed-icount" else "off"
            if observed != expected:
                raise ValueError(f"expected {expected} replay, QEMU reported {observed}")
            replays[arm, index] = {"cache": cache, "replay": replay}
    return replays


def compare(ref, alt, elf, cache_mode="none"):
    replays = prepare_replays(ref, alt, elf, cache_mode)
    runs = []
    for block in range(16):
        modes = ("on", "off") if block % 4 in (0, 3) else ("off", "on")
        for j, mode in enumerate(modes):
            arms = [("control", ref), ("candidate", alt)]
            if (block + j) % 2:
                arms.reverse()
            row = {name: sample(qemu, elf, mode, **replays.get((name, mode), {})) for name, qemu in arms}
            runs.append(dict(block=block + 1, index=mode, **row))
    return runs


def paired_gain(log_ratios):
    mean = statistics.mean(log_ratios)
    # Two-sided 95% t interval for the 16 independent paired blocks.
    half_width = 2.13145 * statistics.stdev(log_ratios) / 4
    return [100 * math.expm1(x) for x in (mean, mean - half_width, mean + half_width)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("control", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--cpu", type=int, required=True)
    parser.add_argument("--layout", choices=LAYOUTS, default="alternating-2")
    parser.add_argument("--iterations", type=int)
    parser.add_argument("--cache-mode", choices=("none", "ordinary", "exact-pc", "sealed-icount"), default="none")
    args = parser.parse_args()
    if args.iterations is not None and not 1 <= args.iterations <= 0x7fffffff:
        parser.error("--iterations must be between 1 and 2147483647")
    os.sched_setaffinity(0, {args.cpu})
    images = [image.resolve(strict=True) for image in (args.control, args.candidate)]
    with tempfile.TemporaryDirectory() as tmp:
        elf = Path(tmp) / "lookup.elf"
        iterations = assemble_guest(elf, args.layout, args.iterations)
        samples = compare(*images, elf, args.cache_mode)
        sums = {mode: [math.log(r["control"] / r["candidate"]) for r in samples if r["index"] == mode]
                for mode in ("on", "off")}
        estimates = {key: paired_gain(seq) for key, seq in sums.items()}
        estimates["interaction"] = paired_gain([a - b for a, b in zip(sums["on"], sums["off"])])
        digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
        print(json.dumps(dict(control_sha256=digest(images[0]), candidate_sha256=digest(images[1]),
                              guest_sha256=digest(elf), iterations=iterations, layout=args.layout, cache_mode=args.cache_mode, cpu=args.cpu,
                              gain_low_high_pct=estimates, pairs_running_ns=samples), indent=2))


if __name__ == "__main__":
    main()
