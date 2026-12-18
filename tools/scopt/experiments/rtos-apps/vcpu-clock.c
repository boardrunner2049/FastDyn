#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
static int events = -1;
static const char *path;
static ssize_t (*original_write)(int, const void *, size_t);
__attribute__((constructor)) static void init(void) {
  original_write = dlsym(RTLD_NEXT, "write");
  path = getenv("RTOS_APP_CLOCK");
}
ssize_t write(int fd, const void *buf, size_t len) {
  if (path && len == 16 && !memcmp(buf, "APPTIME1", 8)) {
    uint32_t fields[4];
    memcpy(fields, buf, sizeof(fields));
    if (fields[3] == 0xa713b99e) {
      if (events < 0)
        events = open(path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
      struct timespec ts;
      if (clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts) == 0) {
        uint64_t row[3] = {fields[2], (uint64_t)syscall(SYS_gettid),
                           (uint64_t)ts.tv_sec * 1000000000u + ts.tv_nsec};
        syscall(SYS_write, events, row, sizeof(row));
      }
    }
  }
  return original_write ? original_write(fd, buf, len)
                        : syscall(SYS_write, fd, buf, len);
}
