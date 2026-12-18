/* Trace the existing suite images. Arguments are ELF symbol addresses. */
#include <qemu-plugin.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;
enum event { MARK, IDLE, WAIT, UART };
static uint64_t gate_pc, idle_begin, idle_end, uart_pc, counts[4];
static unsigned marks;
static void observe(unsigned cpu, void *opaque) {
  (void)cpu;
  enum event e = (uintptr_t)opaque;
  if (e == MARK) {
    marks++;
    if (marks % 2)
      counts[IDLE] = counts[WAIT] = counts[UART] = 0;
    else
      fprintf(stderr, "ACTIVITY %u %llu %llu %llu\n", marks / 2 - 1,
              (unsigned long long)counts[IDLE],
              (unsigned long long)counts[WAIT],
              (unsigned long long)counts[UART]);
  } else if (marks % 2)
    counts[e]++;
}
static void add(struct qemu_plugin_insn *insn, enum event e) {
  qemu_plugin_register_vcpu_insn_exec_cb(insn, observe, QEMU_PLUGIN_CB_NO_REGS,
                                         (void *)(uintptr_t)e);
}
static void translate(qemu_plugin_id_t id, struct qemu_plugin_tb *tb) {
  (void)id;
  for (size_t i = 0; i < qemu_plugin_tb_n_insns(tb); i++) {
    struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
    uint64_t addr = qemu_plugin_insn_vaddr(insn);
    if (addr == gate_pc)
      add(insn, MARK);
    if (addr >= idle_begin && addr < idle_end)
      add(insn, IDLE);
    if (addr == uart_pc)
      add(insn, UART);
    unsigned char b[4];
    size_t n = qemu_plugin_insn_data(insn, b, sizeof(b));
    if ((n == 2 && b[1] == 0xbf && (b[0] == 0x20 || b[0] == 0x30)) ||
        (n == 4 && b[0] == 0xaf && b[1] == 0xf3 && b[3] == 0x80 &&
         (b[2] == 2 || b[2] == 3)))
      add(insn, WAIT);
  }
}
QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id,
                                           const qemu_info_t *info, int argc,
                                           char **argv) {
  (void)info;
  if (argc != 4)
    return -1;
  gate_pc = strtoull(argv[0], NULL, 16);
  idle_begin = strtoull(argv[1], NULL, 16);
  idle_end = strtoull(argv[2], NULL, 16);
  uart_pc = strtoull(argv[3], NULL, 16);
  qemu_plugin_register_vcpu_tb_trans_cb(id, translate);
  return 0;
}
