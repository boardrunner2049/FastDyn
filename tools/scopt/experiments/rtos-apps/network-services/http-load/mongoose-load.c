#include "load.h"
#include "mongoose.h"
#include "net.h"
#include <string.h>
static struct mg_mgr client, server;
static struct mg_tcpip_if net[2];
static struct mg_connection *peer[CONNECTIONS + 1];
static struct reply *out[CONNECTIONS + 1];
static unsigned connected[CONNECTIONS + 1];
static size_t tx(const void *data, size_t len, struct mg_tcpip_if *from) {
  mg_tcpip_qwrite((void *)data, len, from == net ? net + 1 : net);
  return len;
}
static bool online(struct mg_tcpip_if *dev, bool tick) {
  (void)dev;
  (void)tick;
  return true;
}
static struct mg_tcpip_driver driver = {.tx = tx, .poll = online};
static void receive(struct mg_connection *c, int event, void *data) {
  unsigned i = (uintptr_t)c->fn_data;
  if (event == MG_EV_CONNECT)
    connected[i] = 1;
  if ((event == MG_EV_CLOSE && i != CONNECTIONS) || event == MG_EV_ERROR)
    failed = 1;
  if (event != MG_EV_HTTP_MSG)
    return;
  struct mg_http_message *hm = data;
  if (!out[i] || out[i]->size || mg_http_status(hm) != 200 ||
      hm->body.len > CAPACITY) {
    failed = 1;
    return;
  }
  memcpy(out[i]->bytes, hm->body.buf, hm->body.len);
  out[i]->size = hm->body.len;
}
static void poll_both(void) {
  mg_mgr_poll(&client, 0);
  mg_mgr_poll(&server, 0);
}
int start_network(void) {
  mg_log_set(MG_LL_NONE);
  mg_mgr_init(&client);
  mg_mgr_init(&server);
  for (unsigned i = 0; i < 2; i++) {
    net[i].driver = &driver;
    net[i].mac[0] = 2;
    net[i].mac[5] = i + 1;
    net[i].ip = mg_htonl(0xc0000201u + i);
    net[i].mask = mg_htonl(0xffffff00u);
    net[i].recv_queue.size = 128 * 1024;
    mg_tcpip_init(i ? &client : &server, &net[i]);
  }
  web_init(&server);
  struct mg_str page = mg_unpacked("/web_root/index.html.gz");
  expected = (const uint8_t *)page.buf;
  expected_size = page.len;
  uint64_t deadline = mg_millis() + 5000;
  while (mg_millis() < deadline) {
    poll_both();
    if (net[0].state == MG_TCPIP_STATE_READY &&
        net[1].state == MG_TCPIP_STATE_READY)
      return 1;
  }
  return 0;
}
int connect_client(unsigned i) {
  peer[i] = mg_http_connect(&client, "http://192.0.2.1:8000/", receive,
                            (void *)(uintptr_t)i);
  for (unsigned n = 0; n < 10000 && peer[i] && !failed && !connected[i]; n++)
    poll_both();
  return peer[i] && !failed && connected[i];
}
int submit(unsigned i, struct reply *r) {
  static const char get[] =
      "GET / HTTP/1.1\r\nHost: dashboard\r\nAccept-Encoding: "
      "gzip\r\nConnection: keep-alive\r\n\r\n";
  r->size = 0;
  out[i] = r;
  static const char first[] =
      "GET / HTTP/1.1\r\nHost: dashboard\r\nAccept-Encoding: "
      "gzip\r\nConnection: close\r\n\r\n";
  return i == CONNECTIONS ? mg_send(peer[i], first, sizeof(first) - 1)
                          : mg_send(peer[i], get, sizeof(get) - 1);
}
int wait_for_reply(unsigned i) {
  for (unsigned n = 0; n < 10000 && !failed && !out[i]->size; n++)
    poll_both();
  return !failed && out[i]->size == expected_size;
}
int stage_requests(void) {
  mg_mgr_poll(&client, 0);
  for (unsigned i = 0; i < CONNECTIONS; i++)
    if (peer[i]->send.len)
      return 0;
  return net[0].recv_queue.head != net[0].recv_queue.tail && !net[0].ndrop;
}
int serve_ready(void) {
  /* The upstream poll consumes at most seven incoming frames per call. */
  for (unsigned n = 0; n < 128; n++) {
    unsigned pending = net[0].recv_queue.head != net[0].recv_queue.tail;
    for (struct mg_connection *c = server.conns; c && !pending; c = c->next)
      pending = c->is_accepted && (c->send.len || c->pfn_data);
    if (!pending)
      return !net[1].ndrop;
    mg_mgr_poll(&server, 0);
  }
  return 0;
}
int receive_batch(void) {
  /* Client only. Any response still waiting for server work fails validation.
   */
  while (net[1].recv_queue.head != net[1].recv_queue.tail)
    mg_mgr_poll(&client, 0);
  return !failed && !net[1].ndrop;
}
