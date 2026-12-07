/* BIND collection module: guest registers, by the names the settings files use. */
#include "bind.h"

#include <stdlib.h>
#include <string.h>

#include <fastdyn/arch/arm_v7m.h>

/* Where QEMU keeps the double register dN: number 26 + N when it is written, and entry
 * 17 + N of its register list when it is read. sN is one half of d(N/2). */
#define DOUBLE_REGISTER_WRITE_NUMBER 26
#define DOUBLE_REGISTER_LIST_INDEX 17

#define SINGLE_REGISTER_COUNT 32
#define DOUBLE_REGISTER_COUNT 16

int bind_register_number_of(const char *name) {
    char *end;
    unsigned long index;

    if (strcmp(name, "sp") == 0) {
        return VIRTUAL_ARM_V7M_SP;
    }
    if (strcmp(name, "lr") == 0) {
        return VIRTUAL_ARM_V7M_LR;
    }
    if (strcmp(name, "pc") == 0) {
        return VIRTUAL_ARM_V7M_PC;
    }
    if ((name[0] == 'r' || name[0] == 's' || name[0] == 'd') && name[1] >= '0' && name[1] <= '9') {
        index = strtoul(name + 1, &end, 10);
        if (*end == '\0') {
            if (name[0] == 'r' && index <= VIRTUAL_ARM_V7M_PC) {
                return VIRTUAL_ARM_V7M_R0 + (int)index;
            }
            if (name[0] == 's' && index < SINGLE_REGISTER_COUNT) {
                return BIND_REGISTER_S0 + (int)index;
            }
            if (name[0] == 'd' && index < DOUBLE_REGISTER_COUNT) {
                return BIND_REGISTER_S0 + (int)index;
            }
        }
    }
    bind_fail("unrecognized register name '%s'", name);
}

uint32_t bind_read_register_32(int reg) {
    return virtual_read_register(bind_context, reg);
}

uint64_t bind_read_double_register(int reg) {
    uint64_t value = 0;
    size_t size = 0;
    int index = reg - BIND_REGISTER_S0;

    if (index < 0 || index >= DOUBLE_REGISTER_COUNT) {
        bind_fail("register %d is not a double register", reg);
    }
    if (virtual_read_register_bytes(bind_context, DOUBLE_REGISTER_LIST_INDEX + index, &value,
                                    sizeof(value), &size) != 0 || size != sizeof(value)) {
        bind_fail("cannot read double register d%d", index);
    }
    return value;
}

void bind_write_register_32(int reg, uint32_t value) {
    uint32_t halves[2];
    int index = reg - BIND_REGISTER_S0;

    if (index < 0) {
        virtual_write_register(bind_context, reg, value);
        return;
    }
    /* QEMU writes a double register as a whole, and virtual_write_register() would clear
     * the half that is not written: read that half and write both. */
    halves[index % 2] = value;
    halves[(index + 1) % 2] = virtual_read_register(bind_context, (index % 2) ? reg - 1 : reg + 1);
    virtual_write_register_bytes(bind_context, DOUBLE_REGISTER_WRITE_NUMBER + index / 2, halves,
                                 sizeof(halves));
}

void bind_write_double_register(int reg, uint64_t value) {
    int index = reg - BIND_REGISTER_S0;

    if (index < 0 || index >= DOUBLE_REGISTER_COUNT) {
        bind_fail("register %d is not a double register", reg);
    }
    virtual_write_register_bytes(bind_context, DOUBLE_REGISTER_WRITE_NUMBER + index, &value,
                                 sizeof(value));
}
