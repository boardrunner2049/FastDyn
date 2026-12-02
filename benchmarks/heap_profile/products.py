"""Profile supported flight-controller workloads with private mutable state through the run API."""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time

import tomli
import tomli_w

from fastdyn import paths
from fastdyn.swarm import worker_ports

from census import run_one
from scale import sample_memory


def _execute(config: str, work: str, seconds: float, log: str, environment: dict) -> None:
    os.environ.update(environment)
    run_one(config, work, seconds, log)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=lambda value: Path(value).resolve())
    parser.add_argument("--targets", nargs="+", choices=["copter", "rover", "plane", "px4"],
                        default=["copter", "px4"])
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--seconds", type=float, default=300)
    parser.add_argument("--base-port", type=int, default=16500)
    parser.add_argument("--sample-memory", action="store_true", help="diagnostic process-tree PSS/RSS sampling")
    args = parser.parse_args()
    if args.repetitions < 1 or args.seconds < 1:
        parser.error("positive repetitions and seconds required")
    if "px4" in args.targets and not shutil.which("cargo"):
        parser.error("PX4's FIRE composition requires cargo on PATH; activate the documented Rust toolchain")
    root = paths.repo_root()
    os.chdir(root)
    args.output.mkdir(parents=True, exist_ok=False)
    revision_paths = {"fastdyn": root, "qemu": root / "third_party/common/qemu",
                      "rumoca": root / "third_party/common/rumoca",
                      "modelica_models": root / "third_party/common/modelica_models",
                      "fire_modelica_models": root / "third_party/courbet_deps/fire_modelica_models"}
    metadata = dict(
        schema="fastdyn.heap_product_campaign/1", targets=args.targets,
        repetitions=args.repetitions, timeout=args.seconds, diagnostic=True,
        revisions={name: subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"],
                                                text=True).strip()
                   for name, path in revision_paths.items()},
        plugin_sha256=hashlib.sha256((root / "build/libfastdyn.so").read_bytes()).hexdigest(),
        profile_source_sha256=hashlib.sha256(
            (root / "virtuals/heap_profile/host/preprocessor.py").read_bytes()).hexdigest(),
        allocator="original", placement="original", reset="fresh process",
        host=platform.platform(), affinity=sorted(os.sched_getaffinity(0)),
        memory_sampling=args.sample_memory,
        qemu_sha256=hashlib.sha256((root / "third_party/common/qemu/build/qemu-system-arm").read_bytes()).hexdigest(),
        runner_sha256=hashlib.sha256((root / "benchmarks/heap_profile/products.py").read_bytes()).hexdigest(),
        coverage="declared entry attempts; not successes or lifetime tracking",
    )
    (args.output / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    # The existing GPS-input service uses a fixed port: keep these missions sequential.
    # Firmware variants within ArduPilot remain one project family in summaries.
    with (args.output / "runs.jsonl").open("x", encoding="utf-8") as results:
        for repeat in range(args.repetitions):
            for target in args.targets:
                directory = args.output / f"{target}-{repeat}"
                directory.mkdir()
                source = root / ("configs/px4_fmu_v6c_fire_p2.toml" if target == "px4"
                                 else f"configs/{target}462.toml")
                config = tomli.loads(source.read_text(encoding="utf-8"))
                # The pinned Rumoca lazy loader resolves named package roots.
                # Enumerate the pinned library's packages instead of its container directory.
                if target != "px4":
                    for model in config["FMU"]["models"].values():
                        model["source_roots"] = [str(package.parent) for package in sorted(
                            (root / "third_party/common/modelica_models").glob("*/package.mo"))]
                ports = worker_ports(repeat * len(args.targets) + args.targets.index(target),
                                     args.base_port, 20)
                for bank in config["Memory"].values():
                    for memory in bank if isinstance(bank, list) else [bank]:
                        memory.update(backend="ram", share=False)
                        memory.pop("memory_file", None)
                config["Machine"].update(monitor_port=ports.monitor,
                                          qmp_socket=str(directory / "qmp.sock"),
                                          log_file=str(directory / "qemu.log"), display="none")
                cpu, = config["CPU"]["cpu0"]
                cpu.setdefault("plugins", {})["heap_profile"] = dict(
                    enabled=True, allocator_model="nuttx" if target == "px4" else "chibios")
                mavproxy = config["Run"]["processes"]["mavproxy"]
                mavproxy["cwd"] = str(directory)
                mavproxy["env"] = dict(PYTHONPATH=str(
                    root / "virtuals/physics/flight_controllers/courbet/mavlink"))
                if target in {"rover", "plane"}:
                    # These stock configs only request a ten-second telemetry smoke.
                    # Exercise acknowledged configuration and mission upload instead.
                    config["Run"]["processes"]["health"]["enabled"] = False
                    mission_file = "rover_rectangle.txt" if target == "rover" else "plane_circle_point.txt"
                    mavlink = root / "virtuals/physics/flight_controllers/courbet/mavlink"
                    config["Run"]["processes"]["mission"] = dict(
                        enabled=True, terminate_run_on_exit=True, command=[
                            sys.executable, str(mavlink / "mav_command_control_ardupilot.py"),
                            "--connect", f"udpin:127.0.0.1:{ports.mavlink_gcs}",
                            "--no-arm", "--monitor-sec", "10", "--no-exit-on-complete",
                            str(mavlink / f"{target}_init.parm"), str(mavlink / mission_file),
                        ])
                config_path = directory / "config.toml"
                config_path.write_text(tomli_w.dumps(config), encoding="utf-8")
                input_hashes = {}
                for helper in config["Run"]["processes"].values():
                    for argument in helper.get("command", []):
                        argument = re.sub(r"\$\{([^:}]+):-([^}]+)\}",
                                          lambda m: os.environ.get(m[1], m[2]), argument)
                        path = root / argument
                        if path.is_file():
                            input_hashes[argument] = hashlib.sha256(path.read_bytes()).hexdigest()
                start = time.monotonic()
                child = multiprocessing.get_context("spawn").Process(target=_execute, args=(
                    str(config_path), str(directory / "work"), args.seconds,
                    str(directory / "run.log"), ports.as_env()))
                child.start()
                memory = sample_memory(child) if args.sample_memory else None
                if memory:
                    memory["tree_scope"] = "frontend, QEMU and descendant mission/MAVProxy helpers during QEMU execution"
                child.join(args.seconds + 60)
                if child.is_alive():
                    child.terminate()
                    child.join(10)
                    raise RuntimeError(f"mission harness did not shut down: {directory}")
                text = (directory / "run.log").read_text(encoding="utf-8", errors="replace")
                binary = root / cpu["binary"]
                evidence = dict(
                    upload_accepted=("[mission] upload accepted" in text or
                                     "[px4 mission] mission start accepted" in text),
                    armed="[mission] armed" in text or "[px4 mission] arming confirmed" in text,
                    maximum_waypoint=max([int(x) for x in re.findall(
                        r"\[mission\] current item (\d+)/", text)] or [-1]),
                    final_landing=("[mission] final landing confirmed near ground" in text or
                                   "[px4 mission] mission completed, landed and disarmed" in text),
                )
                row = dict(application=target, project="PX4" if target == "px4" else "ArduPilot",
                           rtos="NuttX" if target == "px4" else "ChibiOS",
                           cohort="product_mission", repeat=repeat, evidence=evidence,
                           operation="full_mission" if target in {"copter", "px4"} else "configuration_and_upload",
                           artifact=str(directory), exit_code=child.exitcode,
                           inputs_sha256=input_hashes, memory=memory,
                           wall_seconds=time.monotonic() - start,
                           firmware_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                           source_config_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                           generated_config_sha256=hashlib.sha256(config_path.read_bytes()).hexdigest(),
                           status="mission_incomplete")
                artifacts = directory / "work/run-artifacts/heap_profile"
                try:
                    row["manifest"] = json.loads((artifacts / "manifest.json").read_text())
                    row["counts"] = json.loads((artifacts / "counts.json").read_text())
                    if child.exitcode == 0 and evidence["upload_accepted"] and evidence["final_landing"]:
                        row["status"] = "mission_completed"
                    elif (target in {"rover", "plane"} and child.exitcode == 0 and
                          evidence["upload_accepted"] and "[mission] params sent" in text):
                        row["status"] = "operation_completed"
                    if row["counts"]["status"] != "observed":
                        row["status"] = "measurement_error"
                except (OSError, ValueError) as exc:
                    row.update(status="measurement_error", error=str(exc))
                print(json.dumps(row), file=results, flush=True)
                print(target, repeat, row["status"], flush=True)


if __name__ == "__main__":
    main()
