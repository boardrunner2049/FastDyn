#include "benchgate.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <unistd.h>
static void run(const char *cmd) {
  int rc = system(cmd);
  if (rc)
    printf("CMDERR %d %s\n", rc, cmd);
}
int main(int argc, char **argv) {
  (void)argc;
  (void)argv;
  run("mount -t tmpfs /data");
  gate(1);
  gate(2);
  puts("APP 1");
  gate(3);
  run("sort /etc/names > /data/sort");
  gate(4);
  run("sha256sum /data/sort");
  puts("APP 2");
  gate(5);
  run("join /etc/cc /etc/cz > /data/join");
  gate(6);
  run("sha256sum /data/join");
  puts("APP 3");
  gate(7);
  run("grep -F -f /etc/pattern /etc/names > /data/grep");
  gate(8);
  run("sha256sum /data/grep");
  puts("APP 4");
  gate(9);
  run("sed -f /etc/rules /etc/names > /data/sed");
  gate(10);
  run("sha256sum /data/sed");
  puts("APP 5");
  gate(11);
  run("sha256sum /etc/http.bin");
  gate(12);
  puts("APP 6");
  gate(13);
  run("tsort /etc/deps > /data/tsort");
  gate(14);
  run("sha256sum /data/tsort");
  puts("APP 7");
  gate(15);
  run("strings -n 10 /etc/http.bin > /data/strings");
  gate(16);
  run("sha256sum /data/strings");
  puts("APP 8");
  gate(17);
  run("comm -23 /etc/old /etc/new > /data/comm");
  gate(18);
  run("sha256sum /data/comm");
  puts("APP 9");
  gate(19);
  run("uudecode -o - /etc/http.uue > /data/fw");
  gate(20);
  run("sha256sum /data/fw");
  puts("APP 10");
  gate(21);
  run("hoedown /etc/release.md > /data/html");
  gate(22);
  run("sha256sum /data/html");
  puts("APP 11");
  gate(23);
  run("lua /etc/report.lua > /data/countries");
  gate(24);
  run("sha256sum /data/countries");
  puts("APP 12");
  gate(25);
  run("gzip -d -c /etc/iana.gz > /data/gz");
  gate(26);
  run("sha256sum /data/gz");
  puts("APP 13");
  gate(27);
  run("unzip -o /etc/zones.zip -d /data");
  gate(28);
  run("sha256sum /data/zonedata");
  puts("APP 14");
  run("cp /etc/iana /data/archive");
  run("lzf /data/archive");
  unlink("/data/archive");
  gate(29);
  run("lzf -d /data/archive.lzf");
  gate(30);
  run("sha256sum /data/archive");
  puts("APP 15");
  gate(31);
  run("hex2bin /etc/http.hex /data/hex");
  gate(32);
  run("sha256sum /data/hex");
  puts("APP 16");
  gate(33);
  run("cut -f3 /etc/iana > /data/cut");
  gate(34);
  run("sha256sum /data/cut");
  puts("APP 17");
  gate(35);
  run("fold -s -w 72 /etc/release.md > /data/fold");
  gate(36);
  run("sha256sum /data/fold");
  puts("APP 18");
  gate(37);
  run("qoiconv /etc/play.png /data/icon.qoi");
  gate(38);
  run("sha256sum /data/icon.qoi");
  puts("ALLDONE");
  fflush(stdout);
  return 0;
}
