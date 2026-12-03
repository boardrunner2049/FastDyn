# SPDX-License-Identifier: GPL-2.0-or-later
"""Loaded inside host GDB by helper_model_closure.py, with a stopped Cortex-M4 vCPU."""
from collections import Counter
from functools import lru_cache
import json
from pathlib import Path

import gdb


def location(expression):
    field = gdb.parse_and_eval(expression)
    return int(field.address), field.type.sizeof


def get(span):
    address, length = span
    return bytes(gdb.selected_inferior().read_memory(address, length))


def put(span, data):
    assert len(data) == span[1]
    gdb.selected_inferior().write_memory(span[0], data)


@lru_cache(maxsize=1)
def layout(env_address):
    env = f"((CPUARMState*){env_address})"
    nvic = f"({env}->nvic)"
    assert int(gdb.parse_and_eval(f"&{nvic}->cpu->env")) == env_address
    assert int(gdb.parse_and_eval(f"{env}->features")) == EXPECTED_FEATURES
    fields = {
        "control": "v7m.control[0]", "exception": "v7m.exception",
        "faultmask": "v7m.faultmask[0]", "ccr": "v7m.ccr[0]", "cpacr": "v7m.cpacr[0]",
        "mdscr": "cp15.mdscr_el1", "oslsr": "cp15.oslsr_el1", "osdlr": "cp15.osdlr_el1",
        "fpcr": "vfp.fpcr", "fpsr": "vfp.fpsr", "vec_len": "vfp.vec_len",
        "vec_stride": "vfp.vec_stride", "flags": "hflags.flags", "flags2": "hflags.flags2",
    }
    spans = {name: location(f"{env}->{field}") for name, field in fields.items()}
    spans["nmi"] = location(f"{nvic}->vectors[2].active")
    spans["hardfault"] = location(f"{nvic}->vectors[3].active")
    assert int(gdb.parse_and_eval(f"{env}->v7m.secure")) == 0
    return spans, location("*" + env), location("*" + nvic)


def inputs(case, ccr):
    # Cartesian product of privilege/handler, three priority sources, CPACR,
    # alignment and debug fields. The M-profile CPU has no architectural MDSCR.SS.
    mode = case & 3
    priority = (case >> 2) & 7
    cp = (case >> 5) & 3
    align = (case >> 7) & 1
    handler = mode >= 2
    exception = 0
    if handler:
        exception = 15
        if priority & 4:
            exception = 2
        elif priority & 2:
            exception = 3
    return {
        "control": 4 + (mode & 1), "exception": exception,
        "faultmask": priority & 1, "hardfault": (priority >> 1) & 1, "nmi": (priority >> 2) & 1,
        "ccr": (ccr & ~8) | (8 * align), "cpacr": (cp << 20) | (cp << 22),
        "mdscr": 0xc000 if case & 256 else 0, "oslsr": (case >> 1) & 1, "osdlr": (case >> 2) & 1,
        "fpcr": (0, 0x01000000, 0x02000000, 0x00400000)[(case >> 1) & 3],
        "fpsr": ((case % 16) << 28) | (case % 32), "vec_len": case % 8, "vec_stride": case % 4,
        "flags": 0xa5a5a5a5, "flags2": 0x5a5a5a5aa5a5a5a5,
    }


def check_key(values, flags, flags2):
    privileged = bool(values["exception"]) or not (values["control"] & 1)
    negative = bool(values["faultmask"] or values["nmi"] or values["hardfault"])
    cp = (values["cpacr"] >> 20) & 3
    fp_exception = not (cp == 3 or (cp == 1 and privileged))
    assert ((flags >> 4) & 15) == int(privileged) + 2 * int(negative)
    assert ((flags >> 8) & 3) == int(fp_exception)
    assert ((flags >> 10) & 1) == bool(values["ccr"] & 8)
    assert flags2 & 1 == bool(values["exception"])
    assert not flags & 2  # no AArch64 software step on ARMv7-M


def integer(span):
    return int.from_bytes(get(span), "little")


class Rebuild(gdb.Breakpoint):
    def __init__(self, symbol):
        super().__init__("*" + symbol, internal=True)
        self.calls = 0
        self.natural = Counter()
        self.keys = []
        self.current_case = None
        self.return_breakpoints = {}
        self.failure = None

    def stop(self):
        try:
            self.enter()
            return False
        except Exception as exc:
            self.failure = f"helper entry, case {self.calls}: {exc!r}"
            return True

    def enter(self):
        address = int(gdb.parse_and_eval("$rdi"))  # x86-64 SysV helper argument
        fields, env, nvic = layout(address)
        natural = tuple(integer(fields[name]) for name in ("exception", "faultmask", "nmi", "hardfault"))
        self.natural[natural] += 1
        case = self.calls
        self.calls += 1
        if case >= 512:
            return
        assert self.current_case is None and natural == (0, 0, 0, 0)
        values = inputs(case, integer(fields["ccr"]))
        saved = {key: get(fields[key]) for key in values}
        for key, value in values.items():
            put(fields[key], value.to_bytes(fields[key][1], "little"))
        self.current_case = case, fields, env, nvic, values, saved, get(env), get(nvic)
        # The specialized wrapper tail-calls this local routine. Read the actual
        # translated caller continuation and intercept before guest execution resumes.
        pc = int(gdb.parse_and_eval("*(uintptr_t*)$rsp"))
        if pc not in self.return_breakpoints:
            self.return_breakpoints[pc] = Returned(pc, self)

    def finish_case(self):
        case, fields, env, nvic, values, saved, original_env, original_nvic = self.current_case
        flags, flags2 = (integer(fields[k]) for k in ("flags", "flags2"))
        assert get(nvic) == original_nvic, "unexpected NVIC write"
        new_env = bytearray(get(env))
        for key in ("flags", "flags2"):
            start = fields[key][0] - env[0]
            end = start + fields[key][1]
            new_env[start:end] = original_env[start:end]
        assert new_env == original_env, "unexpected CPU write outside cached flags"
        for key, data in saved.items():
            put(fields[key], data)
        check_key(values, flags, flags2)
        assert len(self.keys) == case
        self.keys.append([flags, flags2])
        self.current_case = None


class Returned(gdb.Breakpoint):
    def __init__(self, pc, rebuild):
        super().__init__(f"*{pc}", internal=True)
        self.rebuild = rebuild

    def stop(self):
        if self.rebuild.current_case is None:
            return False
        try:
            self.rebuild.finish_case()
            return False
        except Exception as exc:
            self.rebuild.failure = f"helper return, case {self.rebuild.calls - 1}: {exc!r}"
            return True


def report(path):
    assert CHECK.failure is None, CHECK.failure
    assert CHECK.current_case is None and len(CHECK.keys) == 512
    expected = {(0, 0, 0, 0): 512, (0, 1, 0, 0): 1, (2, 0, 1, 0): 1,
                (3, 0, 0, 1): 1, (15, 0, 0, 0): 1}
    assert CHECK.natural == expected, CHECK.natural
    Path(path).write_text(json.dumps({"keys": CHECK.keys, "calls": CHECK.calls}))


CHECK = Rebuild(REBUILD_SYMBOL)
