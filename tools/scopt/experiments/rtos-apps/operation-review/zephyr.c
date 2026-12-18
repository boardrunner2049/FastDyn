#include <zephyr/kernel.h>
#include <zephyr/fs/fs.h>
#include <zephyr/sys/printk.h>
#include <ff.h>
#include <mbedtls/x509_crt.h>
#include <string.h>
#include "assets.h"
#include "benchgate.h"

struct chain {
  mbedtls_x509_crt root, leaf;
};
static void init(struct chain *c) {
  mbedtls_x509_crt_init(&c->root);
  mbedtls_x509_crt_init(&c->leaf);
}
static int parse(struct chain *c) {
  int rc = mbedtls_x509_crt_parse_der(&c->root, ca, sizeof(ca));
  return rc ? rc : mbedtls_x509_crt_parse_der(&c->leaf, cert, sizeof(cert));
}
static int validate(struct chain *c) {
  uint32_t flags = 0;
  return mbedtls_x509_crt_verify(&c->leaf, &c->root, NULL, NULL, &flags, NULL,
                                 NULL) == 0 &&
         flags == 0;
}
static void release(struct chain *c) {
  mbedtls_x509_crt_free(&c->leaf);
  mbedtls_x509_crt_free(&c->root);
}
static int trust(void) {
  struct chain c;
  init(&c);
  int ok = parse(&c) == 0 && validate(&c);
  release(&c);
  return ok;
}

static FATFS fs;
static struct fs_mount_t volume = {
    .type = FS_FATFS, .mnt_point = "/RAM:", .fs_data = &fs};
static uint8_t recovered[sizeof(tz)];
static int store(const char *path, int remount) {
  struct fs_file_t f;
  fs_file_t_init(&f);
  if (remount && fs_mount(&volume))
    return 0;
  if (fs_open(&f, path, FS_O_CREATE | FS_O_WRITE) ||
      fs_write(&f, tz, sizeof(tz)) != sizeof(tz) || fs_close(&f))
    return 0;
  if (remount && (fs_unmount(&volume) || fs_mount(&volume)))
    return 0;
  if (fs_open(&f, path, FS_O_READ))
    return 0;
  for (size_t pos = 0; pos < sizeof(tz); pos += 512) {
    size_t n = MIN(sizeof(tz) - pos, 512);
    if (fs_read(&f, recovered + pos, n) != n)
      return 0;
  }
  uint8_t tail;
  if (fs_read(&f, &tail, 1) != 0 || fs_close(&f))
    return 0;
  return !remount || !fs_unmount(&volume);
}
static void result(const char *name, int ok) {
  printk("%s %s\n", ok ? "PASS" : "FAIL", name);
}
int main(void) {
  if (fs_mount(&volume) || fs_unmount(&volume))
    return 1;
  gate(1);
  gate(2);
  gate(3);
  int first = trust();
  gate(4);
  result("cert-first", first);
  int ok = 1;
  gate(5);
  for (unsigned i = 0; i < 2; i++)
    if (!trust())
      ok = 0;
  gate(6);
  result("cert-repeat", ok);
  struct chain chains[2];
  for (unsigned i = 0; i < 2; i++)
    init(&chains[i]);
  gate(7);
  for (unsigned i = 0; i < 2; i++)
    if (parse(&chains[i]))
      ok = 0;
  gate(8);
  result("cert-parse", ok);
  gate(9);
  for (unsigned i = 0; i < 2; i++)
    if (!validate(&chains[i]))
      ok = 0;
  gate(10);
  result("cert-verify", ok);
  for (unsigned i = 0; i < 2; i++)
    release(&chains[i]);
  gate(11);
  ok = store("/RAM:/zone.tab", 1);
  gate(12);
  result("fs-first", ok && !memcmp(recovered, tz, sizeof(tz)));
  memset(recovered, 0, sizeof(recovered));
  gate(13);
  ok = store("/RAM:/again.tab", 1);
  gate(14);
  result("fs-remount", ok && !memcmp(recovered, tz, sizeof(tz)));
  memset(recovered, 0, sizeof(recovered));
  if (fs_mount(&volume) || fs_unlink("/RAM:/zone.tab") ||
      fs_unlink("/RAM:/again.tab"))
    return 1;
  gate(15);
  ok = store("/RAM:/mounted.tab", 0);
  gate(16);
  result("fs-mounted",
         ok && !memcmp(recovered, tz, sizeof(tz)) && fs_unmount(&volume) == 0);
  printk("ALLDONE\n");
  return 0;
}
