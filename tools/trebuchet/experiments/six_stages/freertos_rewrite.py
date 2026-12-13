"""Build and qualify the five FreeRTOS guests with FirmBOLT -O4-emu."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

root = Path(os.environ["GUEST_WORK"]).resolve()
e = Path(os.environ["EVAL_ROOT"]).resolve()
f = Path(os.environ["FASTDYN_SRC"]).resolve()
fb = Path(os.environ["FIRMBOLT_SRC"]).resolve()
native = Path(os.environ["FIRMBOLT_BOLT"]).resolve()
tool_dir = f / "tools/trebuchet/lib"
py = f / "fastdyn-env/bin/python"
sys.path.insert(0, str(f / "tools/trebuchet/experiments/o4_fixed_point"))
sys.path.insert(0, str(tool_dir))
import stock_oracle
from firmbolt_guest import verify_emu_guest


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def emit(p, obj):
    p.write_text(json.dumps(obj, indent=2) + "\n")


def nm(elf):
    listing = subprocess.check_output(
        ["arm-none-eabi-nm", "--defined-only", elf], text=True
    )
    return {
        n: int(addr, 16) & ~1
        for addr, n in re.findall(r"^([0-9a-f]+) [Tt] (\S+)$", listing, re.M)
    }


def validate(name, elf, directory, number, oracle):
    doc = json.loads((e / "freertos-full" / name / "launch/launch.json").read_text())
    path = e / "frames/inputs/train" / name / f"train-{number}.bin"
    reference = oracle["inputs"][str(number)]
    want = reference["words"]
    if reference["sha256"] != digest(path):
        raise ValueError(f"{name}/{number}: training input differs from the stock oracle")
    private = directory / f"qualify-{number}"
    private.mkdir(exist_ok=True)
    argv = doc["argv"].copy()
    argv[argv.index("-kernel") + 1] = str(elf)
    argv[argv.index("-accel") + 1] = "tcg"
    argv[argv.index("-qmp") + 1] = f"unix:{private}/qmp,server,nowait"
    pluginidx = argv.index("--plugin") + 1
    argv[pluginidx] = re.sub(
        r",virtual=[^,]+",
        ",virtual=" + str(directory / "virtuals.txt"),
        argv[pluginidx],
    )
    for i, arg in enumerate(argv):
        if arg.startswith("memory-backend-file,"):
            key = re.search(r",id=([^,]+)", arg)[1]
            assert key in ("ram0", "input")
            dest = private / (key + ".ram")
            dest.write_bytes(path.read_bytes() if key == "input" else b"")
            with dest.open("ab") as stream:
                stream.truncate((1 if key == "input" else 8) << 20)
            argv[i] = re.sub(r"mem-path=[^,]+", "mem-path=" + str(dest), arg)
    env = dict(os.environ, **doc["env_set"])
    env.update(
        FASTDYN_WORK_DIR=str(private),
        FASTDYN_CONFIG=str(directory / "nocache.toml"),
        FASTDYN_TIMING="0",
        FASTDYN_TIMING_ECHO="0",
        FASTDYN_TIMING_FILE=str(private / "timing.jsonl"),
    )
    with (private / "stdout.log").open("w") as logfile:
        run = subprocess.run(
            argv,
            env=env,
            cwd=private,
            stdout=logfile,
            stderr=subprocess.STDOUT,
            timeout=45,
        )
    run.check_returncode()
    txt = (private / "stdout.log").read_text()
    words = [int(w, 16) for w in re.findall(r"^Reg \d+:\s*0x([a-fA-F0-9]+)", txt, re.M)]
    tags = re.findall(r"^\[BENCH\]\[([^]]+)\]", txt, re.M)
    if words != want or tags != [name]:
        raise ValueError(
            f"FastDyn rewritten {name}/{number}: words={words}, want={want}, tags={tags}"
        )
    stock = stock_oracle.report_words(Path(os.environ["STOCK_QEMU"]), elf, path, name)
    if stock != want:
        raise ValueError(f"stock rewritten {name}/{number}: {stock} vs {want}")
    return dict(
        path=str(path),
        sha256=digest(path),
        fastdyn_words=words,
        fastdyn_exit=run.returncode,
        stock_words=stock,
        stock_completion=True,
        tag=tags,
    )


def build(name):
    raw = e / "frames" / name / "fw/O0/RTOSDemo.out"
    origsyms = nm(raw)
    dst = root / name / "O0-fb"
    dst.mkdir(parents=True, exist_ok=True)
    release = dst / "release"
    elf = release / "firmware.elf"
    report = release / "firmware.report.json"
    training = json.loads((e / "stock-train.json").read_text())
    oracle = training["workloads"][name]
    if (training["split"] != "train" or not training["matches_fastdyn"]
            or oracle["firmware_sha256"] != digest(raw)):
        raise ValueError(f"{name}: stock training oracle does not match the original ELF")
    markers = [
        m
        for m in [
            "vComputeWindowStart",
            *[f"vComputeReport{i}" for i in range(1, 5)],
            "vComputeDone",
        ]
        if m in origsyms
    ]
    # On a rejected narrow Thumb literal reference materialize immutable flash
    # literals throughout the guest, retaining eligibility of all original sites.
    need_full_literals = False
    command = [
        py,
        "-m",
        "firmbolt",
        "-O4-emu",
        "--cpu",
        "cortex-m3",
        "--bolt",
        native,
        "--flash",
        "0x10000:0x3f0000",
        "--release-dir",
        release,
        "--verbose",
        raw,
        "--",
        "--skip-funcs=" + ",".join(markers),
    ]
    frontend_paths = [str(fb / "src"), str(fb / "third_party/firminspector/src")]
    if os.environ.get("PYTHONPATH"):
        frontend_paths.append(os.environ["PYTHONPATH"])
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(frontend_paths), FIRMBOLT_BOLT=str(native))

    def run_backend():
        emit(
            dst / "command.json",
            dict(
                command=[str(s) for s in command],
                env={k: env[k] for k in ("FIRMBOLT_BOLT", "PYTHONPATH")},
            ),
        )
        with (dst / "firmbolt.log").open("w") as log:
            return subprocess.run(
                command, env=env, stdout=log, stderr=subprocess.STDOUT
            ).returncode

    rc = run_backend()
    if rc and re.search(
        r"BOLT-ERROR: 'cannot finalize FirmBOLT firmware layout': rebound Thumb PC-relative reference in .* is out of range:",
        (dst / "firmbolt.log").read_text(),
    ):
        for before, after in [
            ("command.json", "first-attempt-command.json"),
            ("firmbolt.log", "first-attempt.log"),
        ]:
            src = dst / before
            if src.is_file():
                src.replace(dst / after)
        need_full_literals = True
        command += [
            "--firmbolt-materialize-literals-min-count=0",
            "--firmbolt-materialize-literals-max-function-size=0",
        ]
        rc = run_backend()
    if rc:
        raise ValueError(f"{name}: FirmBOLT exit {rc}; see {dst}/firmbolt.log")
    verified = verify_emu_guest(raw, elf)
    assert digest(raw) != digest(elf)
    syms = nm(elf)
    assert all(syms[m] == origsyms[m] for m in markers), name
    if not report.is_file():
        raise RuntimeError(f"absent rewrite report for {name}")
    env = dict(
        os.environ, TREBUCHET_FASTDYN=str(f), TREBUCHET_QEMU=os.environ["FORK_QEMU"]
    )
    cfg = dst / "nocache.toml"
    subprocess.run(
        [py, tool_dir / "gen_toml.py", elf, cfg, name, "--no-cache"],
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    # This dataset uses the native clock for all arms.
    cfg.write_text(re.sub("^icount = .*\n", "", cfg.read_text(), flags=re.M))
    cpu = tomllib.loads(cfg.read_text())["CPU"]["cpu0"][0]
    with (dst / "virtuals.txt").open("w") as stream:
        for v in cpu["virtuals"]:
            print(
                hex(int(v["at"], 16)), v["instruction"], *v.get("args", []), file=stream
            )
    checks = [validate(name, elf, dst, n, oracle) for n in (1, 2, 3)]
    rows = dict(
        workload=name,
        original_elf=str(raw),
        original_sha256=digest(raw),
        rewritten_elf=str(elf),
        rewritten_sha256=digest(elf),
        o4_profile=verified["o4_profile"],
        firmbolt_receipt_sha256=digest(Path(f"{elf}.rtos.json")),
        native_sha256=digest(native),
        retained_functions=markers,
        materialize_literals_without_size_count_thresholds=need_full_literals,
        marker_addresses={m: hex(syms[m]) for m in markers},
        train_verification=checks,
    )
    emit(dst / "qualified.json", rows)
    print("qualified", name, rows["rewritten_sha256"], flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "workloads",
        nargs="*",
        default=["compute", "fwbench", "kernbench", "libbench", "algobench"],
    )
    cli.add_argument("--jobs", type=int, default=3)
    opts = cli.parse_args()
    with ThreadPoolExecutor(max_workers=opts.jobs) as pool:
        jobs = [pool.submit(build, name) for name in opts.workloads]
        for future in jobs:
            future.result()
