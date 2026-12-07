"""Host side of the BIND collection plugin: one collection's inputs become run artifacts.

BIND recovers formulas from firmware functions. For that it runs a function many times
with sampled inputs and records the inputs and outputs of every executed path (function
mode). It then replays each path and samples it stretch by stretch (stage mode). Its
analysis writes the description of one such collection into a folder, the workspace.

Both modes:

    function_start.txt   the function's entry address
    function_ends.txt    the function's last address (several lines: the largest counts)
    virtuals.txt         what happens at which address, see below
    modifier.txt         "<address> r<N> <value>": a register set at an address
    rand_setting.json    the inputs: where each lives, its type and its value range
    out_setting.json     the outputs

Function mode:

    virtuals.txt         "<address> randargs" at the entry, "<address> logrets" at each return
    modifier.txt         "<return address> r15 <entry>": run the function again after a return
    bb.txt               the function's block starts
    edge.txt             its control-flow edges, "<source>, <target>" (optional)
    callee_bb.txt        block starts of callees that count in a path (optional)

Stage mode:

    virtuals.txt         "<entry> setargs", "<start> randargs_sub_semantics <visit>" and
                         "<end> logrets_sub_semantics <visit>" for every end of the stage;
                         a visit of k means the k-th time the address is reached in a call
    fstart_rand_setting.json   the inputs that take the path, with their values
    sub_semantic_start.txt, sub_semantic_end.txt   the stage's address range
    active_var_defs.json       the definitions that reach the stage (optional)

This module checks the workspace, turns the address lists into settings.json for the
runtime side, and copies the JSON files beside it. The runtime side writes its results
to collected_data/ in the plugin's artifact folder.
"""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

from fastdyn.virtual_preprocessing import (
    ConfigurationHelp,
    RunContext,
    RunDefinition,
    RunPrepareResult,
    VirtualPreparationError,
    register_run_preprocessor,
)

TABLE = "[CPU.cpu0.plugins.bind]"

# Limits of the runtime side (runtime/bind.h).
MAX_TRIGGERS = 256
MAX_REGISTER_UPDATES = 256
MAX_STARTUP_STEPS = 64
MAX_BASIC_BLOCKS = 1024
MAX_EDGES = 4096

# The stack the firmware's startup code runs on. Every run of the function gets a stack of
# its own from the runtime side.
DEFAULT_STARTUP_STACK_POINTER = 0x20000600
# A collection that produces nothing is stopped after this long.
DEFAULT_TIME_LIMIT_SECONDS = 5.0

TRIGGER_ACTIONS = {
    "function": ("randargs", "logrets"),
    "stage": ("setargs", "randargs_sub_semantics", "logrets_sub_semantics"),
}
PROGRAM_COUNTER = 15
KNOWN_SETTINGS = frozenset({
    "enabled", "workspace", "mode", "stage_number", "startup_end", "startup_skip",
    "startup_stack_pointer", "int_range", "demote_range", "float_range", "special_values",
    "special_pass", "memory_outputs", "seed", "iteration_budget", "time_limit_seconds",
})


def _setting_error(key: str, message: str) -> VirtualPreparationError:
    return VirtualPreparationError(f"{TABLE}.{key} {message}")


def _workspace_error(message: str) -> VirtualPreparationError:
    """An error in a file of the workspace; `message` starts with the file's path."""
    return VirtualPreparationError(f"{TABLE}.workspace: {message}")


def _address(value: object, key: str) -> int:
    """An address of the TOML table: an integer, or text such as "0x80001ec"."""
    try:
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise ValueError
        address = int(value, 0) if isinstance(value, str) else value
    except ValueError:
        raise _setting_error(key, f"must be an address, not {value!r}") from None
    if not 0 <= address <= 0xFFFFFFFF:
        raise _setting_error(key, f"must be a 32-bit address, not {value!r}")
    return address


def _flag(settings: dict[str, object], key: str, default: bool) -> bool:
    value = settings.get(key, default)
    if not isinstance(value, bool):
        raise _setting_error(key, "must be true or false")
    return value


def _range(settings: dict[str, object], key: str, kind: type) -> list[str] | None:
    """The two ends of a value range as text, or None when the range is not set.

    Text, because an end of a float range may be an infinity, which JSON cannot hold.
    """
    value = settings.get(key)
    if value is None:
        return None
    is_number = (lambda end: isinstance(end, int) and not isinstance(end, bool)) if kind is int \
        else (lambda end: isinstance(end, (int, float)) and not isinstance(end, bool))
    if not isinstance(value, list) or len(value) != 2 or not all(is_number(end) for end in value):
        raise _setting_error(key, f"must be a pair of {kind.__name__} numbers, [low, high]")
    return [repr(kind(end)) for end in value]


def _lines(path: Path) -> list[tuple[int, str]]:
    """The lines of a workspace file that hold something, with their line numbers."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise _workspace_error(f"cannot read {path}: {exc}") from exc
    lines = [(number, line.strip()) for number, line in enumerate(text.splitlines(), start=1)]
    return [(number, line) for number, line in lines if line and not line.startswith("#")]


def _file_address(text: str, path: Path, number: int) -> int:
    try:
        address = int(text, 0)
    except ValueError:
        raise _workspace_error(f"{path}, line {number}: {text!r} is not an address") from None
    if not 0 <= address <= 0xFFFFFFFF:
        raise _workspace_error(f"{path}, line {number}: {text!r} is not a 32-bit address")
    return address


def _read_addresses(path: Path, limit: int) -> list[int]:
    addresses = [_file_address(line, path, number) for number, line in _lines(path)]
    if len(addresses) > limit:
        raise _workspace_error(f"{path} has more than {limit} addresses")
    return addresses


def _read_edges(path: Path) -> list[list[int]]:
    edges = []
    for number, line in _lines(path):
        ends = line.replace(",", " ").split()
        if len(ends) != 2:
            raise _workspace_error(f"{path}, line {number}: expected '<source>, <target>'")
        edges.append([_file_address(end, path, number) for end in ends])
    if len(edges) > MAX_EDGES:
        raise _workspace_error(f"{path} has more than {MAX_EDGES} edges")
    return edges


def _read_triggers(path: Path, mode: str) -> list[dict[str, object]]:
    """virtuals.txt: what the runtime side does when the function reaches an address.

    A third field is the visit number of a stage trigger; without it the trigger acts
    every time its address is reached.
    """
    actions = TRIGGER_ACTIONS[mode]
    triggers = []
    for number, line in _lines(path):
        fields = line.split()
        if len(fields) < 2 or fields[1] not in actions \
                or (len(fields) > 2 and not fields[2].isdigit()):
            raise _workspace_error(
                f"{path}, line {number}: expected '<address> <action> [<visit>]' with an "
                f"action of {', '.join(actions)}")
        triggers.append({
            "address": _file_address(fields[0], path, number),
            "action": fields[1],
            "visit": int(fields[2]) if len(fields) > 2 else 0,
        })
    if len(triggers) > MAX_TRIGGERS:
        raise _workspace_error(f"{path} has more than {MAX_TRIGGERS} lines")
    return triggers


def _single_address(path: Path) -> int:
    addresses = _read_addresses(path, 1)
    if not addresses:
        raise _workspace_error(f"{path} is empty")
    return addresses[0]


def _read_register_updates(path: Path) -> list[dict[str, int]]:
    """modifier.txt: registers that get a fixed value at an address."""
    updates = []
    for number, line in _lines(path):
        fields = line.split()
        if len(fields) != 3 or not fields[1].startswith("r") or not fields[1][1:].isdigit() \
                or int(fields[1][1:]) > PROGRAM_COUNTER:
            raise _workspace_error(f"{path}, line {number}: expected '<address> r<N> <value>'")
        updates.append({
            "address": _file_address(fields[0], path, number),
            "register": int(fields[1][1:]),
            "value": _file_address(fields[2], path, number),
        })
    if len(updates) > MAX_REGISTER_UPDATES:
        raise _workspace_error(f"{path} has more than {MAX_REGISTER_UPDATES} lines")
    return updates


def _startup_steps(settings: dict[str, object], function_start: int) -> list[dict[str, object]]:
    """The jumps that lead from the firmware's reset to the function.

    The firmware runs its startup code up to `startup_end` and enters the function from
    there. Each pair [address, target] of `startup_skip` jumps over startup code that
    cannot run in the emulated machine. Without `startup_end` the function is entered at
    the last skip, or at reset when there is none: an address of null stands for reset.
    """
    skips = settings.get("startup_skip", [])
    if not isinstance(skips, list) or not all(
            isinstance(pair, list) and len(pair) == 2 for pair in skips):
        raise _setting_error("startup_skip", "must be a list of [address, target] pairs")
    steps: list[dict[str, object]] = [
        {"address": _address(pair[0], "startup_skip"), "target": _address(pair[1], "startup_skip")}
        for pair in skips
    ]
    if "startup_end" in settings:
        steps.append({"address": _address(settings["startup_end"], "startup_end"),
                      "target": function_start})
    elif steps:
        steps[-1]["target"] = function_start
    else:
        steps.append({"address": None, "target": function_start})
    if len(steps) > MAX_STARTUP_STEPS:
        raise _setting_error("startup_skip", f"has more than {MAX_STARTUP_STEPS - 1} pairs")
    return steps


def _special_pass(settings: dict[str, object]) -> str | None:
    """The value one float input per run is set to, as text ("nan", "inf", ...), or None."""
    value = settings.get("special_pass")
    if value is None:
        return None
    try:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError
        return repr(float(value))
    except ValueError:
        raise _setting_error("special_pass", f"must be a number, not {value!r}") from None


def _count(settings: dict[str, object], key: str, limit: int) -> int | None:
    value = settings.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit:
        raise _setting_error(key, f"must be an integer from 0 to {limit}")
    return value


class BindRunPreprocessor:
    """Write the runtime side's settings and input files for one collection."""

    def prepare(self, ctx: RunContext) -> RunPrepareResult:
        settings = dict(ctx.settings)
        unknown = sorted(set(settings) - KNOWN_SETTINGS)
        if unknown:
            raise _setting_error(unknown[0], "is not a setting of the plugin")
        if ctx.architecture.lower() != "arm" or ctx.machine.lower() not in ("cortexm", "cortexm7"):
            raise VirtualPreparationError(f"{TABLE} needs an ARM Cortex-M machine")

        mode = settings.get("mode", "function")
        if mode not in TRIGGER_ACTIONS:
            raise _setting_error("mode", f'must be "function" or "stage", not {mode!r}')
        stage_number = _count(settings, "stage_number", 2**31 - 1)
        if (mode == "stage") != (stage_number is not None):
            raise _setting_error(
                "stage_number", "is the stage's number on its path: required in stage mode, "
                "and only there")
        if not isinstance(settings.get("workspace"), str) or not settings["workspace"]:
            raise _setting_error("workspace", "must name the folder with the collection's inputs")
        workspace = Path(settings["workspace"]).expanduser().resolve()
        if not workspace.is_dir():
            raise _setting_error("workspace", f"is not a folder: {workspace}")

        function_start = _single_address(workspace / "function_start.txt")
        function_ends = _read_addresses(workspace / "function_ends.txt", MAX_BASIC_BLOCKS)
        if not function_ends:
            raise _workspace_error(f"{workspace / 'function_ends.txt'} is empty")

        time_limit = settings.get("time_limit_seconds", DEFAULT_TIME_LIMIT_SECONDS)
        if isinstance(time_limit, bool) or not isinstance(time_limit, (int, float)) \
                or not math.isfinite(time_limit) or time_limit < 0:
            raise _setting_error("time_limit_seconds", "must be a number of seconds, 0 for none")

        runtime_settings = {
            "mode": mode,
            "function_start": function_start,
            "function_end": max(function_ends),
            "triggers": _read_triggers(workspace / "virtuals.txt", mode),
            "register_updates": _read_register_updates(workspace / "modifier.txt"),
            "startup": {
                "stack_pointer": _address(
                    settings.get("startup_stack_pointer", DEFAULT_STARTUP_STACK_POINTER),
                    "startup_stack_pointer"),
                "steps": _startup_steps(settings, function_start),
            },
            "basic_blocks": [],
            "edges": [],
            "callee_basic_blocks": [],
            "int_range": _range(settings, "int_range", int),
            "demote_range": _range(settings, "demote_range", int),
            "float_range": _range(settings, "float_range", float),
            "special_values": _flag(settings, "special_values", True),
            "special_pass": _special_pass(settings),
            "memory_outputs": _flag(settings, "memory_outputs", False),
            "seed": _count(settings, "seed", 2**53),
            "iteration_budget": _count(settings, "iteration_budget", 2**31 - 1) or 0,
            "time_limit_seconds": float(time_limit),
        }

        copied = ["rand_setting.json", "out_setting.json"]
        if mode == "stage":
            runtime_settings["stage_number"] = stage_number
            runtime_settings["stage_start"] = _single_address(workspace / "sub_semantic_start.txt")
            runtime_settings["stage_end"] = _single_address(workspace / "sub_semantic_end.txt")
            copied.append("fstart_rand_setting.json")
        else:
            runtime_settings["basic_blocks"] = _read_addresses(
                workspace / "bb.txt", MAX_BASIC_BLOCKS)
            if (workspace / "edge.txt").is_file():
                runtime_settings["edges"] = _read_edges(workspace / "edge.txt")
            if (workspace / "callee_bb.txt").is_file():
                runtime_settings["callee_basic_blocks"] = _read_addresses(
                    workspace / "callee_bb.txt", MAX_BASIC_BLOCKS)

        artifacts = [ctx.plugin_artifact_path("settings.json")]
        artifacts[0].write_text(json.dumps(runtime_settings, indent=2) + "\n", encoding="utf-8")
        for name in copied:
            if not (workspace / name).is_file():
                raise _workspace_error(f"{workspace} has no {name}")
            artifacts.append(ctx.plugin_artifact_path(name))
            shutil.copyfile(workspace / name, artifacts[-1])
        if mode == "stage":
            # Without the file no definition reaches the stage: every memory input it finds
            # is then a new input, tied to nothing before the stage.
            definitions = workspace / "active_var_defs.json"
            artifacts.append(ctx.plugin_artifact_path("active_var_defs.json"))
            artifacts[-1].write_text(
                definitions.read_text(encoding="utf-8") if definitions.is_file() else "{}\n",
                encoding="utf-8")
        # The folder the runtime side writes the collection's results to.
        (artifacts[0].parent / "collected_data").mkdir(exist_ok=True)

        ctx.logger.info(
            "bind: %s mode, function 0x%x of %s, %d triggers", mode, function_start, workspace,
            len(runtime_settings["triggers"]))
        return RunPrepareResult(artifacts=artifacts)


register_run_preprocessor(RunDefinition(
    name="bind",
    prepare=BindRunPreprocessor(),
    enabled=lambda ctx: bool(ctx.settings.get("enabled", False)),
    help=ConfigurationHelp(
        "Sample one firmware function for formula recovery (BIND).",
        '[CPU.cpu0.plugins.bind]\nenabled = true\nworkspace = "<folder with the inputs>"\n'
        'startup_end = "0x80001ec"',
        "virtuals/bind/README.md",
    ),
))
