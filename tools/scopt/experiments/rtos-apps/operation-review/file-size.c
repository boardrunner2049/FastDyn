#include "benchgate.h"
#include "size-data.h"
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static void command(const char *cmd) {
  int rc = system(cmd);
  if (rc)
    printf("CMDERR %d %s\n", rc, cmd);
}
static void store(const char *name, const unsigned char *buf, size_t len) {
  FILE *f = fopen(name, "wb");
  if (!f || fwrite(buf, 1, len, f) != len || fclose(f))
    printf("CMDERR store %s\n", name);
}
static const char *const programs[] = {"sha", "gzip", "MiniUnz", "LZF"};
static void job(unsigned app, int large, unsigned marker) {
  const char *input = large ? "/data/large" : "/data/small";
  const char *output = "/data/out";
  char cmd[100];
  unlink(output);
  unlink("/data/log");
  unlink("/data/zonedata");
  unlink("/data/out.lzf");
  switch (app) {
  case 0:
    snprintf(cmd, sizeof(cmd), "sha256sum %s > /data/log", input);
    break;
  case 1:
    snprintf(cmd, sizeof(cmd), "gzip -d -c %s.gz > /data/out", input);
    break;
  case 2:
    snprintf(cmd, sizeof(cmd), "unzip -o %s.zip -d /data > /data/log", input);
    output = "/data/zonedata";
    break;
  default:
    snprintf(cmd, sizeof(cmd), "cp %s /data/out", input);
    command(cmd);
    command("lzf /data/out");
    unlink("/data/out");
    snprintf(cmd, sizeof(cmd), "lzf -d /data/out.lzf");
  }
  printf("%s %s-%s\n", marker ? "SIZE" : "PRIME", programs[app],
         large ? "large" : "small");
  if (marker)
    gate(marker);
  command(cmd);
  if (marker)
    gate(marker + 1);
  if (!app)
    command("cat /data/log");
  else {
    snprintf(cmd, sizeof(cmd), "sha256sum %s", output);
    command(cmd);
  }
}
int main(int argc, char **argv) {
  command("mount -t tmpfs /data");
  command("cp /etc/iana /data/small");
  command("cp /etc/iana.gz /data/small.gz");
  command("cp /etc/zones.zip /data/small.zip");
  store("/data/large", plain, sizeof(plain));
  store("/data/large.gz", gz, sizeof(gz));
  store("/data/large.zip", zip, sizeof(zip));
  for (unsigned app = 0; app < 4; app++)
    job(app, 0, 0);
  gate(1);
  gate(2);
  for (unsigned app = 0; app < 4; app++) {
    job(app, app % 2, 3 + 4 * app);
    job(app, !(app % 2), 5 + 4 * app);
  }
  puts("ALLDONE");
  fflush(stdout);
  return 0;
}
