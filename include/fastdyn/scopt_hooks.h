#ifndef FASTDYN_SCOPT_HOOKS_H
#define FASTDYN_SCOPT_HOOKS_H

#include <qemu/qemu-plugin.h>
#include <fastdyn/fastdyn-mmio.h>

bool scopt_bind_fragment(uint64_t pc, const FastDynCodeSpec *spec, const uint8_t *code,
                         size_t size, uint64_t *id);
void scopt_fragment_callbacks(uint64_t pc, struct qemu_plugin_insn *insn);
void scopt_close_fragment_registration(void);
bool scopt_bind_mmio(const FastDynMmioReplacement *r, uint64_t *id);
extern bool scopt_mmio_active;
bool scopt_mmio_read(const void *state, uint64_t pc, uint64_t address, unsigned size,
                     uint64_t *value);

#endif
