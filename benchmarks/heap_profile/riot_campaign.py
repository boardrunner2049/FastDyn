"""Build a complete RIOT example inventory without selecting for allocator activity."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import time


EXERCISES = {
    "basic/hello-world": ["Hello World!", "This board features"],
    "basic/subfolders": [r"\./main.c", r"\./module/a.c", r"\./folder/subfolder/c.c"],
    "basic/ipc_pingpong": ["2nd: Got msg from", "1st: Got msg with content 10"],
    "basic/timer_periodic_wakeup": ["slept until"],
    "guides/threads": ["Hello, from the thread!", "Hello, from the main thread!"],
    "lang_support/community/lua_basic": ["Hello world, this is lua!"],
    "lang_support/official/riot_and_cpp": ["The vector vInts has been filled with", "The content of vInts"],
    "networking/coap/unicoap_message": ["Parsing a sample message", "Creating a sample message",
                                         "The final PDU has a size of"],
}


def execution_inventory(build_inventory: Path, output: Path) -> None:
    """Attach explicit workload assertions; unexercised programs remain unverified."""
    data = json.loads(build_inventory.read_text(encoding="utf-8"))
    for case in data["applications"]:
        key = case["application"].removeprefix("examples/")
        patterns = EXERCISES.get(key, [])
        case.update(configuration="microbit", harness="console" if patterns else "unknown",
                    harness_config=dict(type="multi_line", ordered=True, regex=patterns))
        if key == "lang_support/community/micropython":
            case.update(commands=['print("echo this! " * 4)', 'import riot',
                                  'print(riot.thread_getpid())',
                                  'print(sum(i*i for i in range(100)))'], prompt=">>> ",
                        harness="console", harness_config=dict(type="multi_line", ordered=True,
                        regex=["echo this! echo this! echo this! echo this!", "^328350$"]))
        elif key == "basic/subfolders":
            case.update(commands=["s"], prompt="Help: Press s to start test",
                        prompts=["Help: Press s to start test", "./folder/subfolder/c.c"])
        case["allocator_coverage"] = "declared libc, TLSF, memarray and MicroPython GC entry layers; never sum layers"
    output.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def build(source: Path, output: Path, timeout: int, jobs: int) -> None:
    """Record a resumable outcome for every tracked example Makefile on microbit."""
    output.mkdir(parents=True, exist_ok=True)
    revision = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"],
                                       text=True).strip()
    files = subprocess.check_output(["git", "-C", str(source), "ls-files", "examples"],
                                    text=True).splitlines()
    makefiles = sorted(path for path in files if path.endswith("/Makefile"))
    metadata = dict(schema="fastdyn.riot_build_inventory/1", revision=revision,
                    source=str(source), board="microbit", timeout=timeout, jobs=jobs,
                    selection="all tracked example Makefiles; no allocation filter")
    metadata_path = output / "metadata.json"
    if metadata_path.exists() and json.loads(metadata_path.read_text()) != metadata:
        raise ValueError("resume requires identical source revision and build options")
    metadata_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    results = []
    for makefile in makefiles:
        app = str(Path(makefile).parent)
        key = hashlib.sha256(app.encode()).hexdigest()[:12]
        directory = output / key
        result = directory / "result.json"
        if result.exists():
            results.append(json.loads(result.read_text(encoding="utf-8")))
            continue
        directory.mkdir(exist_ok=True)
        cmd = ["make", "-C", str(source / app), "BOARD=microbit", f"RIOTBASE={source}",
               f"-j{jobs}"]
        start = time.monotonic()
        with (directory / "build.log").open("w", encoding="utf-8") as log:
            process = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True)
            try:
                code = process.wait(timeout=timeout)
                status = "built" if code == 0 else "build_error"
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                code, status = process.returncode, "build_timeout"
        binaries = list((source / app / "bin/microbit").glob("*.elf"))
        binary = binaries[0] if len(binaries) == 1 and code == 0 else None
        row = dict(application=app, cohort="upstream_sample", family="RIOT", board="microbit",
                   build_status=status, returncode=code, wall_seconds=time.monotonic() - start,
                   command=cmd, binary=str(binary) if binary else None,
                   binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest() if binary else None,
                   log=str(directory / "build.log"))
        result.write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
        results.append(row)
        print(app, status, flush=True)
    (output / "inventory.json").write_text(json.dumps(
        {**metadata, "applications": results}, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=lambda value: Path(value).resolve())
    parser.add_argument("output", type=lambda value: Path(value).resolve())
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--execution-inventory", type=Path,
                        help="Only create a runnable inventory from OUTPUT/inventory.json")
    args = parser.parse_args()
    if args.timeout < 1 or args.jobs < 1:
        parser.error("positive timeout and jobs required")
    if args.execution_inventory:
        execution_inventory(args.output / "inventory.json", args.execution_inventory)
    else:
        build(args.source, args.output, args.timeout, args.jobs)


if __name__ == "__main__":
    main()
