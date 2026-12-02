"""Inventory and exercise distinct upstream Zephyr applications with allocator profiling."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import re
import signal
import subprocess
import time

import psutil
import yaml

from fastdyn import paths

from census import configuration, run_one


def digest(path: Path) -> str:
    """Return the source or artifact's SHA-256 identity."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def select(plan: dict) -> dict:
    """Choose one configuration per application directory, independent of heap usage."""
    grouped = {}
    for case in plan["testsuites"]:
        grouped.setdefault(case["path"], []).append(case)
    return {**plan, "testsuites": [
        sorted(cases, key=lambda case: (not case["runnable"], case["name"]))[0]
        for _, cases in sorted(grouped.items())
    ]}


def console_evidence(text: str, harness: str, config: dict) -> dict:
    """Check upstream console expectations; absence of a harness is not success."""
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    patterns = config.get("regex", [])
    if harness != "console" or not patterns:
        return dict(status="unverified", reason="no supported upstream console assertion")
    # Twister searches each line, including ordered multi-line expectations.
    lines = text.splitlines()
    ordered = config.get("ordered", False) and config.get("type") == "multi_line"
    matched = []
    cursor = 0
    for pattern in patterns:
        found = next((i for i in range(cursor if ordered else 0, len(lines))
                      if re.search(pattern, lines[i])), None)
        matched.append(found is not None)
        if ordered and found is not None:
            cursor = found + 1
    return dict(status="matched" if all(matched) else "incomplete", matched=matched,
                expected=len(patterns), ordered=ordered)


def inventory(source: Path, selected: Path, builds: Path, output: Path) -> None:
    """Preserve every selected application, including build errors and filtered cases."""
    plan = json.loads(selected.read_text(encoding="utf-8"))
    reports = {case["name"]: case for case in json.loads(
        (builds / "twister.json").read_text(encoding="utf-8"))["testsuites"]}
    # Twister omits filtered cases from its default result report.
    filtered = {case["name"]: case for case in json.loads(
        (builds / "testplan.json").read_text(encoding="utf-8"))["testsuites"]}
    cases = []
    for case in plan["testsuites"]:
        app = source / case["path"]
        specification = app / "sample.yaml"
        if not specification.exists():
            specification = app / "testcase.yaml"
        spec = yaml.safe_load(specification.read_text(encoding="utf-8"))
        name = case["name"].removeprefix(case["path"] + "/")
        settings = {**spec.get("common", {}), **spec["tests"][name]}
        report = reports.get(case["name"], filtered.get(case["name"], {}))
        binary = (builds / case["platform"].replace("/", "_") / case["toolchain"] /
                  case["name"] / "zephyr/zephyr.elf")
        cases.append(dict(
            application=case["path"], configuration=name, family="Zephyr",
            cohort="upstream_sample" if specification.name == "sample.yaml" else "test_fixture",
            board=case["platform"],
            build_status=report.get("status", "unknown"),
            build_reason=report.get("reason"),
            binary=str(binary) if binary.is_file() else None,
            binary_sha256=digest(binary) if binary.is_file() else None,
            config_sha256=digest(binary.parent / ".config") if binary.is_file() else None,
            harness=settings.get("harness", "unknown"),
            harness_config=settings.get("harness_config", {}),
            timeout=settings.get("timeout", 60),
            source_test_sha256=digest(specification),
        ))
    revision = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"],
                                       text=True).strip()
    output.write_text(json.dumps(dict(
        schema="fastdyn.heap_application_inventory/1", source_revision=revision,
        source=str(source), selection="one configuration per source directory; runnable first, then name",
        applications=cases,
    ), indent=2) + "\n", encoding="utf-8")


def evaluate(case: dict, repeat: int, output: Path, seconds: float) -> dict:
    """Run a fresh emulator process and preserve partial results without calling them completed."""
    case_id = hashlib.sha256(case["application"].encode()).hexdigest()[:12]
    directory = output / f"{case_id}-{repeat}"
    directory.mkdir(exist_ok=False)
    if digest(Path(case["binary"])) != case["binary_sha256"]:
        raise ValueError(f"firmware changed since inventory: {case['application']}")
    target = "nuttx" if case.get("family") == "NuttX" else "zephyr"
    text = configuration(paths.repo_root(), target, directory, Path(case["binary"]))
    if target == "zephyr":
        text = text.replace('machine = "lm3s6965evb"', 'machine = "mps2-an385"')
        text = text.replace('memory_size = "8M"', 'memory_size = "16M"')
        text = text.replace('base_address = "0x20000000"', 'base_address = "0x0"')
        text = text.replace('activity_symbols = ["z_impl_k_sleep"]', 'activity_symbols = ["main"]')
    if case.get("family") == "RIOT":
        text = text.replace('machine = "mps2-an385"', 'machine = "microbit"')
        text = text.replace('cpu = "cortex-m3"', 'cpu = "cortex-m0"')
        text = text.replace('memory_size = "16M"', 'memory_size = "16K"')
        text = text.replace('allocator_model = "zephyr"', 'allocator_model = "riot"')
    stimulus = None
    if case.get("commands"):
        stimulus = dict(commands=case["commands"], prompt=case["prompt"],
                        socket=str(directory / "uart"), serial=str(directory / "guest.log"),
                        result=str(directory / "stimulus.json"))
        if "prompts" in case:
            stimulus["prompts"] = case["prompts"]
        stimulus["line_ending"] = case.get("line_ending", "\n")
        text = text.replace(json.dumps("file:" + str(directory / "guest.log")),
                            json.dumps("unix:" + stimulus["socket"] + ",server=on,wait=on"))
    config = directory / "config.toml"
    config.write_text(text, encoding="utf-8")
    child = multiprocessing.get_context("spawn").Process(
        target=run_one, args=(str(config), str(directory / "work"), seconds,
                              str(directory / "run.log"), stimulus))
    start = time.monotonic()
    child.start()
    child.join(seconds + 45)
    hung = child.is_alive()
    if hung:
        try:
            for member in psutil.Process(child.pid).children(recursive=True):
                try:
                    member.send_signal(signal.SIGINT)
                except psutil.NoSuchProcess:
                    pass
        except psutil.NoSuchProcess:
            pass
        child.terminate()
        child.join(10)
    row = dict(application=case["application"], configuration=case["configuration"],
               repeat=repeat, binary_sha256=case["binary_sha256"], artifact=str(directory),
               wall_seconds=time.monotonic() - start, exit_code=child.exitcode,
               status="harness_timeout" if hung else "run_error")
    artifacts = directory / "work/run-artifacts/heap_profile"
    try:
        manifest = json.loads((artifacts / "manifest.json").read_text(encoding="utf-8"))
        counts = json.loads((artifacts / "counts.json").read_text(encoding="utf-8"))
        serial = (directory / "guest.log").read_text(encoding="utf-8", errors="replace")
        evidence = console_evidence(serial, case["harness"], case["harness_config"])
        row.update(manifest=manifest, counts=counts, evidence=evidence,
                   serial_sha256=hashlib.sha256(serial.encode()).hexdigest(),
                   serial_bytes=len(serial.encode()))
        if stimulus:
            row["stimulus"] = json.loads(Path(stimulus["result"]).read_text(encoding="utf-8"))
            if row["stimulus"]["completed"] != len(case["commands"]):
                evidence["status"] = "incomplete"
        if not hung and child.exitcode == 0:
            row["status"] = ("workload_observed" if evidence["status"] == "matched"
                             else "workload_unverified")
            if counts["status"] != "observed":
                row["status"] = "measurement_error"
            if re.search(r"ASSERTION FAIL|FAILED ASSERTION|Assertion failed|FATAL ERROR|Kernel panic", serial):
                row["status"] = "guest_failure"
    except (OSError, ValueError) as exc:
        row["error"] = str(exc)
    (directory / "result.json").write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
    return row


def run(inventory_path: Path, output: Path, seconds: float, repeats: int, jobs: int) -> None:
    """Resume a campaign, retaining one result per application and repetition."""
    os.chdir(paths.repo_root())
    output.mkdir(parents=True, exist_ok=True)
    source = json.loads(inventory_path.read_text(encoding="utf-8"))
    metadata = dict(
        schema="fastdyn.heap_application_campaign/1", inventory_sha256=digest(inventory_path),
        fastdyn_revision=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        qemu_revision=subprocess.check_output(
            ["git", "-C", "third_party/common/qemu", "rev-parse", "HEAD"], text=True).strip(),
        plugin_sha256=digest(paths.repo_root() / "build/libfastdyn.so"),
        profile_source_sha256=digest(paths.repo_root() / "virtuals/heap_profile/host/preprocessor.py"),
        runner_sources_sha256={name: digest(paths.repo_root() / "benchmarks/heap_profile" / name)
                               for name in ("zephyr_campaign.py", "census.py")},
        qemu_sha256=digest(paths.repo_root() / "third_party/common/qemu/build/qemu-system-arm"),
        seconds=seconds, repetitions=repeats, jobs=jobs,
        observation="bounded host-wall window; upstream console assertions checked after execution",
        diagnostic=True, success_or_live_allocation_counts=False,
    )
    metadata_path = output / "metadata.json"
    if metadata_path.exists() and json.loads(metadata_path.read_text()) != metadata:
        raise ValueError("resume requires the identical inventory, engine, profiler and run options")
    metadata_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    completed = {}
    for result in output.glob("*/result.json"):
        row = json.loads(result.read_text(encoding="utf-8"))
        completed[row["application"], row["repeat"]] = row
    cases = [case for case in source["applications"] if case["binary"]]
    with ProcessPoolExecutor(max_workers=jobs,
                             mp_context=multiprocessing.get_context("spawn")) as pool:
        pending = [pool.submit(evaluate, case, repeat, output, seconds)
                   for repeat in range(repeats) for case in cases
                   if (case["application"], repeat) not in completed]
        for future in as_completed(pending):
            row = future.result()
            completed[row["application"], row["repeat"]] = row
            print(row["application"], row["repeat"], row["status"], flush=True)
    rows = [completed[key] for key in sorted(completed)]
    (output / "runs.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows),
                                      encoding="utf-8")
    print(json.dumps(Counter(row["status"] for row in rows)), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    choose = commands.add_parser("select", help="select one Twister case per source directory")
    choose.add_argument("plan", type=Path)
    choose.add_argument("output", type=Path)
    collect = commands.add_parser("inventory", help="retain build outcomes and upstream assertions")
    collect.add_argument("source", type=lambda p: Path(p).resolve())
    collect.add_argument("selected", type=Path)
    collect.add_argument("builds", type=lambda p: Path(p).resolve())
    collect.add_argument("output", type=Path)
    execute = commands.add_parser("run", help="exercise built applications using the public run API")
    execute.add_argument("inventory", type=Path)
    execute.add_argument("output", type=lambda p: Path(p).resolve())
    execute.add_argument("--seconds", type=float, default=15)
    execute.add_argument("--repetitions", type=int, default=3)
    execute.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    if args.command == "select":
        args.output.write_text(json.dumps(select(json.loads(args.plan.read_text())), indent=2) + "\n")
    elif args.command == "inventory":
        inventory(args.source, args.selected, args.builds, args.output)
    else:
        if args.seconds < 2 or args.repetitions < 1 or not 1 <= args.jobs <= 16:
            parser.error("seconds >=2, repetitions >=1, jobs 1..16 required")
        run(args.inventory, args.output, args.seconds, args.repetitions, args.jobs)


if __name__ == "__main__":
    main()
