/*
 * Benchmark observer for unmodified stock QEMU. Compile against its public
 * plugin header. The only execution callbacks are at the two benchmark PCs.
 * QMP register/memory validation begins after the second timestamp.
 */
#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <string.h>

#include <qemu-plugin.h>

QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;

static uint64_t start_pc, end_pc, start_ns;
static int published;

static uint64_t now_ns(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) {
        abort();
    }
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static void marker(unsigned int cpu, void *end)
{
    uint64_t stamp = now_ns();
    if (!end) {
        if (start_ns || cpu) {
            abort();
        }
        start_ns = stamp;
    } else if (!published) {
        if (!start_ns || cpu) {
            abort();
        }
        published = 1;
        fprintf(stderr, "TREBUCHET_WINDOW_NS=%" PRIu64 "\n", stamp - start_ns);
    }
}

static void translate(qemu_plugin_id_t id, struct qemu_plugin_tb *tb)
{
    for (size_t i = 0; i < qemu_plugin_tb_n_insns(tb); ++i) {
        struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
        uint64_t pc = qemu_plugin_insn_vaddr(insn);
        if (pc == start_pc || pc == end_pc) {
            qemu_plugin_register_vcpu_insn_exec_cb(insn, marker, QEMU_PLUGIN_CB_NO_REGS,
                                                   pc == end_pc ? &published : NULL);
        }
    }
}

static int address(const char *str, uint64_t *pc)
{
    char *end;
    errno = 0;
    *pc = strtoull(str, &end, 0);
    return !errno && str != end && !*end && *pc;
}

QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id, const qemu_info_t *info,
                                          int argc, char **argv)
{
    if (argc != 2 || !info->system_emulation || strncmp(argv[0], "start=", 6) || !address(argv[0] + 6, &start_pc) ||
        strncmp(argv[1], "end=", 4) || !address(argv[1] + 4, &end_pc) || start_pc == end_pc) {
        return -1;
    }
    qemu_plugin_register_vcpu_tb_trans_cb(id, translate);
    return 0;
}
