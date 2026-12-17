"""Fixture-based positive and negative checks for the local proof (no input values sampled)."""

import unittest
from types import SimpleNamespace

from scopt.formats.sc_records import ScRecord
from scopt.helper_spec.collect import MD, arg_types, boundaries, literal_args, update


def at_call(raw, types=(2, 2, 2)):
    code = bytes.fromhex(raw)
    base = 0x400
    unit = SimpleNamespace(ldst_end=len(code), sites=(), code=code, insns=(), pool=(),
                           insn0_start=0, ldst=(), recovery=(), reloc=SimpleNamespace(fixups=()),
                           record=bytes(ScRecord.SIZE))
    insns = list(MD.disasm_lite(code, base))
    labels = boundaries(unit, base, insns)
    if labels is None:
        return None
    facts = {}
    for addr, size, mn, ops in insns:
        if addr in labels:
            facts.clear()
        if mn == "call":
            return literal_args(facts, types)
        update(facts, mn, ops, addr - base, False)


class TestCollector(unittest.TestCase):
    def test_immediate_register_copy_and_ignored_pointer(self):
        # edx = arbitrary value; rdi = env, call.
        self.assertEqual(
            at_call("ba 78 56 34 12 48 8b fd e8 99 00 00 00", (6, 2, 2)),
            ({"2": 0x12345678}, {"2": [0]}),
        )
        self.assertEqual(at_call("b8 49 00 00 00 89 c6 e8 99 00 00 00"), ({"1": 73}, {"1": [0, 5]}))
        self.assertEqual(at_call("31 f6 e8 99 00 00 00", (2, 6)), ({}, {}))

    def test_64bit_literal_and_zero_extension(self):
        self.assertEqual(
            at_call("48 ba 88 77 66 55 44 33 22 11 e8 99 00 00 00", (6, 6, 4))[0],
            {"2": 0x1122334455667788},
        )
        self.assertEqual(at_call("ba ff ff ff ff e8 99 00 00 00", (6, 6, 4))[0], {"2": 0xFFFFFFFF})

    def test_branch_can_skip_definition(self):
        self.assertEqual(at_call("74 05 ba 78 56 34 12 e8 99 00 00 00"), ({}, {}))

    def test_branch_into_middle_refused(self):
        self.assertIsNone(at_call("74 02 ba 78 56 34 12 e8 99 00 00 00"))

    def test_opaque_jump_is_refused(self):
        self.assertIsNone(at_call("ff e0 ba 78 56 34 12 e8 99 00 00 00"))

    def test_partial_write_unknown_instruction_and_dynamic_value(self):
        for clobber in ("b2 82", "ff c2", "8b 55 08"):
            self.assertEqual(at_call("ba 78 56 34 12 " + clobber + " e8 99 00 00 00"), ({}, {}))

    def test_relocated_constant_and_prior_call(self):
        facts = {}
        update(facts, "mov", "edx, 0x1234", 0, True)
        self.assertEqual(facts, {})
        update(facts, "mov", "edx, 0x1234", 0, False)
        update(facts, "call", "0x3245", 5, False)
        self.assertEqual(facts, {})

    def test_unknown_and_register_overflow_signatures(self):
        self.assertEqual(arg_types(7 << 3), ())
        self.assertEqual(arg_types(sum(2 << (3 * i) for i in range(1, 8))), ())
        self.assertEqual(arg_types(6 << 3 | 2 << 6 | 2 << 9), (6, 2, 2))


if __name__ == "__main__":
    unittest.main()
