"""Run one isolated Courbet ArduCopter benchmark flight and validate its timing window."""
import argparse
from bisect import bisect_left
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import threading
import time
import tomllib


MARKERS = {"FMU ready:": "fmu", "FMU backend loaded:": "plant",
           "FMU backend advances synchronously from QEMU timer ticks": "clock",
           "periodic IRQ 66 every 1000000 ns": "tick", "[mission] upload accepted": "upload",
           "[mission] armed": "armed", "[mission] mission start requested": "mission_start",
           "[mission] final landing confirmed near ground": "landing"}


def preflight_readiness(log):
    """Read the pilot's readiness result before AUTO, including from archived flights."""
    with Path(log).open(errors="replace") as lines:
        for line in lines:
            if "[mission] ArduPilot ready with GPS and EKF initialized" in line:
                return "ready"
            if "[mission] readiness wait timed out with state=" in line:
                return "timeout"
            if "[mission] mission start requested" in line:
                break
    return "unreported"


def qmp(path, *commands):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(5)
        sock.connect(str(path))
        with sock.makefile("rwb", buffering=0) as stream:
            if "QMP" not in json.loads(stream.readline()):
                raise ValueError("unexpected QMP greeting")
            for cmd in ("qmp_capabilities", *commands):
                stream.write((json.dumps({"id": cmd, "execute": cmd}) + "\n").encode())
                while True:
                    line = stream.readline()
                    if not line and cmd == "quit":
                        return
                    response = json.loads(line)
                    if response.get("id") == cmd:
                        if "error" in response:
                            raise RuntimeError(response["error"])
                        break


def wall_at(samples, target):
    i = bisect_left(samples, (target, 0))
    if not samples or target < samples[0][0] or i == len(samples):
        raise ValueError(f"missing simulator time {target}s")
    if samples[i][0] == target:
        return samples[i][1]
    a, x = samples[i - 1]
    b, y = samples[i]
    return x + (y - x) * (target - a) / (b - a)


def flight(config, repo, work, output, timeout=440, at_landing=None, on_mark=None):
    import fcntl

    config, repo, work, output = map(Path.resolve, (config, repo, work, output))
    cfg = tomllib.loads(config.read_text())
    output.mkdir(exist_ok=False, parents=True)
    work.parent.mkdir(exist_ok=True, parents=True)
    machine = cfg["Machine"]
    if machine["timer_irq_period_ns"] != 1_000_000 or machine["icount"]["shift"] != 4:
        raise ValueError("the Courbet O0 comparison uses a 1 ms interrupt and icount shift 4")
    if machine["icount"].get("sleep") or machine["icount"].get("align"):
        raise ValueError("the Courbet timing comparison runs without host-clock pacing")
    marks, samples, items, altitudes = {}, [(0.0, 0.0)], [], []
    helper_shutdown = cfg["Run"]["processes"]["mission"].get("terminate_run_on_exit", False)
    required_marks = set(MARKERS.values())
    if cfg.get("FMU", {}).get("auto_build") is False:
        # The frontend emits this marker only when preparing/building an FMU.
        # Prebuilt models must still load and advance on simulator ticks.
        required_marks.remove("fmu")
    with (work.parent / (work.name + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for bank in cfg["Memory"].values():
            for region in bank if isinstance(bank, list) else [bank]:
                if isinstance(region, dict) and region.get("backend") == "file":
                    ram = Path(region["memory_file"])
                    if not ram.is_absolute() or not ram.is_relative_to(work.parent):
                        raise ValueError("use private RAM backing files under the benchmark work root")
                    ram.parent.mkdir(exist_ok=True, parents=True)
                    ram.unlink(missing_ok=True)
        started = time.monotonic()
        cmd = ["setarch", "x86_64", "-R", "fastdyn", "run", "-c", str(config), "--work-dir", str(work)]
        with (output / "mission.log").open("w") as log, subprocess.Popen(
                cmd, cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env=os.environ | {"PYTHONUNBUFFERED": "1"}, start_new_session=True) as proc:
            def stop(sig):
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    pass
            interrupt = threading.Timer(timeout, stop, (signal.SIGINT,))
            terminate = threading.Timer(timeout + 10, stop, (signal.SIGKILL,))
            interrupt.start()
            terminate.start()
            try:
                for raw in proc.stdout:
                    elapsed = time.monotonic() - started
                    s = raw.decode(errors="replace").strip()
                    log.write(f"{elapsed:.4f} {s}\n")
                    log.flush()
                    for text, key in MARKERS.items():
                        if text in s and key not in marks:
                            marks[key] = elapsed
                            if on_mark:
                                on_mark(key, proc.pid)
                    if m := re.search(r"\[mission\] rel_alt=([-+.\d]+)m", s):
                        altitudes.append(float(m[1]))
                    if m := re.search(r"\[mission\] current item (\d+)/", s):
                        items.append(int(m[1]))
                    if m := re.search(r"FMU timing: sim=([\d.]+)s wall_since_init=([\d.]+)s", s):
                        samples.append((float(m[1]), float(m[2])))
                    # A helper that does not terminate the emulator has no
                    # supervisor exit event. Its landing message is flushed.
                    completed = ("helper.mission.exited exit_code=0" in s if helper_shutdown else
                                 "[mission] final landing confirmed near ground" in s)
                    if completed and "landing" in marks:
                        if at_landing:
                            at_landing(proc.pid, Path(machine["qmp_socket"]))
                        qmp(machine["qmp_socket"], "quit")
                status = proc.wait(timeout=10)
            finally:
                interrupt.cancel()
                terminate.cancel()
                if proc.poll() is None:
                    stop(signal.SIGKILL)
                    proc.wait()
    timed = all(t1 > t0 and w1 > w0 for (t0, w0), (t1, w1) in zip(samples, samples[1:]))
    valid = (status == 0 and marks.keys() >= required_marks
             and max(altitudes, default=0) >= 10 and set(range(1, 6)).issubset(items)
             and timed and samples[-1][0] >= 140
             and marks["upload"] < marks["armed"] < marks["mission_start"] < marks["landing"])
    result = {"valid": valid, "exit": status, "marks": marks, "elapsed": time.monotonic() - started,
              "preflight_readiness": preflight_readiness(output / "mission.log"),
              "max_alt": max(altitudes, default=None), "max_item": max(items, default=None)}
    if valid:
        result.update(fixed_wall=wall_at(samples, 140) - wall_at(samples, 40),
                      launch_landing=marks["landing"], start_landing=marks["landing"] - marks["mission_start"])
    (output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("config", "repo", "work", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args()
    result = flight(**vars(args))
    print(json.dumps(result))
    raise SystemExit(0 if result["valid"] else 1)
