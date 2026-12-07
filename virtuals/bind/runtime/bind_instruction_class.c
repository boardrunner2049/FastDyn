/*
 * BIND collection module: how an instruction accesses memory.
 *
 * The type of a memory input is taken from the instruction that reads it: a float when a
 * floating-point instruction does, an integer otherwise.
 */
#include "bind.h"

#include <inttypes.h>
#include <string.h>

#include <capstone/arm.h>
#include <capstone/capstone.h>

/* How far after a float load to look for the conversion that shows its real type. */
#define CONVERSION_LOOKAHEAD 8

static csh disassembler;

void bind_open_disassembler(void) {
    if (cs_open(CS_ARCH_ARM, CS_MODE_THUMB, &disassembler) != CS_ERR_OK
        || cs_option(disassembler, CS_OPT_DETAIL, CS_OPT_ON) != CS_ERR_OK) {
        bind_fail("cannot open the Capstone disassembler");
    }
}

/* Decode instruction `index` of the block; the caller frees it with cs_free(insn, 1). */
static cs_insn *disassemble(struct qemu_plugin_tb *tb, size_t index) {
    struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, index);
    size_t size = insn ? qemu_plugin_insn_size(insn) : 0;
    cs_insn *decoded = NULL;
    uint8_t bytes[16];

    if (size == 0 || size > sizeof(bytes) || qemu_plugin_insn_data(insn, bytes, size) != size
        || cs_disasm(disassembler, bytes, size, qemu_plugin_insn_vaddr(insn), 1, &decoded) == 0) {
        return NULL;
    }
    return decoded;
}

static bool has_memory_operand(const cs_insn *insn) {
    const cs_arm *arm = &insn->detail->arm;

    for (int operand = 0; operand < arm->op_count; operand++) {
        if (arm->operands[operand].type == ARM_OP_MEM) {
            return true;
        }
    }
    return false;
}

/* Capstone gives the multiple loads and stores a register list, not a memory operand.
 * push and pop are left out: the stack slots they use are not inputs. */
static bool accesses_memory(const cs_insn *insn) {
    switch (insn->id) {
    case ARM_INS_LDM:
    case ARM_INS_LDMDA:
    case ARM_INS_LDMDB:
    case ARM_INS_LDMIB:
    case ARM_INS_STM:
    case ARM_INS_STMDA:
    case ARM_INS_STMDB:
    case ARM_INS_STMIB:
        return true;
    default:
        return has_memory_operand(insn);
    }
}

static bool is_float_register(unsigned reg) {
    return (reg >= ARM_REG_S0 && reg <= ARM_REG_S31) || (reg >= ARM_REG_D0 && reg <= ARM_REG_D31)
        || (reg >= ARM_REG_Q0 && reg <= ARM_REG_Q15);
}

static bool is_float_instruction(const cs_insn *insn) {
    const cs_detail *detail = insn->detail;

    for (uint8_t group = 0; group < detail->groups_count; group++) {
        switch (detail->groups[group]) {
        case ARM_GRP_VFP2:
        case ARM_GRP_VFP3:
        case ARM_GRP_VFP4:
        case ARM_GRP_FPARMV8:
        case ARM_GRP_NEON:
            return true;
        default:
            break;
        }
    }
    for (uint8_t operand = 0; operand < detail->arm.op_count; operand++) {
        const cs_arm_op *op = &detail->arm.operands[operand];

        if ((op->type == ARM_OP_REG && is_float_register(op->reg)) || op->type == ARM_OP_FP) {
            return true;
        }
    }
    return false;
}

static bool accesses_float_memory(const cs_insn *insn) {
    if (!is_float_instruction(insn)) {
        return false;
    }
    switch (insn->id) {
    /* As above: a register list and no memory operand. */
    case ARM_INS_VLDMIA:
    case ARM_INS_VLDMDB:
    case ARM_INS_VSTMIA:
    case ARM_INS_VSTMDB:
        return true;
    default:
        return has_memory_operand(insn);
    }
}

static bool converts_integer_to_float(const cs_insn *insn) {
    const char *mnemonic = insn->mnemonic;

    return strncmp(mnemonic, "vcvt", 4) == 0
        && (strstr(mnemonic, ".f32.u32") || strstr(mnemonic, ".f32.s32")
            || strstr(mnemonic, ".f64.u32") || strstr(mnemonic, ".f64.s32"));
}

/*
 * Does this float load read an integer? A compiler may load an integer field straight
 * into a float register and convert it there:
 *
 *     vldr          s2, [r4, #4]
 *     vldr          s4, [r4, #16]
 *     vcvt.f32.u32  s2, s2          <- reads the bits loaded into s2 as an integer
 *
 * A float sampled into such a field is a bit pattern the conversion reads as a number
 * around 10^9, which is fatal when the field is a count. The search ends at the first
 * instruction that writes the register, and at the end of the translated block.
 */
static bool float_load_reads_integer(struct qemu_plugin_tb *tb, size_t index, const cs_insn *load) {
    size_t count = qemu_plugin_tb_n_insns(tb);
    const cs_arm *arm = &load->detail->arm;
    unsigned loaded;

    /* Loads only: a store's register is the source, and a later conversion of it says
     * nothing about the memory written. */
    if (strncmp(load->mnemonic, "vldr", 4) != 0 || arm->op_count < 1
        || arm->operands[0].type != ARM_OP_REG) {
        return false;
    }
    loaded = arm->operands[0].reg;

    for (size_t next = index + 1; next < count && next <= index + CONVERSION_LOOKAHEAD; next++) {
        cs_insn *insn = disassemble(tb, next);
        const cs_arm *next_arm;
        bool converts, overwrites;

        if (!insn) {
            break;
        }
        next_arm = &insn->detail->arm;
        converts = converts_integer_to_float(insn) && next_arm->op_count >= 1
            && next_arm->operands[next_arm->op_count - 1].reg == loaded;
        overwrites = next_arm->op_count >= 1 && next_arm->operands[0].type == ARM_OP_REG
            && next_arm->operands[0].reg == loaded;
        cs_free(insn, 1);
        if (converts || overwrites) {
            return converts;
        }
    }
    return false;
}

BindMemoryAccess bind_memory_access_of_instruction(struct qemu_plugin_tb *tb, size_t index) {
    cs_insn *insn = disassemble(tb, index);
    BindMemoryAccess access = BIND_NO_MEMORY_ACCESS;

    if (!insn) {
        BIND_LOG_DEBUG("cannot disassemble instruction %zu of the block at 0x%" PRIx64, index,
                       qemu_plugin_tb_vaddr(tb));
        return BIND_NO_MEMORY_ACCESS;
    }
    if (accesses_float_memory(insn)) {
        access = float_load_reads_integer(tb, index, insn) ? BIND_INTEGER_MEMORY_ACCESS
                                                           : BIND_FLOAT_MEMORY_ACCESS;
    } else if (accesses_memory(insn)) {
        access = BIND_INTEGER_MEMORY_ACCESS;
    }
    if (access != BIND_NO_MEMORY_ACCESS) {
        BIND_LOG_DEBUG("0x%" PRIx64 ": %s %s accesses %s memory", insn->address, insn->mnemonic,
                       insn->op_str, access == BIND_FLOAT_MEMORY_ACCESS ? "float" : "integer");
    }
    cs_free(insn, 1);
    return access;
}
