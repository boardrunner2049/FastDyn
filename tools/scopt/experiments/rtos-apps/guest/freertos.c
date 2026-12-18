#include "FreeRTOS.h"
#include "lwip/apps/fs.h"
#include "lwip/apps/httpd.h"
#include "lwip/init.h"
#include "lwip/netif.h"
#include "lwip/tcp.h"
#include "lwip/timeouts.h"
#include "task.h"
#include <string.h>
#define REG(n) (*(volatile uint32_t *)(0x40004000u + (n)))
static char response[8192];
static size_t received;
static int done;
uint32_t sys_now(void) { return xTaskGetTickCount() * portTICK_PERIOD_MS; }
static void out(const char *s) {
  while (*s) {
    while (REG(4) & 1u) {
    }
    REG(0) = *s++;
  }
}
static err_t recv_cb(void *a, struct tcp_pcb *t, struct pbuf *p, err_t e) {
  (void)a;
  if (!p) {
    done = 1;
    return tcp_close(t);
  }
  if (received + p->tot_len >= sizeof(response)) {
    done = -1;
    pbuf_free(p);
    return ERR_BUF;
  }
  received += pbuf_copy_partial(p, response + received, p->tot_len, 0);
  tcp_recved(t, p->tot_len);
  pbuf_free(p);
  return e;
}
static err_t connected(void *a, struct tcp_pcb *t, err_t e) {
  static const char get[] =
      "GET /index.html HTTP/1.0\r\nHost: localhost\r\n\r\n";
  (void)a;
  if (e != ERR_OK)
    return e;
  tcp_recv(t, recv_cb);
  e = tcp_write(t, get, sizeof(get) - 1, TCP_WRITE_FLAG_COPY);
  return e == ERR_OK ? tcp_output(t) : e;
}
static int fetch(void) {
  struct tcp_pcb *c = tcp_new();
  ip_addr_t dst;
  IP_ADDR4(&dst, 127, 0, 0, 1);
  received = 0;
  done = 0;
  if (!c || tcp_connect(c, &dst, 80, connected) != ERR_OK)
    return -1;
  for (unsigned i = 0; i < 20000 && !done; i++) {
    netif_poll_all();
    sys_check_timeouts();
  }
  return done == 1 ? 0 : -2;
}
static int check_response(void) {
  struct fs_file ref;
  if (fs_open(&ref, "/index.html") != ERR_OK)
    return -2;
  int ok = received == (size_t)ref.len &&
           !memcmp(response, ref.data, received) &&
           !memcmp(response, "HTTP/1.0 200 OK", 15);
  fs_close(&ref);
  return ok ? 0 : -3;
}
#include "benchgate.h"
static void worker(void *arg) {
  (void)arg;
  lwip_init();
  httpd_init();
  gate(1);
  gate(2);
  gate(3);
  int rc = fetch();
  gate(4);
  out(rc == 0 && check_response() == 0 ? "RESULT h 0\nALLDONE\n"
                                       : "RESULT h FAIL\nALLDONE\n");
  vTaskSuspend(NULL);
}
void main_compute(void) {
  xTaskCreate(worker, "http", 3072, NULL, 2, NULL);
  vTaskStartScheduler();
  for (;;) {
  }
}
