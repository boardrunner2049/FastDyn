from capstone import x86 as X

from scopt.decode.x86 import decoder
from scopt.fp_bl import _status_argument


def test_fp_status_must_be_a_dominating_full_width_native_argument():
    lea = '48 8d 95 b8 2f 00 00'
    call = 'ff 15 00 00 00 00'

    def proven(body, rejoins=(), reg=X.X86_REG_RDX):
        ops = list(decoder().disasm(bytes.fromhex(body + ' ' + call), 0))
        return _status_argument(ops, len(ops) - 1, set(rejoins), 12216, reg)

    assert proven(lea + ' 89 fe')
    assert not proven('89 fe')
    assert not proven(lea + ' 66 ba b8 2f')  # a partial write to DX
    assert not proven(lea + ' 31 d2')  # EDX
    assert not proven(lea + ' ff d0')  # another returning call resets volatile facts
    assert not proven(lea + ' 74 00')
    assert not proven(lea + ' 89 fe', [7])  # a slow path can rejoin after the LEA
    assert not proven(lea.replace('95', '93'))  # RBX in place of the CPU base
    assert not proven(lea.replace('b8', 'b4'))  # another CPU field
    assert proven(lea.replace('95', 'b5'), reg=X.X86_REG_RSI)
    assert not proven(lea, reg=X.X86_REG_RSI)
    assert not proven(lea, reg=None)
