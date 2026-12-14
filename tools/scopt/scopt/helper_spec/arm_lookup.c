/* SPDX-License-Identifier: GPL-2.0-or-later */
#include "qemu/osdep.h"
#include "cpu.h"
#include "accel/tcg/getpc.h"
#include "tcg/supercache.h"

#ifndef CONFIG_USER_ONLY
/*
 * For a proven exit, scopt names a helper by its (flags, cs_base) pair.
 * Each entry has helper_lookup_tb_ptr's ABI, including the original TB
 * return address used by the profiler. The guest destination PC is live.
 * The live_thumb forms also read the Thumb bit written by interworking
 * branches. All remaining translation state is fixed by the offline proof.
 *
 * These privileged nonsecure M-profile keys cover thread/handler mode,
 * lazy FP stacking, and FP context creation, outside IT blocks.
 */
G_STATIC_ASSERT(R_TBFLAG_AM32_THUMB_MASK == 0x800000);

#define SCOPT_ARM_LOOKUP(name, flags, base)                                    \
    const void *name(CPUARMState *env);                                        \
    const void *name(CPUARMState *env)                                         \
    {                                                                          \
        return tcg_lookup_tb_ptr_proven_state(env_cpu(env), env->regs[15],     \
                                              flags, base, GETPC());           \
    }

#define SCOPT_M4_CONTEXT(f, low)                                               \
    SCOPT_ARM_LOOKUP(scopt_lookup_tb_ptr_arm_f##f##_b0000000000800##low,      \
                     0x##f, R_TBFLAG_AM32_THUMB_MASK | 0x##low)               \
    SCOPT_ARM_LOOKUP(scopt_lookup_tb_ptr_arm_live_thumb_f##f##_b0000000000000##low, \
                     0x##f, FIELD_DP64(0x##low, TBFLAG_AM32, THUMB, env->thumb))

#define SCOPT_M4_CONTEXTS(f)      \
    SCOPT_M4_CONTEXT(f, 400)      \
    SCOPT_M4_CONTEXT(f, 401)      \
    SCOPT_M4_CONTEXT(f, 404)      \
    SCOPT_M4_CONTEXT(f, 405)      \
    SCOPT_M4_CONTEXT(f, 408)      \
    SCOPT_M4_CONTEXT(f, 409)      \
    SCOPT_M4_CONTEXT(f, 40c)      \
    SCOPT_M4_CONTEXT(f, 40d)

SCOPT_M4_CONTEXTS(00000010)
SCOPT_M4_CONTEXTS(00000110)

/* scopt is a separate, offline caller. Root this table in the final link so
 * LTO and section GC retain the symbols and callable entries it authenticates.
 * The version-1 ABI is a NULL-terminated sequence of (name, function) pairs.
 */
typedef struct ScoptArmLookupExport {
    const char *name;
    const void *(*func)(CPUARMState *);
} ScoptArmLookupExport;

#undef SCOPT_ARM_LOOKUP
#define SCOPT_ARM_LOOKUP(name, flags, base) { #name, name },
__attribute__((used, retain))
const ScoptArmLookupExport scopt_arm_lookup_catalog_v1[] = {
    SCOPT_M4_CONTEXTS(00000010)
    SCOPT_M4_CONTEXTS(00000110)
    { NULL, NULL }
};

#undef SCOPT_M4_CONTEXTS
#undef SCOPT_M4_CONTEXT
#undef SCOPT_ARM_LOOKUP
#endif
