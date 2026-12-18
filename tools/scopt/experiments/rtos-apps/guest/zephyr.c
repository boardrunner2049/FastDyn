#include "assets.h"
#include <ff.h>
#include <mbedtls/x509_crt.h>
#include <string.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/fs/fs.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/printk.h>
static int trust(void) {
  mbedtls_x509_crt root, leaf;
  uint32_t flags = 0;
  int ret;
  mbedtls_x509_crt_init(&root);
  mbedtls_x509_crt_init(&leaf);
  ret = mbedtls_x509_crt_parse_der(&root, ca, sizeof(ca));
  if (!ret)
    ret = mbedtls_x509_crt_parse_der(&leaf, cert, sizeof(cert));
  if (!ret)
    ret = mbedtls_x509_crt_verify(&leaf, &root, NULL, NULL, &flags, NULL, NULL);
  mbedtls_x509_crt_free(&leaf);
  mbedtls_x509_crt_free(&root);
  return ret;
}
static FATFS fs;
static struct fs_mount_t mnt = {
    .type = FS_FATFS, .mnt_point = "/RAM:", .fs_data = &fs};
static unsigned char recovered[sizeof(tz)];
static int store(void) {
  struct fs_file_t file;
  char buf[512];
  int rc;
  size_t off = 0;
  fs_file_t_init(&file);
  if ((rc = fs_mount(&mnt)))
    return rc;
  if ((rc = fs_open(&file, "/RAM:/zone.tab", FS_O_CREATE | FS_O_WRITE)))
    return rc;
  if (fs_write(&file, tz, sizeof(tz)) != sizeof(tz))
    return -1;
  if ((rc = fs_close(&file)) || (rc = fs_unmount(&mnt)) ||
      (rc = fs_mount(&mnt)))
    return rc;
  if ((rc = fs_open(&file, "/RAM:/zone.tab", FS_O_READ)))
    return rc;
  while (off < sizeof(tz)) {
    size_t n = MIN(sizeof(buf), sizeof(tz) - off);
    if (fs_read(&file, recovered + off, n) != n)
      return -2;
    off += n;
  }
  if (fs_read(&file, buf, 1) != 0)
    return -3;
  if ((rc = fs_close(&file)))
    return rc;
  return fs_unmount(&mnt);
}
#include "benchgate.h"
int main(void) {
  if (fs_mount(&mnt) || fs_unmount(&mnt)) {
    printk("format failed\n");
    return 1;
  }
  gate(1);
  gate(2);
  gate(3);
  int t = trust();
  gate(4);
  printk("RESULT t %d\n", t);
  gate(5);
  int f = store();
  gate(6);
  if (!f && memcmp(recovered, tz, sizeof(tz)))
    f = -2;
  printk("RESULT f %d\nALLDONE\n", f);
  return 0;
}
