"""Check a built physics plugin: python check.py PLUGIN [--cached]."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

PULSES = ((0, 0), (0, 0), (0, 1500), (0, 1524), (0, 1525), (0, 1501),
          (0, 1500), (1, 750), (1, 800), (2, 2300), (3, 1500), (4, 1100),
          (16, 1200), (255, 1200), (0, 1490))


def expected(setting, backend):
    channel_log = setting not in (None, "", "0")
    motor_log = channel_log and setting not in ("false", "off", "no")
    last = [0] * 16
    last_motor = [0] * 4
    messages, errors = [], []
    for channel, pwm in PULSES:
        if channel < len(last) and (not last[channel] or abs(pwm - last[channel]) >= 25):
            last[channel] = pwm
            if channel_log:
                messages.append(f"write_channel: Channel={channel}, PWM={pwm}")
        if backend == "failure":
            errors.append(f"Failed to set servo PWM: Channel={channel}, PWM={pwm}")
        if backend == "fmu" and channel < len(last_motor):
            value = max(900, min(2200, pwm))
            if not last_motor[channel] or abs(value - last_motor[channel]) >= 25:
                last_motor[channel] = value
                if motor_log:
                    messages.append(f"FMU PWM input: channel={channel} pwm={value}")
    return messages, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("--cached", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        driver = Path(tmp) / "driver"
        subprocess.run(["cc", "-O2", "-rdynamic", str(Path(__file__).with_name("driver.c")),
                        "-o", str(driver), "-ldl", "-Wl,--no-as-needed", "-lm"], check=True)
        for value in (None, "", "0", "00", "1", "no", "off", "false", "False"):
            env = os.environ.copy()
            env.pop("FASTDYN_DEBUG_PWM", None)
            if value is not None:
                env["FASTDYN_DEBUG_PWM"] = value
            for backend in ("fmu", "stub", "failure"):
                for change in ("-", "0", "1"):
                    setting = value if args.cached or change == "-" else change
                    result = subprocess.run([driver, args.plugin.resolve(), backend, change],
                                            env=env, capture_output=True, text=True, check=True)
                    got = result.stdout.splitlines(), result.stderr.splitlines()
                    assert got == expected(setting, backend), (value, backend, change, got)


if __name__ == "__main__":
    main()
