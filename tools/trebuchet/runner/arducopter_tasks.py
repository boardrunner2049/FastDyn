"""Measure individual AP_Scheduler callbacks on a Courbet mission using read-only telemetry."""

import argparse
import json
import os
import shutil
import struct
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path

from arducopter_bench import config_inputs, sha
from arducopter_mission import flight
from arducopter_training import (
    copy_cache,
    frozen_cache,
    instrument,
    qualified_immutable_firmware,
    trained_helper_spec_env,
    qemu_child,
    verify_restore,
    write_json,
)
from elftools.elf.elffile import ELFFile
from scopt.formats.artifact import verify_manifest
from scopt.helper_spec import HELPER_SPEC_ENV
from scopt.o4 import matches_o4_receipt
from scopt.run.restore_stats import restore_environment


def symbols(image, names):
    with image.open("rb") as f:
        table = ELFFile(f).get_section_by_name(".symtab")
        return {name: table.get_symbol_by_name(name)[0]["st_value"] for name in names}


EXPRESSIONS = {
    "tick": "&copter.scheduler._tick_counter",
    "task": "&utilInstance.persistent_data.scheduler_task",
    "current": "&ch0.rlist.current",
    "main": "&daemon_task",
    "last": "&copter.scheduler._last_run",
    "n": "&copter.scheduler._num_tasks",
    "vehicle": "&copter.scheduler._vehicle_tasks",
    "common": "&copter.scheduler._common_tasks",
    "nv": "&copter.scheduler._num_vehicle_tasks",
    "nc": "&copter.scheduler._num_common_tasks",
    "stride": "sizeof(AP_Scheduler::Task)",
    "name": "&((AP_Scheduler::Task*)0)->name",
    "priority": "&((AP_Scheduler::Task*)0)->priority",
}
ANCHORS = (
    "copter",
    "ch0",
    "_ZL12utilInstance",
    "_ZL11daemon_task",
    "_ZN6Copter15scheduler_tasksE",
    "_ZN10AP_Vehicle15scheduler_tasksE",
)


def layout(debug):
    cmd = ["gdb", "-q", "-nx", "-batch", str(debug)]
    for key, expr in EXPRESSIONS.items():
        cmd += ["-ex", f'printf "{key} 0x%lx\\n", (unsigned long)({expr})']
    out = subprocess.check_output(cmd, text=True)
    offsets = {
        k: int(v, 0)
        for line in out.splitlines()
        if line and line.split()[0] in EXPRESSIONS
        for k, v in [line.split()]
    }
    if offsets.keys() != EXPRESSIONS.keys():
        raise ValueError("missing ArduCopter DWARF scheduler fields")
    return offsets


def qemu_layout(qemu, envlayout):
    d = json.loads(envlayout.read_bytes())
    if d["exe_sha256"] != "sha256:" + sha(qemu):
        raise ValueError("QEMU and architectural layout have different hashes")
    f = {s["name"]: s for s in d["fields"]}
    irq = f["v7m.exception"]
    if irq["size"] != 4:
        raise ValueError("unexpected Cortex-M exception field")
    return (
        symbols(qemu, ["cpus_queue"])["cpus_queue"],
        d["env_offset_in_cpu"] + irq["off"],
        d["env_offset_in_cpu"] + f["cpu.thread_id"]["off"],
    )


def task_names(image, ram, base, cfg):
    with image.open("rb") as obj, ram.open("rb") as backing:
        elf = ELFFile(obj)
        loads = list(elf.iter_segments("PT_LOAD"))
        ram_size = os.fstat(backing.fileno()).st_size

        def read(addr, size):
            if base <= addr and addr + size <= base + ram_size:
                backing.seek(addr - base)
                return backing.read(size)
            for segment in loads:
                off = addr - segment["p_vaddr"]
                if 0 <= off <= segment["p_filesz"] - size:
                    obj.seek(segment["p_offset"] + off)
                    return obj.read(size)
            raise ValueError(f"unmapped task table address {addr:#x}")

        def scalar(field, size):
            return int.from_bytes(read(cfg[field], size), "little")

        tasks = []
        for order, (key, n) in enumerate((("vehicle", "nv"), ("common", "nc"))):
            pointer = scalar(key, 4)
            for seq in range(scalar(n, 1)):
                at = pointer + seq * cfg["stride"]
                name = int.from_bytes(read(at + cfg["name"], 4), "little")
                text = read(name, 128).split(b"\0", 1)[0].decode("ascii")
                if not text or not text.isprintable():
                    raise ValueError("invalid task name")
                tasks.append((read(at + cfg["priority"], 1)[0], order, seq, text))
        if len(tasks) != scalar("n", 1):
            raise ValueError("inconsistent task tables")
        return [t[-1] for t in sorted(tasks)]


class Observer:
    def __init__(self, binary, qemu, host, ram, base, fields, output, cpu, step, seed, image):
        self.binary, self.qemu, self.host = binary, qemu, host
        self.ram, self.base, self.fields = ram, base, fields
        self.output, self.cpu, self.step, self.seed = output, cpu, step, seed
        self.child = None
        self.image = image
        self.names = None

    def mark(self, key, supervisor):
        if key == "landing":
            self.stop()
            self.names = task_names(self.image, self.ram, self.base, self.fields)
        if key != "mission_start":
            return
        proc = qemu_child(supervisor, self.qemu)
        queue, irq, tid_off = self.host
        with self.qemu.open("rb") as stream:
            pie = ELFFile(stream)["e_type"] == "ET_DYN"
        mappings = [line.split(maxsplit=5) for line in (proc / "maps").read_text().splitlines()]
        starts = [
            int(row[0].split("-")[0], 16)
            for row in mappings
            if len(row) == 6 and row[-1] == str(self.qemu) and int(row[2], 16) == 0
        ]
        if len(starts) != 1:
            raise ValueError("cannot identify mission QEMU image")
        with ExitStack() as files:
            mem = files.enter_context((proc / "mem").open("rb", buffering=0))
            ram = files.enter_context(self.ram.open("rb", buffering=0))
            (cpu,) = struct.unpack("<Q", os.pread(mem.fileno(), 8, queue + (starts[0] if pie else 0)))
            if not cpu:
                raise ValueError("mission vCPU unavailable")
            (tid,) = struct.unpack("<i", os.pread(mem.fileno(), 4, cpu + tid_off))
            self.schedstat = proc / "task" / str(tid) / "schedstat"
            stat = files.enter_context(self.schedstat.with_name("stat").open("rb", buffering=0))
            self.host_start = [time.monotonic_ns(), *map(int, self.schedstat.read_text().split())]
            mem.seek(cpu + irq)
            out = files.enter_context(self.output.open("w"))
            args = [
                ram.fileno(),
                mem.fileno(),
                self.cpu,
                self.base,
                *(self.fields[k] for k in ("tick", "task", "current", "main", "last", "n")),
                self.step,
                100000,
                self.seed,
                stat.fileno(),
            ]
            self.child = subprocess.Popen(
                [self.binary, *map(str, args)],
                pass_fds=(ram.fileno(), mem.fileno(), stat.fileno()),
                stdout=out,
            )

    def reap(self):
        if self.child is None:
            return None
        child, self.child = self.child, None
        if child.poll() is None:
            child.terminate()
        try:
            return child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
            raise

    def stop(self):
        try:
            host_end = [time.monotonic_ns(), *map(int, self.schedstat.read_text().split())]
        finally:
            status = self.reap()
        if status != 0:
            raise ValueError("task observer failed")
        keys = ("wall_ns", "running_ns", "runnable_wait_ns", "timeslices")
        elapsed = [b - a for a, b in zip(self.host_start, host_end, strict=True)]
        write_json(self.output.with_name("vcpu.json"), dict(zip(keys, elapsed, strict=True)))


def build_meter(meter):
    subprocess.run(
        [
            "cc",
            "-O2",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            str(Path(__file__).with_name("arducopter_task_meter.c")),
            "-o",
            str(meter),
        ],
        check=True,
    )


def run(args):
    args.training = args.training.resolve(strict=True)
    args.repo = args.repo.resolve(strict=True)
    if args.blocks < 2:
        raise ValueError("a paired campaign requires at least two complete blocks")
    if args.observer_cpu in os.sched_getaffinity(0):
        raise ValueError("pin the flight and observer to separate CPUs")
    configs = [args.o0_config, args.firmware_config, args.training / "warm.toml", args.training / "warm.toml"]
    configs = [p.resolve(strict=True) for p in configs]
    fields = layout(args.debug)
    reference = symbols(args.debug, ANCHORS)

    inputs = [config_inputs(cfg, args.repo) for cfg in configs]
    if any(contract != inputs[0][2] for _, _, contract in inputs):
        raise ValueError("the flight clock, firmware runtime or plant differs between arms")
    if (
        sha(inputs[0][1]) != sha(args.debug)
        or inputs[0][1] == inputs[1][1]
        or any(image != inputs[1][1] for _, image, _ in inputs[2:])
        or any("supercache" in doc["Machine"] for doc, _, _ in inputs[:2])
    ):
        raise ValueError("expected plain O0 plus three matching FirmBOLT guest arms")
    if any(symbols(image, ANCHORS) != reference for _, image, _ in inputs):
        raise ValueError("scheduler data symbols differ from the debug ELF")
    qemu = Path(inputs[0][0]["Machine"]["qemu_path"]).resolve()
    host = qemu_layout(qemu, args.envlayout)
    receipt = json.loads((args.training / "optimization.json").read_bytes())
    if receipt["status"] != "published" or receipt["downgraded"] or not matches_o4_receipt(receipt["o4"], "irq"):
        raise ValueError("expected a published IRQ-compatible O4 cache")
    helper_env = trained_helper_spec_env(receipt)
    if not json.loads((args.training / "optimized-flight/result.json").read_text())["valid"]:
        raise ValueError("the trained cache must pass its qualification flight")
    immutable = qualified_immutable_firmware(args.training) and not args.verify_guest_code
    artifact = Path(receipt["artifact_dir"])

    if verify_manifest(artifact):
        raise ValueError("invalid scopt manifest")
    source = args.training / "ordinary.sc"
    sidecar = args.training / "ordinary.sc.fastdyn.json"
    active = Path(inputs[2][0]["Machine"]["supercache"])
    active = active.resolve()
    if not active.is_relative_to(args.training) or active == source.resolve():
        raise ValueError("expected private cache staging")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    meter = output / "meter"
    build_meter(meter)
    labels = ("fastdyn-o0", "firmbolt", "warm", "scopt")
    provenance = {
        "artifact": receipt["artifact_id"],
        "immutable_firmware": immutable,
        "helper_spec": receipt.get("o4", {}).get("helper_spec", {}).get("enabled", False),
        "planned_blocks": args.blocks,
        "qemu_sha256": inputs[0][2]["qemu_sha256"],
        "plugin_sha256": inputs[0][2]["plugin_sha256"],
        "o0_sha256": sha(inputs[0][1]),
        "firmbolt_sha256": sha(inputs[1][1]),
    }
    cases = []
    names = None
    with frozen_cache(args.training.resolve(), active):
        for block in range(args.blocks):
            sequence = [(x + block) % 4 for x in (0, 1, 3, 2)]
            if block // 4 % 2:
                sequence.reverse()
            for ix in sequence:
                label = labels[ix]
                d = output / f"block-{block + 1:02d}-{label}"
                doc, image, _ = inputs[ix]
                bank = doc["Memory"]["main"]
                ram = Path(bank["memory_file"])
                base = (
                    int(bank["base_address"], 0)
                    if isinstance(bank["base_address"], str)
                    else bank["base_address"]
                )
                env = {HELPER_SPEC_ENV: "off"}
                if ix >= 2:
                    copy_cache(source if ix == 2 else artifact / "cache.sc", active)
                    shutil.copyfile(sidecar, active.with_suffix(".sc.fastdyn.json"))
                    env = restore_environment(d / "restore.json", immutable_firmware=immutable) | helper_env
                # Interleave two independent observer sampling densities across the paired blocks.
                step = (3500, 7000)[block % 2]
                obs = Observer(
                    meter,
                    qemu,
                    host,
                    ram,
                    base,
                    fields,
                    d / "tasks.json",
                    args.observer_cpu,
                    step,
                    90431 + block * 101 + ix,
                    image,
                )
                try:
                    with instrument(**env):
                        flight_result = flight(configs[ix], args.repo, args.work, d, on_mark=obs.mark)
                finally:
                    obs.reap()
                if not flight_result["valid"]:
                    raise ValueError(f"invalid mission {d}")
                if ix >= 2:
                    verify_restore(d / "restore.json", immutable_firmware=immutable)
                m = json.loads((d / "tasks.json").read_text())
                current_names = obs.names
                if names is None:
                    names = current_names
                if current_names != names or len(names) != len(m["tasks"]):
                    raise ValueError("scheduler task identities changed")
                cases.append(dict(block=block + 1, arm=label, step_ns=step, **m))
                pending = output / ".cases.json.partial"
                write_json(pending, {**provenance, "names": names, "cases": cases})
                pending.replace(output / "cases.json")
                print(
                    block + 1,
                    label,
                    m["kept_ticks"],
                    "/",
                    m["observed_ticks"],
                    sum(v["calls"] for v in m["tasks"]),
                    flush=True,
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("o0-config", "firmware-config", "training", "debug", "repo", "envlayout", "work", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--blocks", default=8, type=int)
    parser.add_argument("--observer-cpu", required=True, type=int)
    parser.add_argument("--verify-guest-code", action="store_true",
                        help="Restore with guest-code checks even for an immutable-qualified cache.")
    run(parser.parse_args())
