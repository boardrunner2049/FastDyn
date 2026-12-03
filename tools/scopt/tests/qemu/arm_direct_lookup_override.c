/* Test-only QOM subtype that overrides the Cortex-M4 TB getter. */
#include "qemu/osdep.h"
#include "qemu/module.h"
#include "hw/core/cpu.h"
#include "accel/tcg/cpu-ops.h"

static TCGTBCPUState (*parent_get)(CPUState *cpu);
static TCGCPUOps override_ops;
static unsigned override_calls;

static TCGTBCPUState override_get(CPUState *cpu)
{
    if (!override_calls++) {
        fprintf(stderr, "direct-lookup-test: forwarded overridden getter\n");
    }
    return parent_get(cpu);
}

static void override_class_init(ObjectClass *oc, const void *data)
{
    CPUClass *cc = CPU_CLASS(oc);

    override_ops = *cc->tcg_ops;
    parent_get = override_ops.get_tb_cpu_state;
    override_ops.get_tb_cpu_state = override_get;
    cc->tcg_ops = &override_ops;
}

static const TypeInfo override_type = {
    .name = "cortex-m4-getter-override-arm-cpu",
    .parent = "cortex-m4-arm-cpu",
    .class_init = override_class_init,
};

static void override_types(void)
{
    type_register_static(&override_type);
}

type_init(override_types)
