#include "board.h"
#include "benchgate.h"
#include "assets.h"
#include <string.h>

int deliver(int from_client, const unsigned char *src, size_t n,
            unsigned char *dst);
static unsigned char replies[32][128], file_copy[sizeof(tz)];

void review_tls(void) {
  int ok = setup();
  gate(1);
  gate(2);
  gate(3);
  ok = ok && exchange();
  gate(4);
  ok = ok && verify();
  uart_line(ok ? "PASS first\n" : "FAIL first\n");
  size_t q = strlen(request), r = strlen(response);
  unsigned char method[128];
  ok = ok && q <= sizeof(method) && r <= sizeof(replies[0]);
  gate(5);
  for (unsigned i = 0; ok && i < 32; i++) {
    ok = deliver(1, (const unsigned char *)request, q, method) &&
         !memcmp(method, request, q) &&
         deliver(0, (const unsigned char *)response, r, replies[i]);
  }
  gate(6);
  for (unsigned i = 0; ok && i < 32; i++)
    ok = !memcmp(replies[i], response, r);
  uart_line(ok ? "PASS session32\n" : "FAIL session32\n");
  gate(7);
  for (size_t at = 0; ok && at < sizeof(tz); at += 2048) {
    size_t n = sizeof(tz) - at;
    if (n > 2048)
      n = 2048;
    ok = deliver(0, tz + at, n, file_copy + at);
  }
  gate(8);
  ok = ok && !memcmp(file_copy, tz, sizeof(tz));
  uart_line(ok ? "PASS file\n" : "FAIL file\n");
}
