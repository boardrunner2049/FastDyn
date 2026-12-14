"""Launch a configured guest through FastDyn and run the native integration probe."""
from __future__ import annotations

import argparse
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
    parser.add_argument("--probe", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--mode", choices=("runtime", "retarget"), default="runtime")
    args = parser.parse_args()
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
        result = subprocess.run(
            [str(args.probe.resolve()), args.mode, str(socket)],
            capture_output=True, text=True, timeout=30, check=False,
        )
        (work / "native.stdout").write_text(result.stdout, encoding="utf-8")
        (work / "native.stderr").write_text(result.stderr, encoding="utf-8")
        print(result.stdout, end="")
        if result.returncode:
            raise RuntimeError(f"native probe failed: {result.stderr}")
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
