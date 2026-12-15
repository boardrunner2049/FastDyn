/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Passive M-profile helper entries selected by SCOPT after proving SYSm and
 * the write mask. Use QEMU's xPSR accessors with the configured target ABI.
 * A strong implementation from an explicitly linked catalog takes precedence. */
#include "qemu/osdep.h"
#include "cpu.h"

uint32_t scopt_spec_helper_v7m_mrs_a1_i32_0(CPUARMState *, uint32_t);
void scopt_spec_helper_v7m_msr_a1_i32_800(CPUARMState *, uint32_t, uint32_t);

__attribute__((weak, used, retain))
uint32_t scopt_spec_helper_v7m_mrs_a1_i32_0(CPUARMState *env, uint32_t reg)
{
    uint32_t mask = XPSR_NZCV | XPSR_Q;
    if (arm_feature(env, ARM_FEATURE_THUMB_DSP)) {
        mask |= XPSR_GE;
    }
    return xpsr_read(env) & mask;
}

__attribute__((weak, used, retain))
void scopt_spec_helper_v7m_msr_a1_i32_800(CPUARMState *env, uint32_t maskreg,
                                          uint32_t value)
{
    xpsr_write(env, value, XPSR_NZCV | XPSR_Q);
}
