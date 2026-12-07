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
/* The same for an integer load. Longer: a compiler interleaves the shifts and the move to a
 * float register with other work. The analysis that cuts a path into stages uses the same
 * number, so that no stage ends between such a load and its conversion. */
#define INTEGER_CONVERSION_LOOKAHEAD 16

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

static bool starts_with(const char *text, const char *prefix) {
    return strncmp(text, prefix, strlen(prefix)) == 0;
}

static bool starts_with_one_of(const char *text, const char *const *prefixes, size_t count) {
    for (size_t index = 0; index < count; index++) {
        if (starts_with(text, prefixes[index])) {
            return true;
        }
    }
    return false;
}

/* The register operand at `position` of the instruction, or 0 when there is none. */
static unsigned register_operand(const cs_insn *insn, int position) {
    const cs_arm *arm = &insn->detail->arm;

    if (position < 0 || position >= arm->op_count || arm->operands[position].type != ARM_OP_REG) {
        return 0;
    }
    return arm->operands[position].reg;
}

/*
 * Does this integer load read a number that the code converts to float? For example
 *
 *     ldrh          r1, [r0, #16]
 *     lsls          r1, r1, #8
 *     vmov          s2, r1
 *     vcvt.f32.u32  s2, s2
 *
 * Such an integer is data, like a float, and unlike an index or a count. Shifts and
 * extensions of the register in place may come between. The search ends when the core
 * register, or the float register it was moved to, gets another value, and at a branch,
 * a call or a return. The instructions that follow are read from guest memory, since the
 * translated block may end right after the load.
 */
static bool integer_load_is_converted_to_float(const cs_insn *load) {
    static const char *const no_destination[] = {"str", "vstr", "cmp", "cmn", "tst", "vcmp",
                                                 "push", "vmrs"};
    static const char *const in_place[] = {"lsl", "lsr", "asr", "uxt", "sxt"};
    uint64_t address = load->address + load->size;
    unsigned core = register_operand(load, 0);
    unsigned float_register = 0; /* the register the value was moved to, once it was */

    if (!starts_with(load->mnemonic, "ldr") || starts_with(load->mnemonic, "ldrd")
        || starts_with(load->mnemonic, "ldrex") || load->detail->arm.op_count < 2
        || load->detail->arm.operands[0].type != ARM_OP_REG) {
        return false;
    }

    for (int step = 0; step < INTEGER_CONVERSION_LOOKAHEAD; step++) {
        cs_insn *insn = NULL;
        uint8_t bytes[4];
        unsigned first, last;
        bool writes_first, modifies_in_place;
        bool is_decided = false, is_converted = false;

        if (virtual_read_memory(bind_context, address, sizeof(bytes), bytes) != 0
            || cs_disasm(disassembler, bytes, sizeof(bytes), address, 1, &insn) == 0) {
            break;
        }
        first = register_operand(insn, 0);
        last = register_operand(insn, insn->detail->arm.op_count - 1);
        writes_first = !starts_with_one_of(insn->mnemonic, no_destination,
                                           sizeof(no_destination) / sizeof(no_destination[0]));
        modifies_in_place = starts_with_one_of(insn->mnemonic, in_place,
                                               sizeof(in_place) / sizeof(in_place[0]));

        if (cs_insn_group(disassembler, insn, CS_GRP_JUMP)
            || cs_insn_group(disassembler, insn, CS_GRP_CALL)
            || cs_insn_group(disassembler, insn, CS_GRP_RET)) {
            is_decided = true;
        } else if (!float_register) {
            if (starts_with(insn->mnemonic, "vmov") && insn->detail->arm.op_count == 2
                && last == core) {
                float_register = first;
            } else if (writes_first && first == core) {
                /* Anything but a shift or an extension of the register itself gives it
                 * another value. */
                is_decided = !(modifies_in_place && insn->detail->arm.op_count >= 2
                               && register_operand(insn, 1) == core);
            }
        } else if (converts_integer_to_float(insn) && last == float_register) {
            is_decided = is_converted = true;
        } else if (writes_first && first == float_register) {
            is_decided = true;
        }

        address += insn->size;
        cs_free(insn, 1);
        if (is_decided) {
            return is_converted;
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
    } else if (bind_settings.stage_mode && integer_load_is_converted_to_float(insn)) {
        access = BIND_CONVERTED_INTEGER_MEMORY_ACCESS;
    } else if (accesses_memory(insn)) {
        access = BIND_INTEGER_MEMORY_ACCESS;
    }
    if (access != BIND_NO_MEMORY_ACCESS) {
        static const char *const names[] = {
            [BIND_INTEGER_MEMORY_ACCESS] = "integer",
            [BIND_FLOAT_MEMORY_ACCESS] = "float",
            [BIND_CONVERTED_INTEGER_MEMORY_ACCESS] = "converted integer",
        };

        BIND_LOG_DEBUG("0x%" PRIx64 ": %s %s accesses %s memory", insn->address, insn->mnemonic,
                       insn->op_str, names[access]);
    }
    cs_free(insn, 1);
    return access;
}
