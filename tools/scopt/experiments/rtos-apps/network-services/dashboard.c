#include "board.h"
#include "mongoose.h"
#include "net.h"
#include <string.h>

#define DASHBOARD_GET "GET / HTTP/1.1\r\nHost: dashboard\r\nAccept-Encoding: gzip\r\nConnection: close\r\n\r\n"

static struct mg_mgr client, server;
static struct mg_tcpip_if net[2];
static size_t transmit(const void *frame, size_t size,
                       struct mg_tcpip_if *from) {
  mg_tcpip_qwrite((void *)frame, size, from == &net[0] ? &net[1] : &net[0]);
  return size;
}
static bool online(struct mg_tcpip_if *ifp, bool periodic) {
  (void)ifp;
  (void)periodic;
  return true;
}
static struct mg_tcpip_driver wire = {.tx = transmit, .poll = online};
static unsigned char body[2048];
static int result;
static size_t received;
static void http_client(struct mg_connection *c, int event, void *data) {
  if (event == MG_EV_CONNECT) {
    mg_send(c, DASHBOARD_GET, sizeof(DASHBOARD_GET) - 1);
  } else if (event == MG_EV_HTTP_MSG) {
    struct mg_http_message *hm = data;
    received = hm->body.len;
    result = mg_http_status(hm) == 200 && received <= sizeof(body) ? 1 : -1;
    if (result == 1)
      memcpy(body, hm->body.buf, received);
    c->is_closing = 1;
  } else if (event == MG_EV_ERROR)
    result = -1;
}
int setup(void) {
  mg_log_set(MG_LL_NONE);
  mg_mgr_init(&server);
  mg_mgr_init(&client);
  for (unsigned i = 0; i < 2; ++i) {
    struct mg_tcpip_if *ifp = &net[i];
    ifp->driver = &wire;
    ifp->mac[0] = 2;
    ifp->mac[5] = i + 1;
    ifp->ip = mg_htonl(0xc0000201u + i);
    ifp->mask = mg_htonl(0xffffff00u);
    mg_tcpip_init(i ? &client : &server, ifp);
  }
  web_init(&server);
  uint64_t deadline = mg_millis() + 5000;
  while (mg_millis() < deadline) {
    mg_mgr_poll(&server, 0);
    mg_mgr_poll(&client, 0);
    if (net[0].state == MG_TCPIP_STATE_READY &&
        net[1].state == MG_TCPIP_STATE_READY)
      return 1;
  }
  return 0;
}
int exchange(void) {
  if (!mg_http_connect(&client, "http://192.0.2.1:8000/", http_client, NULL))
    return 0;
  uint64_t deadline = mg_millis() + 5000;
  while (!result && mg_millis() < deadline) {
    mg_mgr_poll(&client, 0);
    mg_mgr_poll(&server, 0);
  }
  return result == 1;
}
int verify(void) {
  struct mg_str expected = mg_unpacked("/web_root/index.html.gz");
  return received && received == expected.len &&
         !memcmp(body, expected.buf, received);
}
