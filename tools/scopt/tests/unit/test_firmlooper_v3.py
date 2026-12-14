"""FirmLooper v3: analysis revision 2, task_end, isb_boundary and the selection summary.

Revision 1 (modes firmlooper and firmlooper-v2) must stay byte-identical; the
golden values below were recorded with the code before revision 2 existed.
Top-level imports are limited to names that predate revision 2, so the
revision-1 fixtures and digests can be regenerated against an older tree.
"""

import hashlib
import json
import os
from dataclasses import replace
from types import SimpleNamespace

import pytest
from keystone import KS_ARCH_ARM, KS_MODE_THUMB, Ks

from scopt.analysis.firmware_calls import discover_firmware_calls
from scopt.analysis.task_loops import discover_task_loops
from scopt.decode.guest_symbols import GuestFunc, GuestImage
from scopt.formats.enums import Encoding, SiteKind
from scopt.formats.scm_v1 import ScmSite, ScmStaticExit
from scopt.ids import TBKey

from ..synth.builders import SynthUnit
from ..synth.fake_snapshot import fake_snapshot
from .test_task_loops import _FOREVER, _image


def asm(pc, source):
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm(source, pc)[0])


# -- word jump tables (A3) ----------------------------------------------------

# task @0x1040:
# loop: bl wait_for_input; cmp r0,#2; bhi.w dflt; adr r2,table; ldr.w pc,[r2,r0,lsl #2]
# table @0x1050: .word case0|1, case1|1, case2|1
# case0 @105c: bl wait_for_input; b loop   case1 @1062: bl wait_for_input; b loop
# case2 @1068: b done   dflt @106a: b loop   done @106c: pop {r4,pc}
_WORD_TABLE = bytearray.fromhex(
    "00f01ef8 0228 00f21080 01a2 52f820f0 5d000000 63000000 69000000"
    " 00f010f8 eee7 00f00df8 ebe7 00e0 e9e7 10bd")
_WORD_TABLE[0x10:0x1c] = b"".join((0x1000 + o).to_bytes(4, "little") for o in (0x5d, 0x63, 0x69))
_TABLE_MAPPING = ((0x1000, "t"), (0x100c, "d"), (0x1020, "t"), (0x1050, "d"), (0x105c, "t"))


def _table_image(task=bytes(_WORD_TABLE), mapping=_TABLE_MAPPING):
    return replace(_image(task), mapping=mapping)


def _patched(offset, raw, task=_WORD_TABLE):
    data = bytearray(task)
    data[offset:offset + len(raw)] = raw
    return bytes(data)


def test_word_jump_table_cases_join_the_task_cfg_in_revision_2():
    rev1 = discover_task_loops(_table_image(), include_terminal=True)
    assert rev1.tasks[0]["jump_tables"] == {}
    assert rev1.tasks[0]["status"] == "no_closed_task_loop"
    assert "analysis_revision" not in rev1.report()
    loops = discover_task_loops(_table_image(), include_terminal=True, revision=2)
    task, = loops.tasks
    assert task["jump_tables"] == {"0x104c": ["0x105c", "0x1062", "0x1068"]}
    # The switch is no longer an unknown exit, but the loop still ends in a return.
    assert task["status"] == "no_closed_task_loop"
    assert loops.report()["cfg_rules"] == {"jump_tables": ["tbb", "tbh", "ldr_pc_word"],
                                           "patched_entries": True}
    loops = discover_task_loops(_table_image(), include_terminal=True, revision=2, task_end=True)
    assert loops.call_pcs == {0x1040, 0x105c, 0x1062}
    cycle, = [c for c in loops.tasks[0]["cycles"] if c["status"] == "selected"]
    assert cycle["classification"] == "persistent_with_terminal_exit"
    assert cycle["terminal_kinds"] == ["task_return"]
    assert loops.tasks[0]["selected_call_pcs"] == ["0x1040", "0x105c", "0x1062"]
    assert loops.report()["loop_rule"] == (
        "dominating header with closed, classified-terminal or task-return exits")


# Every table word points at the loop head 0x1040.
_HEAD_WORDS = _patched(0x10, (0x1041).to_bytes(4, "little") * 3)


def _task_ending_at(image, end):
    funcs = tuple(replace(f, end=end) if f.name == "task" else f for f in image.funcs)
    return replace(image, funcs=funcs, _starts=[])


@pytest.mark.parametrize("variant", ["no_data_mapping", "arm_state_word", "unguarded",
                                     "base_is_index", "branch_to_adr", "branch_to_ldr",
                                     "cmp_other_register", "table_past_function",
                                     "code_inside_table", "target_inside_instruction",
                                     "adr_other_register", "index_lsl_1"])
def test_word_jump_table_guards(variant):
    image = {
        "no_data_mapping": lambda: _table_image(mapping=_TABLE_MAPPING[:3]),
        # Word 0 without the Thumb bit.
        "arm_state_word": lambda: _table_image(_patched(0x10, (0x105c).to_bytes(4, "little"))),
        # bhi.w dflt -> nop; nop: the index is no longer bounded.
        "unguarded": lambda: _table_image(_patched(0x6, bytes.fromhex("00bf00bf"))),
        # cmp r0; adr r0,table; ldr.w pc,[r0,r0,lsl #2]
        "base_is_index": lambda: _table_image(_patched(0xa, asm(0x104a, "adr r0, #4")
                                                       + asm(0x104c, "ldr.w pc,[r0,r0,lsl #2]"))),
        # dflt: b adr / b ldr bypasses the range check.
        "branch_to_adr": lambda: _table_image(_patched(0x2a, asm(0x106a, "b 0x104a"))),
        "branch_to_ldr": lambda: _table_image(_patched(0x2a, asm(0x106a, "b 0x104c"))),
        # cmp r1,#2 bounds a register the ldr does not index with.
        "cmp_other_register": lambda: _table_image(_patched(0x4, asm(0x1044, "cmp r1, #2"))),
        # The task symbol ends inside the table (its words all point at the
        # loop head, so every target is still a decoded instruction).
        "table_past_function": lambda: _task_ending_at(_table_image(_HEAD_WORDS), 0x1058),
        # A $t mapping symbol inside the table.
        "code_inside_table": lambda: _table_image(
            mapping=_TABLE_MAPPING[:4] + ((0x1058, "t"),) + _TABLE_MAPPING[4:]),
        # Word 0 points at the second halfword of case0's bl.
        "target_inside_instruction": lambda: _table_image(
            _patched(0x10, (0x105f).to_bytes(4, "little"))),
        # adr r3,table; ldr.w pc,[r2,r0,lsl #2]
        "adr_other_register": lambda: _table_image(_patched(0xa, asm(0x104a, "adr r3, #4"))),
        "index_lsl_1": lambda: _table_image(_patched(0xc, asm(0x104c, "ldr.w pc,[r2,r0,lsl #1]"))),
    }[variant]()
    loops = discover_task_loops(image, include_terminal=True, revision=2, task_end=True)
    assert loops.tasks[0]["jump_tables"] == {}
    assert not loops.call_pcs


def test_word_jump_table_guard_controls():
    """The guard variants above differ from an accepted table only in that guard."""
    from capstone import arm as A

    from scopt.analysis.rtos_cfg import _word_table, decode_function
    from scopt.decode.thumb_sem import _md

    loops = discover_task_loops(_table_image(_HEAD_WORDS), include_terminal=True, revision=2)
    assert loops.tasks[0]["jump_tables"] == {"0x104c": ["0x1040"]}
    # Thumb-2 has no LDR (register) form with writeback, and an IT block that
    # predicated the ldr would also predicate the adr just before it, so no
    # encoding reaches these two guards; check them on stand-ins.
    image = _table_image()
    func = image.func_at(0x1040)
    insns = decode_function(image, func, image.code_ranges(), _md())
    prev = {i.address + i.size: i for i in insns.values()}
    ldr = insns[0x104c]
    stand_in = SimpleNamespace(id=ldr.id, cc=ldr.cc, operands=ldr.operands,
                               writeback=ldr.writeback, address=ldr.address)
    assert _word_table(image, func, insns, prev, stand_in) == (
        (0x105c, 0x1062, 0x1068), (0x104c, 0x104a, 0x1046))
    assert _word_table(image, func, insns, prev, _namespace_with(stand_in, cc=A.ARM_CC_LS)) is None
    assert _word_table(image, func, insns, prev, _namespace_with(stand_in, writeback=True)) is None


# -- task_end ------------------------------------------------------------------

# head: bl wait_for_input; cmp r0,#0; bne head; bx lr; dead: b dead
_FINITE = bytes.fromhex("00f01ef8 0028 fbd1 7047 fee7")


def test_task_return_is_terminal_only_for_recovered_roots_with_task_end():
    rev1 = discover_task_loops(_image(_FINITE), include_terminal=True)
    assert not rev1.call_pcs
    assert "blocking_exits" not in rev1.tasks[0]["cycles"][0]
    loops = discover_task_loops(_image(_FINITE), include_terminal=True, revision=2)
    assert not loops.call_pcs
    cycle = loops.tasks[0]["cycles"][0]
    assert cycle["status"] == "cycle_has_exit"
    assert cycle["blocking_exits"] == {"0x1048": ["normal_return"]}
    assert loops.tasks[0]["task_end"] is False
    loops = discover_task_loops(_image(_FINITE), include_terminal=True, revision=2, task_end=True)
    assert loops.call_pcs == {0x1040}
    assert loops.tasks[0]["task_end"] is True
    assert loops.tasks[0]["cycles"][0]["terminal_kinds"] == ["task_return"]
    # head: bl; cmp r0,#0; it eq; bxeq lr; b head -- a predicated return stays unknown.
    predicated = bytes.fromhex("00f01ef8 0028 08bf 7047 f9e7")
    loops = discover_task_loops(_image(predicated), include_terminal=True, revision=2,
                                task_end=True)
    assert not loops.call_pcs
    assert loops.tasks[0]["cycles"][0]["blocking_exits"] == {"unknown": ["return_in_cycle"]}
    # The same body reached only through an explicit entry is not a FreeRTOS task.
    explicit = discover_task_loops(_image(_FINITE, pointer=0), ["task"], include_terminal=True,
                                   revision=2, task_end=True)
    assert not explicit.call_pcs
    assert explicit.tasks[0]["task_end"] is False
    assert explicit.report()["task_end"] is True
    with pytest.raises(ValueError, match="revision 2"):
        discover_task_loops(_image(_FINITE), include_terminal=True, task_end=True)
    with pytest.raises(ValueError, match="revision"):
        discover_task_loops(_image(_FINITE), revision=3)


def test_task_return_forms():
    from capstone import arm as A

    from scopt.analysis.task_loops import _is_return
    from scopt.decode.thumb_sem import _md

    def one(source):
        return next(_md().disasm(asm(0x1000, source), 0x1000))

    for source in ("bx lr", "pop {r4, pc}", "ldr pc, [sp], #4"):
        assert _is_return(one(source)), source
    # capstone 5 reports the post-index offset as a third operand.
    assert len(one("ldr pc, [sp], #4").operands) == 3
    for source in ("bx r3", "pop {r4, r5}", "ldr pc, [sp, #4]!", "ldr pc, [sp, #4]",
                   "ldr pc, [r1], #4"):
        assert not _is_return(one(source)), source
    # Older capstone folds the offset into a two-operand post-indexed form.
    insn = one("ldr pc, [sp, #4]!")
    two_operand = SimpleNamespace(id=insn.id, cc=insn.cc, operands=insn.operands,
                                  writeback=True, post_index=True)
    assert _is_return(two_operand)
    assert not _is_return(_namespace_with(two_operand, post_index=False))
    # Predicated returns count only for the return_in_cycle diagnosis.
    _, bxeq = _md().disasm(bytes.fromhex("08bf7047"), 0x1000)
    assert bxeq.cc == A.ARM_CC_EQ
    assert not _is_return(bxeq) and _is_return(bxeq, conditional=True)


def _namespace_with(ns, **changes):
    return SimpleNamespace(**{**vars(ns), **changes})


def test_one_shot_and_halt_loops_stay_rejected_under_task_end():
    # init: bl; subs r4,#1; bne init; main: bl; b main
    init = bytes.fromhex("00f01ef8 013c fbd1 00f01af8 fce7")
    loops = discover_task_loops(_image(init), include_terminal=True, revision=2, task_end=True)
    assert loops.call_pcs == {0x1048}
    first = next(c for c in loops.tasks[0]["cycles"] if c["header"] == "0x1040")
    assert first["status"] == "cycle_has_exit"
    assert first["blocking_exits"] == {"0x1048": ["enters_other_cycle"]}
    # loop: bl; subs r4,#1; bne loop; done: b done -- no halt seeds.
    halt = bytes.fromhex("00f01ef8 013c fbd1 fee7")
    loops = discover_task_loops(_image(halt), include_terminal=True, revision=2, task_end=True)
    assert not loops.call_pcs
    first = next(c for c in loops.tasks[0]["cycles"] if c["header"] == "0x1040")
    assert first["blocking_exits"] == {"0x1048": ["enters_other_cycle"]}
    # A bounded cleanup cycle on the exit path cannot establish termination,
    # even though the return after it is a task_return terminal.
    cleanup = bytes.fromhex("00f01ef8 0028 fbd1 013c fdd1 7047")
    loops = discover_task_loops(_image(cleanup), include_terminal=True, revision=2, task_end=True)
    assert not loops.call_pcs
    first = next(c for c in loops.tasks[0]["cycles"] if c["header"] == "0x1040")
    assert first["blocking_exits"] == {"0x1048": ["enters_other_cycle"]}
    without = discover_task_loops(_image(cleanup), include_terminal=True, revision=2)
    first = next(c for c in without.tasks[0]["cycles"] if c["header"] == "0x1040")
    assert first["blocking_exits"] == {"0x1048": ["enters_other_cycle", "normal_return"]}


def test_nested_cycle_of_selected_loop_is_reported_as_nested():
    loops = discover_task_loops(_image(_FOREVER), revision=2)
    assert loops.call_pcs == {0x104a}
    outer, inner = loops.tasks[0]["cycles"]
    assert outer["status"] == "selected" and "terminal_kinds" not in outer
    assert inner["header"] == "0x1046" and inner["status"] == "nested_in_selected_loop"
    assert "blocking_exits" not in inner
    assert loops.tasks[0]["selected_call_pcs"] == ["0x104a"]
    # Revision 1 keeps its original row.
    assert discover_task_loops(_image(_FOREVER)).tasks[0]["cycles"][1]["status"] == "cycle_has_exit"


# -- boundaries (A1, A2) ---------------------------------------------------------

def _boundary_image(reset_name="Reset_Handler", *, thumb_entries=frozenset({0x1000, 0x1030}),
                    exception_entries=frozenset({0x1030}), patch_target=0x1020,
                    systick_calls=0x1040, patch_symbol=0):
    # 1000 reset: bl main(1010)     1010 main: bl helper(1020)
    # 1030 SysTick: bl tick(1040)   1020/1040: bx lr
    # 1100: b.w <patch_target> (BOLT entry patch inside $d; a symbol of
    # ``patch_symbol`` bytes there, or none)
    data = bytearray(0x104)
    data[0x00:0x04] = asm(0x1000, "bl 0x1010")
    data[0x10:0x14] = asm(0x1010, "bl 0x1020")
    data[0x20:0x22] = asm(0x1020, "bx lr")
    data[0x30:0x34] = asm(0x1030, f"bl {systick_calls:#x}")
    data[0x40:0x42] = asm(0x1040, "bx lr")
    data[0x100:0x104] = asm(0x1100, f"b.w {patch_target:#x}")
    funcs = [GuestFunc(reset_name, 0x1000, 0x1004), GuestFunc("main", 0x1010, 0x1014),
             GuestFunc("helper", 0x1020, 0x1022), GuestFunc("SysTick_Handler", 0x1030, 0x1034),
             GuestFunc("tick", 0x1040, 0x1042)]
    if patch_symbol:
        funcs.append(GuestFunc("helper.bolt.org", 0x1100, 0x1100 + patch_symbol))
    return GuestImage("boundaries", "", ((0x1000, bytes(data)),), ((0x1000, 0x1104),),
                      tuple(funcs), ((0x1000, "t"), (0x1050, "d")),
                      exception_entries=exception_entries, thumb_entries=thumb_entries,
                      text_sections=((0x1000, 0x1104),))


def test_reset_entry_is_not_an_interrupt_root_in_revision_2():
    from scopt.analysis.rtos_boundaries import ExpansionAction, TaskBoundaries

    public, inline = ExpansionAction.PUBLIC, ExpansionAction.INLINE
    # Named reset handler, and an ISR-like name on vector word 1 (thumb_entries only).
    for image in (_boundary_image(), _boundary_image("Board_Reset_Handler"),
                  _boundary_image(thumb_entries=frozenset())):
        assert TaskBoundaries(image).classify(0x1020) is public
        rev2 = TaskBoundaries(image, revision=2)
        assert rev2.classify(0x1020) is inline
        assert rev2.classify(0x1040) is public
    assert TaskBoundaries(_boundary_image(), revision=2).reset_entries == {0x1000}
    # A reset handler that is also installed as an exception vector stays visible.
    vector = _boundary_image(exception_entries=frozenset({0x1000, 0x1030}))
    assert TaskBoundaries(vector, revision=2).classify(0x1020) is public
    assert TaskBoundaries(_boundary_image(), revision=2).explain(0x1040) == {
        "action": "public", "rule": "exception_visible", "function": "tick",
        "via": ["SysTick_Handler", "tick"]}
    assert TaskBoundaries(_boundary_image(), revision=2).explain(0x1010) == {
        "action": "inline", "rule": "application", "function": "main"}
    assert TaskBoundaries(_boundary_image()).explain(0x1020)["via"] == [
        "Reset_Handler", "main", "helper"]
    with pytest.raises(ValueError, match="revision"):
        TaskBoundaries(_boundary_image(), revision=0)


def test_explain_reports_isr_name_and_kernel_source_rules():
    from scopt.analysis.rtos_boundaries import TaskBoundaries

    # The unseeded reset handler still has an ISR-like name.
    assert TaskBoundaries(_boundary_image(), revision=2).explain(0x1000) == {
        "action": "public", "rule": "isr_name", "function": "Reset_Handler"}
    assert TaskBoundaries(_boundary_image()).explain(0x1000) == {
        "action": "public", "rule": "exception_visible", "function": "Reset_Handler",
        "via": ["Reset_Handler"]}
    kernel = replace(_boundary_image(), local_function_sources=(
        (0x1020, "FreeRTOS/Source/tasks.c"),))
    assert TaskBoundaries(kernel, revision=2).explain(0x1020) == {
        "action": "shared", "rule": "kernel_source", "function": "helper"}


def test_bolt_entry_patch_resolves_to_the_moved_function():
    from scopt.analysis.rtos_boundaries import ExpansionAction, TaskBoundaries

    image = _boundary_image(thumb_entries=frozenset())
    assert TaskBoundaries(image).classify(0x1100) is ExpansionAction.PUBLIC
    bounds = TaskBoundaries(image, revision=2)
    assert bounds.classify(0x1100) is ExpansionAction.INLINE
    assert bounds.explain(0x1100) == {"action": "inline", "rule": "application",
                                      "function": "helper", "patched_entry": "0x1100"}
    assert bounds.patched_entries_resolved == {0x1100}
    # A handler that calls the patched entry makes the moved body exception-visible.
    handler = _boundary_image("board_reset", thumb_entries=frozenset(), systick_calls=0x1100)
    bounds = TaskBoundaries(handler, revision=2)
    assert bounds.classify(0x1020) is ExpansionAction.PUBLIC
    assert bounds.explain(0x1100)["via"] == ["SysTick_Handler", "helper"]
    assert TaskBoundaries(handler).classify(0x1020) is ExpansionAction.INLINE
    # A 4-byte symbol at the patch without a $t mapping also resolves.
    symbol = _boundary_image(thumb_entries=frozenset(), patch_symbol=4)
    assert TaskBoundaries(symbol, revision=2).classify(0x1100) is ExpansionAction.INLINE
    # Outside an executable section, or into a function interior: unknown owner.
    outside = replace(image, text_sections=())
    assert TaskBoundaries(outside, revision=2).classify(0x1100) is ExpansionAction.PUBLIC
    interior = _boundary_image(thumb_entries=frozenset(), patch_target=0x1012)
    assert TaskBoundaries(interior, revision=2).explain(0x1100) == {
        "action": "public", "rule": "unknown_owner", "function": None}


def test_resolve_veneer_follows_patched_entry():
    from scopt.analysis.rtos_instances import Program

    data = bytearray(0x104)
    worker = asm(0x1000, "loop: movs r0,#0; bl 0x1100; b loop")
    data[:len(worker)] = worker
    data[0x80:0x82] = asm(0x1080, "bx lr")
    data[0x100:0x104] = asm(0x1100, "b.w 0x1080")
    image = GuestImage("patched", "", ((0x1000, bytes(data)),), ((0x1000, 0x1104),),
                       (GuestFunc("worker", 0x1000, 0x1000 + len(worker)),
                        GuestFunc("vTaskDelete", 0x1080, 0x1082)),
                       ((0x1000, "t"), (0x1100, "d")), text_sections=((0x1000, 0x1104),))
    rev1, rev2 = Program(image), Program(image, revision=2)
    assert 0x1002 not in rev1.api and 0x1100 not in rev1.terminals
    assert rev2.api[0x1002] == "vTaskDelete" and 0x1100 in rev2.terminals
    assert rev1.body(0x1101) is None and rev2.body(0x1101) == 0x1080
    # Revision 1 sees an ordinary call and a persistent loop; revision 2 sees
    # the task delete itself (compare test_veneer_to_self_delete_does_not_create_a_loop).
    assert discover_task_loops(image, ["worker"], include_terminal=True).call_pcs == {0x1002}
    assert not discover_task_loops(image, ["worker"], include_terminal=True,
                                   revision=2).instruction_pcs


def test_patched_entry_requires_an_exact_unconditional_branch():
    from scopt.analysis.rtos_cfg import patched_entry
    from scopt.decode.thumb_sem import _md

    image = _boundary_image(thumb_entries=frozenset())
    assert patched_entry(image, 0x1100, _md()) == 0x1020
    # A real function start inside $t is not a patch; neither is a conditional branch.
    assert patched_entry(image, 0x1010, _md()) is None
    data = bytearray(image.segments[0][1])
    data[0x100:0x104] = asm(0x1100, "beq.w 0x1020")
    assert patched_entry(replace(image, segments=((0x1000, bytes(data)),)), 0x1100, _md()) is None
    # A symbol at the patch may cover at most the 4-byte branch.
    assert patched_entry(_boundary_image(thumb_entries=frozenset(), patch_symbol=4),
                         0x1100, _md()) == 0x1020
    assert patched_entry(_boundary_image(thumb_entries=frozenset(), patch_symbol=8),
                         0x1100, _md()) is None
    # A branch to itself is not a patch, even when a symbol starts there.
    assert patched_entry(_boundary_image(thumb_entries=frozenset(), patch_symbol=4,
                                         patch_target=0x1100), 0x1100, _md()) is None


# -- policy ----------------------------------------------------------------------

def _sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


_REAL_ELFS = ("/data/scfix-campaign/packet/o4.elf", "/data/scfix-campaign/uart-w/bolt.elf",
              "/data/scfix-campaign/cli-w/fw/O0-fb/RTOSDemo.out")
_REAL_GOLDEN = {
    # /data/scfix-campaign/cli-w/fw/O0-fb/RTOSDemo.out
    "sha256:8c2aed59cc3d058bdf9d4f03e0434ef40cf467955027e0404071f1855a1d895d":
        "32c7d69c8e11b1c0174260ef98d2e7b49f8e13c8885a41ce920749edae94fa7c",
    # /data/scfix-campaign/packet/o4.elf
    "sha256:d638b4a0d3d1baf6d318762793ead824cc746d36a817a0205318cad9d0b65113":
        "a562a28a9a47b6d920f25161a09a39fe91b4f4c43c4ae9f83474d916e4162600",
    # /data/scfix-campaign/uart-w/bolt.elf
    "sha256:9a5dbe6d6e8fad511afb11b32319cdd4ddfd43d0e06cc90bc843052b286ad089":
        "6e06c6ec9dfc07c007046651b33b55b3ea897103efa8ee09de6c79e438a7cbe6",
}


def revision1_digest(image):
    """Digest of every revision-1 analysis output FirmLooper v1/v2 consume."""
    from capstone import arm as A

    from scopt.analysis.rtos_boundaries import TaskBoundaries
    from scopt.decode.thumb_sem import _md

    out = {}
    for terminal in (False, True):
        loops = discover_task_loops(image, include_terminal=terminal)
        out[f"report_{terminal}"] = loops.report()
        out[f"calls_{terminal}"] = sorted(loops.call_pcs)
    bounds = TaskBoundaries(image)
    targets = {f.start for f in image.funcs}
    for lo, hi in image.code_ranges():
        for insn in _md().disasm(image.read(lo, hi - lo) or b"", lo):
            if insn.id in (A.ARM_INS_B, A.ARM_INS_BL) and insn.operands \
                    and insn.operands[0].type == A.ARM_OP_IMM:
                targets.add(insn.operands[0].imm & ~1)
    out["classes"] = {hex(pc): bounds.classify(pc).value for pc in sorted(targets)}
    registered = {int(r["entry"], 16) for r in out["report_True"]["registrations"]
                  if r.get("status") == "resolved"}
    out["task_source"] = {hex(pc): bounds.classify_task_source(pc, registered).value
                          for pc in out["calls_True"]}
    return _sha(out)


def test_revision1_analysis_unchanged_on_real_images():
    from scopt.decode.guest_symbols import load_guest_image

    env = os.environ.get("SCOPT_REVISION1_ELFS")
    paths = env.split(os.pathsep) if env else _REAL_ELFS
    checked = 0
    for path in paths:
        if not os.path.isfile(path):
            continue
        image = load_guest_image(path)
        if image.sha256 not in _REAL_GOLDEN:
            continue
        assert revision1_digest(image) == _REAL_GOLDEN[image.sha256], path
        checked += 1
    if not checked:
        pytest.skip("no FirmBOLT -O4 ELF with a recorded revision-1 digest is present")
