#ifndef APP_BENCHGATE_H
#define APP_BENCHGATE_H
#include <stdint.h>
static inline int semi_call(unsigned operation, const void *argument) {
  register uintptr_t op __asm__("r0") = operation;
  register uintptr_t arg __asm__("r1") = (uintptr_t)argument;
  __asm__ volatile("bkpt 0xab" : "+r"(op), "+r"(arg)::"memory", "cc");
  return (int)op;
}
/* Open the measurement sink before the first sample. All boundaries use
   an identical 16-byte regular-file write. */
static void gate(unsigned id) {
  static int fd = -1;
  static const char name[] = "markers.bin";
  static uint32_t record[4] = {0x54505041, 0x31454d49, 0, 0xa713b99e};
  uintptr_t args[3];
  if (fd < 0) {
    args[0] = (uintptr_t)name;
    args[1] = 4;
    args[2] = sizeof(name) - 1;
    fd = semi_call(1, args);
  }
  record[2] = id;
  args[0] = fd;
  args[1] = (uintptr_t)record;
  args[2] = sizeof(record);
  semi_call(5, args);
}
#endif
