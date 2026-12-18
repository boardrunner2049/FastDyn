#include "board.h"
#include "FreeRTOS.h"
#include "task.h"
#include "benchgate.h"
#include <stdint.h>
#include <string.h>
const char request[] = "GET /status HTTP/1.0\r\nHost: localhost\r\n\r\n";
const char response[] =
    "HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
    "15\r\n\r\n{\"ready\":true}\n";
void uart_line(const char *s) {
  volatile uint32_t *uart = (void *)0x40004000u;
  while (*s) {
    while (uart[1] & 1u) {
    }
    uart[0] = *s++;
  }
}
int read_entropy(void *buffer, size_t length) {
  static const char path[] = "/dev/urandom";
  uintptr_t args[] = {(uintptr_t)path, 0, sizeof(path) - 1};
  int fd = semi_call(1, args);
  if (fd < 0)
    return 0;
  args[0] = fd;
  args[1] = (uintptr_t)buffer;
  args[2] = length;
  int remaining = semi_call(6, args);
  semi_call(2, args);
  return remaining == 0;
}
static void worker(void *arg) {
  (void)arg;
#ifdef RTOS_OPERATION_REVIEW
  extern void review_tls(void);
  review_tls();
#else
  int ok = setup();
  gate(1);
  gate(2);
  gate(3);
  ok = ok && exchange();
  gate(4);
  uart_line(ok && verify() ? "RESULT service 0\n" : "RESULT service FAIL\n");
#endif
  uart_line("ALLDONE\n");
  vTaskSuspend(NULL);
}
void main_blinky(void) {
  xTaskCreate(worker, "service", 8192, NULL, 2, NULL);
  vTaskStartScheduler();
  for (;;) {
  }
}
