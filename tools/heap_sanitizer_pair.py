#!/usr/bin/env python3
"""Run isolated left and right heap-sanitizer replicas through ``fastdyn run``."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import time
import tomllib


def _plugin_settings(config: Path) -> dict[str, object]:
    with config.open("rb") as stream:
        data = tomllib.load(stream)
    try:
        cpus = data["CPU"]["cpu0"]
        if not isinstance(cpus, list) or len(cpus) != 1:
            raise ValueError("paired runs require exactly one CPU.cpu0 entry")
        settings = cpus[0]["plugins"]["heap_sanitizer"]
    except (KeyError, TypeError) as error:
        raise ValueError(f"{config} has no [CPU.cpu0.plugins.heap_sanitizer] table") from error
    if not isinstance(settings, dict):
        raise ValueError(f"{config} heap_sanitizer settings are invalid")
    return settings


def _validate_pair(left: Path, right: Path) -> None:
    left_settings = _plugin_settings(left)
    right_settings = _plugin_settings(right)
    if left_settings.get("enabled") is not True or right_settings.get("enabled") is not True:
        raise ValueError("both heap_sanitizer replicas must be enabled")
    if (left_settings.get("placement"), right_settings.get("placement")) != ("left", "right"):
        raise ValueError("--left must use placement=\"left\" and --right placement=\"right\"")
    for key in ("allocator_model", "arena_base", "arena_size", "history_limit", "finish_at", "input_id", "preallocate"):
        if left_settings.get(key) != right_settings.get(key):
            raise ValueError(f"replicas differ in heap_sanitizer.{key}")


def _read_manifest(work_dir: Path) -> dict[str, object] | None:
    path = work_dir / "run-artifacts" / "heap_sanitizer" / "manifest.json"
    return json.loads(path.read_text()) if path.exists() else None


def _terminate(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--left", type=Path, required=True, help="left-placement TOML")
    parser.add_argument("--right", type=Path, required=True, help="right-placement TOML")
    parser.add_argument("--output", type=Path, required=True, help="new pair artifact directory")
    parser.add_argument("--fastdyn", default="fastdyn", help="FastDyn executable")
    parser.add_argument("--timeout-sec", type=float, default=120, help="whole-pair timeout")
    args = parser.parse_args()

    left, right = args.left.resolve(), args.right.resolve()
    _validate_pair(left, right)
    output = args.output.resolve()
    if output.exists():
        raise SystemExit(f"pair output already exists: {output}")
    output.mkdir(parents=True)

    workers: dict[str, tuple[subprocess.Popen[bytes], object, Path]] = {}
    for index, (name, config) in enumerate((("left", left), ("right", right))):
        worker = output / name
        worker.mkdir()
        log = (output / f"{name}.log").open("wb")
        env = os.environ | {
            "FASTDYN_MONITOR_PORT": "0",
            "FASTDYN_QMP_SOCKET": str(worker / "qmp.sock"),
            "FASTDYN_QEMU_MEMORY_DIR": str(worker / "qemu-memory"),
            "FASTDYN_WORKER_ID": name,
        }
        process = subprocess.Popen(
            [args.fastdyn, "run", "-c", str(config), "-o", str(worker)],
            stdout=log, stderr=subprocess.STDOUT, env=env,
        )
        workers[name] = (process, log, worker)

    deadline = time.monotonic() + args.timeout_sec
    cancelled: set[str] = set()
    completed: set[str] = set()
    try:
        while len(completed) + len(cancelled) < len(workers):
            if time.monotonic() > deadline:
                raise TimeoutError(f"pair timed out after {args.timeout_sec:g}s")
            for name, (process, _log, _worker) in workers.items():
                if name in completed or name in cancelled or process.poll() is None:
                    continue
                completed.add(name)
                manifest = _read_manifest(_worker)
                if manifest and manifest.get("status") == "violation":
                    for sibling, (other, _other_log, _other_worker) in workers.items():
                        if sibling != name and sibling not in completed:
                            _terminate(other)
                            cancelled.add(sibling)
                    break
            time.sleep(0.02)
    except BaseException:
        for process, _log, _worker in workers.values():
            _terminate(process)
        raise
    finally:
        for _process, log, _worker in workers.values():
            log.close()

    replicas: dict[str, object] = {}
    for name, (process, _log, worker) in workers.items():
        manifest = _read_manifest(worker)
        replicas[name] = {
            "returncode": process.returncode,
            "status": "cancelled" if name in cancelled else (manifest or {}).get("status", "emulator_failure"),
            "reason": "sibling_violation" if name in cancelled else (manifest or {}).get("reason"),
            "work_dir": str(worker),
        }
    findings = [name for name, data in replicas.items() if data["status"] == "violation"]
    all_complete = all(data["status"] == "completed" for data in replicas.values())
    pair = {
        "schema": "fastdyn.heap_sanitizer_pair/1",
        "left_config": str(left), "right_config": str(right),
        "workers": replicas,
        "status": "completed" if all_complete else ("violation" if findings else "incomplete"),
        "findings": findings,
        "shared": ["firmware file", "input identity", "immutable preprocessing inputs"],
        "private": ["guest RAM", "QEMU process", "ledger", "arena mappings", "artifacts", "ports"],
    }
    (output / "pair.json").write_text(json.dumps(pair, indent=2) + "\n")
    print(json.dumps(pair, indent=2))
    return 0 if all_complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
