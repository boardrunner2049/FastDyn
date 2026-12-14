"""Launch a configured guest through FastDyn and run the native integration probe."""
from __future__ import annotations

import argparse
import json
import sys
import multiprocessing
import os
from pathlib import Path
import signal
import subprocess
import time
import tomli as tomllib

from fastdyn import run_config


def launch(config: str, work: str) -> None:
    """Own a guest process group; use the public FastDyn launch path."""
    os.setsid()
    with (Path(work) / "launch.log").open("w", encoding="utf-8") as log:
        os.dup2(log.fileno(), 1)
        os.dup2(log.fileno(), 2)
        run_config(config, work_dir=work, persist_work_dir=True, build_fmu=False)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--probe", type=Path)
    parser.add_argument("--tempo-config", type=Path)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--mode", choices=("runtime", "retarget", "configuration", "budget"), default="runtime")
    args = parser.parse_args()
    if args.mode == "configuration" and args.tempo_config is None:
        parser.error("configuration mode requires --tempo-config")
    if args.mode != "configuration" and args.probe is None:
        parser.error("runtime/retarget mode requires --probe")
    config = args.config.resolve()
    data = tomllib.loads(config.read_text(encoding="utf-8"))
    socket = Path(data["Machine"]["qmp_socket"])
    if not socket.is_absolute():
        socket = config.parent / socket
    if socket.exists():
        raise RuntimeError(f"refusing stale QMP endpoint: {socket}")
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=False)
    process = multiprocessing.get_context("spawn").Process(
        target=launch, args=(str(config), str(work))
    )
    process.start()
    try:
        limit = time.monotonic() + 20
        while not socket.exists():
            if not process.is_alive():
                raise RuntimeError(f"FastDyn exited before QMP; inspect {work / 'launch.log'}")
            if time.monotonic() >= limit:
                raise RuntimeError("FastDyn QMP startup timed out")
            time.sleep(0.02)
        command = ([sys.executable, "-m", "tempo.cli", str(args.tempo_config.resolve()), "--stats",
                    "--trace", str(work / "configuration-trace.json")]
                   if args.mode == "configuration" else [str(args.probe.resolve()), args.mode, str(socket)])
        result = subprocess.run(
            command,
            capture_output=True, text=True, timeout=30, check=False,
        )
        (work / "native.stdout").write_text(result.stdout, encoding="utf-8")
        (work / "native.stderr").write_text(result.stderr, encoding="utf-8")
        print(result.stdout, end="")
        if result.returncode:
            raise RuntimeError(f"native execution failed: {result.stderr}")
        if args.mode == "configuration":
            trace = json.loads((work / "configuration-trace.json").read_text())
            reached = [record["tag"][0] for record in trace["diagnostics"] if record["kind"] == 4]
            if not reached:
                raise RuntimeError("configuration produced no observed native advances")
            print("observed reached_ns=" + json.dumps(reached))
    finally:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            process.terminate()
        process.join(5)
        if process.is_alive():
            os.killpg(process.pid, signal.SIGKILL)
            process.join(5)
        if process.is_alive():
            raise RuntimeError("FastDyn process group did not terminate")


if __name__ == "__main__":
    main()
