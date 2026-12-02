"""Attach source-derived serial workloads to an application inventory."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def augment(data: dict) -> dict:
    """Preserve selection and build failures; supplement only declared exercises."""
    for case in data["applications"]:
        app = case["application"]
        patterns = None
        commands = None
        prompts = None
        if app == "samples/net/sockets/socketpair":
            patterns = ["setting-up", "main: read 'Alpha'", "main: read 'Bravo'",
                        "main: read 'Charlie'", "tearing-down", "^SUCCESS$"]
        elif app == "samples/basic/blinky":
            patterns = ["LED state: OFF", "LED state: ON", "LED state: OFF"]
            case["cohort"] = "static_control"
        elif app == "samples/subsys/bindesc/read_bindesc":
            patterns = ["Reading using memory mapped flash", "Zephyr version:",
                        "Reading using RAM", "Zephyr version number:", "my_bytes:"]
        elif app == "samples/drivers/uart/echo_bot":
            commands = [f"census{i}" for i in range(10)]
            prompts = ["Tell me something and press enter:"] + [f"Echo: {c}\r\n" for c in commands]
            patterns = [f"Echo: {c}" for c in commands]
        elif app == "samples/subsys/console/getline":
            commands = [f"census{i}" for i in range(10)]
            prompts = ["Enter a line"] + [f"last char was: 0x{ord(c[-1]):x}" for c in commands]
            patterns = [f"line: {c}" for c in commands]
        elif app == "samples/subsys/console/getchar":
            commands = ["abc"]
            prompts = ["Start typing characters", "char: [0x63] c"]
            patterns = [r"char: \[0x61\] a", r"char: \[0x62\] b", r"char: \[0x63\] c"]
        elif app == "samples/subsys/console/echo":
            commands = ["census-echo"]
            prompts = ["Start typing characters", "census-echo"]
            patterns = ["census-echo"]
        elif app == "samples/subsys/shell/shell_module":
            commands = ["demo ping", "dynamic add census", "dynamic execute census",
                        "dynamic remove census", "demo params a b c"]
            prompts = ["uart:~$ "] * (len(commands) + 1)
            patterns = ["pong", "command added successfully", "dynamic command: census",
                        "command removed successfully", "argc = 4"]
        if patterns:
            case.update(harness="console", harness_config=dict(
                type="multi_line", ordered=True, regex=patterns),
                evidence_source=f"{app}/src/main.c (shell dynamic commands also dynamic_cmd.c)")
        if commands:
            case.update(commands=commands, prompt=prompts[0], prompts=prompts, line_ending="\r")
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--supplement-only", action="store_true",
                        help="Run added dialogues and three upstream cases needing a longer window")
    args = parser.parse_args()
    data = augment(json.loads(args.inventory.read_text()))
    if args.supplement_only:
        longer = {"samples/subsys/zbus/confirmed_channel", "samples/subsys/zbus/priority_boost",
                  "samples/subsys/logging/logger"}
        data["applications"] = [case for case in data["applications"]
                                if "evidence_source" in case or case["application"] in longer]
    args.output.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
