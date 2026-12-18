#include "board.h"
#include "bearssl.h"
#include "anchors.h"
#include "chain-ec.h"
#include "key-ec.h"
#include <string.h>

static br_ssl_client_context client;
static br_ssl_server_context server;
static br_x509_minimal_context verifier;
static unsigned char client_buf[BR_SSL_BUFSIZE_BIDI],
    server_buf[BR_SSL_BUFSIZE_BIDI];
static unsigned char received[256], request_buf[256];

int setup(void) {
  unsigned char seed[64];
  if (!read_entropy(seed, sizeof(seed)))
    return 0;
  br_ssl_client_init_full(&client, &verifier, TAs, sizeof(TAs) / sizeof(*TAs));
  br_ssl_server_init_full_ec(&server, CHAIN, CHAIN_LEN, BR_KEYTYPE_EC, &EC);
  br_ssl_engine_inject_entropy(&client.eng, seed, 32);
  br_ssl_engine_inject_entropy(&server.eng, seed + 32, 32);
  br_ssl_engine_set_buffer(&client.eng, client_buf, sizeof(client_buf), 1);
  br_ssl_engine_set_buffer(&server.eng, server_buf, sizeof(server_buf), 1);
  br_x509_minimal_set_time(&verifier, 740000,
                           0); /* Inside the sample chain validity. */
  return 1;
}
static int transfer(br_ssl_engine_context *from, br_ssl_engine_context *to) {
  size_t a, b;
  unsigned char *src = br_ssl_engine_sendrec_buf(from, &a),
                *dst = br_ssl_engine_recvrec_buf(to, &b);
  if (!src || !dst)
    return 0;
  size_t n = a < b ? a : b;
  memcpy(dst, src, n);
  br_ssl_engine_sendrec_ack(from, n);
  br_ssl_engine_recvrec_ack(to, n);
  return 1;
}
static void send_text(br_ssl_engine_context *e, const char *text,
                      size_t *offset) {
  size_t cap, len = strlen(text) - *offset;
  unsigned char *buf = br_ssl_engine_sendapp_buf(e, &cap);
  if (buf && len) {
    if (len > cap)
      len = cap;
    memcpy(buf, text + *offset, len);
    br_ssl_engine_sendapp_ack(e, len);
    br_ssl_engine_flush(e, 0);
    *offset += len;
  }
}
static int receive(br_ssl_engine_context *e, unsigned char *buf, size_t cap,
                   size_t *used) {
  size_t n;
  unsigned char *src = br_ssl_engine_recvapp_buf(e, &n);
  if (!src)
    return 1;
  if (n > cap - *used)
    return 0;
  memcpy(buf + *used, src, n);
  *used += n;
  br_ssl_engine_recvapp_ack(e, n);
  return 1;
}
static size_t reply_len;
int exchange(void) {
  size_t sent = 0, request_len = 0, replied = 0;
  if (!br_ssl_client_reset(&client, "localhost", 0) ||
      !br_ssl_server_reset(&server))
    return 0;
  for (int i = 0; i < 4096; i++) {
    if (!(br_ssl_engine_current_state(&client.eng) & ~BR_SSL_CLOSED) ||
        !(br_ssl_engine_current_state(&server.eng) & ~BR_SSL_CLOSED))
      return 0;
    transfer(&client.eng, &server.eng);
    transfer(&server.eng, &client.eng);
    send_text(&client.eng, request, &sent);
    if (!receive(&server.eng, request_buf, sizeof(request_buf), &request_len))
      return 0;
    if (request_len == strlen(request)) {
      if (memcmp(request_buf, request, request_len))
        return 0;
      send_text(&server.eng, response, &replied);
    }
    if (!receive(&client.eng, received, sizeof(received), &reply_len))
      return 0;
    if (reply_len >= strlen(response))
      return 1;
  }
  return 0;
}
int verify(void) {
  return !br_ssl_engine_last_error(&client.eng) &&
         !br_ssl_engine_last_error(&server.eng) &&
         br_ssl_engine_get_version(&client.eng) == BR_TLS12 &&
         reply_len == strlen(response) &&
         !memcmp(received, response, reply_len);
}

#ifdef RTOS_OPERATION_REVIEW
int deliver(int from_client, const unsigned char *src, size_t n, unsigned char *dst) {
  br_ssl_engine_context *from=from_client?&client.eng:&server.eng;
  br_ssl_engine_context *to=from_client?&server.eng:&client.eng;
  size_t sent=0,got=0;
  for(unsigned i=0;i<4096 && got<n;i++) {
    size_t cap;
    unsigned char *buf=br_ssl_engine_sendapp_buf(from,&cap);
    if(buf && sent<n) {
      size_t k=n-sent;if(k>cap)k=cap;
      memcpy(buf,src+sent,k);br_ssl_engine_sendapp_ack(from,k);br_ssl_engine_flush(from,0);sent+=k;
    }
    transfer(from,to);transfer(to,from);
    if(!receive(to,dst,n,&got) || br_ssl_engine_last_error(from) || br_ssl_engine_last_error(to))return 0;
  }
  return sent==n && got==n;
}
#endif
