"""Check the native ABI of scalar VFP calls before a public direct Thumb call."""
from capstone import x86 as X

from .analysis.hostops import reg_family
from .fp_bl_variants import variant_base
from .memory_bl_contract import FP_STATUS_ARGUMENTS
from .ram_bl import _pool_call


def _status_register(symbol):
    return {1: X.X86_REG_RSI, 2: X.X86_REG_RDX}.get(FP_STATUS_ARGUMENTS.get(variant_base(symbol) or symbol))


def _status_argument(ops, call_index, rejoins, flag_offset, register):
    # A returning helper may have clobbered the argument register. Require its
    # full-width definition on the same straight-line path as the call.
    if register is None:
        return False
    family = ops[call_index].reg_name(register)
    for i in range(call_index - 1, -1, -1):
        op = ops[i]
        if ops[i + 1].address in rejoins or op.mnemonic == "call" or op.mnemonic.startswith("j"):
            return False
        if any((reg_family(op.reg_name(r)) or (None,))[0] == family for r in op.regs_access()[1]):
            if (op.mnemonic != "lea" or len(op.operands) != 2 or op.addr_size != 8
                    or any(op.prefix)):
                return False
            dst, arg = op.operands
            return (dst.type == X.X86_OP_REG and dst.reg == register
                    and arg.type == X.X86_OP_MEM and arg.mem.base == X.X86_REG_RBP
                    and not arg.mem.index and not arg.mem.segment and arg.mem.disp == flag_offset)
    return False


def proved_fp_calls(unit, normal, tail, binding, ops, index):
    """Return the authenticated call offsets or an empty set on a failed obligation."""
    helpers = binding.fp_helpers
    field = "vfp.fp_status[0].float_exception_flags"
    layout = binding.lookup.layout
    if not helpers or not layout.has_field(field):
        return set()
    flags = layout.field(field)
    if not flags.exact or flags.size != 2:
        return set()
    rejoins = {m.raddr_off for m in unit.ldst}
    offsets = set()
    for site in normal:
        if site.insn_off == tail.off + 3:
            continue
        symbol = helpers.get(site.value)
        i = index.get(site.insn_off)
        if (symbol is None or i is None or site.insn_off >= tail.off
                or site.insn_idx is None or not 0 <= site.insn_idx < tail.insn_idx
                or site.insn_off in offsets
                or not unit.insns[site.insn_idx].host_start <= site.insn_off < unit.insns[site.insn_idx].host_end
                or not _pool_call(unit, site, ops[i], site.value)
                or not any(h.id == site.aux and h.func == site.value and h.symbol == symbol
                           and h.name == symbol.removeprefix("helper_") and h.module == binding.lookup.module
                           for h in unit.bindings.helpers)
                or not _status_argument(ops, i, rejoins, flags.off, _status_register(symbol))):
            return set()
        offsets.add(site.insn_off)
    return offsets
