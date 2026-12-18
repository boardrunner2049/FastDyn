#include "FreeRTOS.h"
#include "task.h"
#include "benchgate.h"
#include "load.h"
#include <string.h>

const uint8_t *expected;
size_t expected_size;
int failed;
static struct reply warmup, sequential[SEQUENTIAL], batch[CONNECTIONS];
static int correct(const struct reply *r) {
  return expected_size && r->size == expected_size &&
         !memcmp(r->bytes, expected, expected_size);
}
static int prime(unsigned i) {
  return connect_client(i) && submit(i, &warmup) && wait_for_reply(i) &&
         correct(&warmup);
}
static void line(const char *text) {
  volatile uint32_t *uart = (void *)0x40004000;
  while (*text) {
    while (uart[1] & 1u) {
    }
    uart[0] = *text++;
  }
}
static void worker(void *unused) {
  (void)unused;
  int ok = start_network() && expected_size <= CAPACITY;
  gate(1);
  gate(2);
  gate(3);
  ok = ok && connect_client(CONNECTIONS) && submit(CONNECTIONS, &warmup) &&
       wait_for_reply(CONNECTIONS);
  gate(4);
  ok = ok && correct(&warmup);
  line(ok && !failed ? "RESULT first 1\n" : "FAIL first\n");
  ok = ok && prime(0);
  gate(5);
  for (unsigned n = 0; ok && n < SEQUENTIAL; n++)
    ok = submit(0, &sequential[n]) && wait_for_reply(0);
  gate(6);
  for (unsigned n = 0; ok && n < SEQUENTIAL; n++)
    ok = correct(&sequential[n]);
  line(ok && !failed ? "RESULT sequential 64\n" : "FAIL sequential\n");
  for (unsigned i = 1; ok && i < CONNECTIONS; i++)
    ok = prime(i);
  for (unsigned i = 0; ok && i < CONNECTIONS; i++)
    ok = submit(i, &batch[i]);
  ok = ok && stage_requests();
  gate(7);
  ok = ok && serve_ready();
  gate(8);
  ok = ok && receive_batch();
  for (unsigned i = 0; ok && i < CONNECTIONS; i++)
    ok = correct(&batch[i]);
  line(ok && !failed ? "RESULT server 16\n" : "FAIL server\n");
  line("ALLDONE\n");
  vTaskSuspend(NULL);
}
void main_blinky(void) {
  xTaskCreate(worker, "http", 8192, NULL, 2, NULL);
  vTaskStartScheduler();
  for (;;) {
  }
}
