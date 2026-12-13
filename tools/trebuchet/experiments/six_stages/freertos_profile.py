"""Collect training profiles for the archived December 5 --emulator-profile experiment."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

root = Path(os.environ["GUEST_WORK"]).resolve()
F = Path(os.environ["FASTDYN_SRC"]).resolve()
E = Path(os.environ["EVAL_ROOT"]).resolve()
full = E / "freertos-full"
frames = E / "frames"
py = F / "fastdyn-env/bin/python"
tools = root / "profiler"
workloads = ("compute", "kernbench", "algobench", "libbench", "fwbench")


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def collect(name, number):
    d = root / name / f"train-{number}"
    d.mkdir(parents=True, exist_ok=True)
    path = frames / "inputs/train" / name / f"train-{number}.bin"
    elf = frames / name / "fw/O0/RTOSDemo.out"
    expected = json.loads(
        (
            E / "stock-train.json"
        ).read_text()
    )["workloads"][name]
    assert expected["firmware_sha256"] == sha(elf)
    expected = expected["inputs"][str(number)]
    assert sha(path) == expected["sha256"]
    doc = json.loads((full / name / "launch/launch.json").read_text())
    argv = doc["argv"].copy()
    assert str(elf) == argv[argv.index("-kernel") + 1]
    assert not any(arg == "-icount" for arg in argv)
    argv[argv.index("-accel") + 1] = "tcg"
    argv[argv.index("-qmp") + 1] = f"unix:{d}/qmp,server,nowait"
    for i, arg in enumerate(argv):
        if arg.startswith("memory-backend-file,"):
            key = re.search(r",id=([^,]+)", arg)[1]
            dest = d / (key + ".ram")
            if key == "input":
                dest.write_bytes(path.read_bytes())
                size = 1 << 20
            elif key == "ram0":
                dest.write_bytes(b"")
                size = 8 << 20
            else:
                raise ValueError(arg)
            with dest.open("ab") as fp:
                fp.truncate(size)
            argv[i] = re.sub(r"mem-path=[^,]+", "mem-path=" + str(dest), arg)
    addrs = subprocess.check_output(
        ["arm-none-eabi-nm", "--defined-only", elf], text=True
    )
    stop = int(re.search(r"^([0-9a-f]+) T vComputeDone$", addrs, re.M)[1], 16) & ~1
    prof = d / "raw.tbprof"
    preagg = d / "train.preagg"
    argv += ["-plugin", f"{tools}/libtbprof.so,out={prof},stop={stop:#x}"]
    env = dict(os.environ, **doc["env_set"])
    env["FASTDYN_WORK_DIR"] = str(d)
    env["FASTDYN_TIMING"] = "0"
    env["FASTDYN_TIMING_ECHO"] = "0"
    env["FASTDYN_TIMING_FILE"] = str(d / "timing.jsonl")
    with (d / "stdout.log").open("w") as log:
        run = subprocess.run(
            argv, env=env, cwd=d, stdout=log, stderr=subprocess.STDOUT, timeout=600
        )
    run.check_returncode()
    logs = (d / "stdout.log").read_text()
    words = [
        int(w, 16) for w in re.findall(r"^Reg \d+:\s*0x([a-fA-F0-9]+)", logs, re.M)
    ]
    if words != expected["words"]:
        raise ValueError(
            f"{name}/{number}: {len(words)} words, expected {expected['words']}: {logs[-300:]}"
        )
    counts = subprocess.check_output(
        [py, tools / "tbprof2bolt.py", prof, preagg], text=True
    ).strip()
    assert preagg.stat().st_size > 0 and prof.stat().st_size > 0
    info = dict(
        workload=name,
        split="train",
        input=str(path),
        input_sha256=sha(path),
        elf_sha256=sha(elf),
        stop=f"{stop:#x}",
        words=words,
        raw_sha256=sha(prof),
        preagg_sha256=sha(preagg),
        converter=counts,
        argv=argv,
        env_set={k: env[k] for k in doc["env_set"]},
        exit_code=run.returncode,
    )
    (d / "receipt.json").write_text(json.dumps(info, indent=2) + "\n")
    return info


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--workloads", nargs="+", default=workloads, choices=workloads)
    cli.add_argument(
        "--numbers", nargs="+", type=int, default=[1, 2, 3], choices=[1, 2, 3]
    )
    cli.add_argument("--jobs", type=int, default=3)
    opts = cli.parse_args()
    with ThreadPoolExecutor(max_workers=opts.jobs) as pool:
        output = [
            pool.submit(collect, w, n) for w in opts.workloads for n in opts.numbers
        ]
        for future in output:
            info = future.result()
            print(info["workload"], info["input"], info["converter"], flush=True)
    for name in opts.workloads:
        if sorted(opts.numbers) != [1, 2, 3]:
            continue
        d = root / name
        with (d / "run.preagg").open("wb") as merged:
            for n in range(1, 4):
                merged.write((d / f"train-{n}" / "train.preagg").read_bytes())
