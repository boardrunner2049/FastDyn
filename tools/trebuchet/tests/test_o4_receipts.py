import pytest

from scopt.o4 import matches_o4_receipt


@pytest.mark.parametrize(("o4", "expected"), [
    ({"pipeline": "O4", "runtime_mode": "irq"}, "irq"),
    ({"pipeline": "O4", "runtime_mode": "ordinary"}, "ordinary"),
    ({"pipeline": "O4", "runtime_mode": "sealed"}, "sealed"),
    ({"pipeline": "O4-emu", "runtime_mode": "irq"}, "irq"),
    ({"pipeline": "O4-emu", "runtime_mode": "ordinary"}, "ordinary"),
    ({"pipeline": "O4-emu", "runtime_mode": "sealed"}, "sealed"),
    ({"pipeline": "O4-irq"}, "irq"),
    ({"pipeline": "O4"}, "sealed"),
    ({"pipeline": "O4", "snapshot": {"sealed": False}}, "ordinary"),
    ({"pipeline": "O4", "runtime_mode": "sealed", "snapshot": {"sealed": False}}, "ordinary"),
    ({"pipeline": "O4-emu"}, None),
    ({"pipeline": "O4-hw", "runtime_mode": "sealed"}, None),
    ({"pipeline": "O4-irq", "runtime_mode": "sealed"}, None),
])
def test_emulator_receipt_matches_only_its_execution_mode(o4, expected):
    matches = {mode for mode in ("sealed", "ordinary", "irq") if matches_o4_receipt(o4, mode)}
    assert matches == ({expected} if expected else set())
