/* Diagnostic only. Pass hexadecimal PCs for gate, poll, RX, TX and idle
 * entry/end. */
#include <qemu-plugin.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;
enum point { GATE, POLL, RX, TX, IDLE, WFI };
static uint64_t pc[6], hits[6], empty, intervals, empty_ns, total_ns, start,
    last;
static int gates, active, traffic;
static uint64_t stamp(void) {
  struct timespec t;
  clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t);
  return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}
static void close_interval(uint64_t now) {
  if (last) {
    intervals++;
    if (!traffic) {
      empty++;
      empty_ns += now - last;
    }
  }
  traffic = 0;
  last = now;
}
static void hit(unsigned int cpu, void *arg) {
  enum point k = (uintptr_t)arg;
  (void)cpu;
  if (k == GATE) {
    ++gates;
    if (gates >= 3 && gates % 2) {
      active = 1;
      intervals = empty = empty_ns = last = 0;
      traffic = 0;
      memset(hits, 0, sizeof(hits));
      start = stamp();
    } else if (active) {
      uint64_t now = stamp();
      close_interval(now);
      total_ns = now - start;
      active = 0;
      fprintf(stderr,
              "POLL_AUDIT phase=%d polls=%" PRIu64 " no_packet=%" PRIu64
              " rx=%" PRIu64 " tx=%" PRIu64 " idle=%" PRIu64
              " wait_insns=%" PRIu64 " no_packet_ns=%" PRIu64
              " window_ns=%" PRIu64 "\n",
              gates / 2 - 1, intervals, empty, hits[RX], hits[TX], hits[IDLE],
              hits[WFI], empty_ns, total_ns);
    }
  } else if (active) {
    hits[k]++;
    if (k == POLL)
      close_interval(stamp());
    if (k == RX || k == TX)
      traffic = 1;
  }
}
static void translate(qemu_plugin_id_t id, struct qemu_plugin_tb *tb) {
  (void)id;
  for (size_t i = 0; i < qemu_plugin_tb_n_insns(tb); i++) {
    struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
    uint64_t addr = qemu_plugin_insn_vaddr(insn);
    unsigned k;
    for (k = 0; k < IDLE; k++)
      if (addr == pc[k])
        break;
    if (k == IDLE && !(addr >= pc[IDLE] && addr < pc[5]))
      k = WFI;
    if (k == WFI) {
      unsigned char data[2];
      if (qemu_plugin_insn_size(insn) != 2 ||
          qemu_plugin_insn_data(insn, data, 2) != 2 ||
          (data[0] != 0x30 && data[0] != 0x20) || data[1] != 0xbf)
        continue;
    }
    qemu_plugin_register_vcpu_insn_exec_cb(insn, hit, QEMU_PLUGIN_CB_NO_REGS,
                                           (void *)(uintptr_t)k);
  }
}
QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id,
                                           const qemu_info_t *info, int argc,
                                           char **argv) {
  (void)info;
  if (argc != 6)
    return -1;
  for (int i = 0; i < 6; i++)
    pc[i] = strtoull(argv[i], NULL, 16);
  qemu_plugin_register_vcpu_tb_trans_cb(id, translate);
  return 0;
}
