#include "board.h"
#include <wolfssl/ssl.h>
#include "credentials.h"
#include <string.h>
static WOLFSSL *client, *server;
struct stream {
  unsigned char buf[8192];
  size_t count;
};
static struct stream up, down;
static unsigned char seedbuf[2048], received[256];
static size_t seed_offset;
int service_seed(unsigned char *out, unsigned int n) {
  if (n > sizeof(seedbuf) - seed_offset)
    return -1;
  memcpy(out, seedbuf + seed_offset, n);
  seed_offset += n;
  return 0;
}
static int write_stream(WOLFSSL *ssl, char *msg, int len, void *ctx) {
  (void)ssl;
  struct stream *s = ctx;
  if ((size_t)len > sizeof(s->buf) - s->count)
    return WOLFSSL_CBIO_ERR_WANT_WRITE;
  memcpy(s->buf + s->count, msg, len);
  s->count += len;
  return len;
}
static int read_stream(WOLFSSL *ssl, char *out, int len, void *ctx) {
  (void)ssl;
  struct stream *s = ctx;
  if (!s->count)
    return WOLFSSL_CBIO_ERR_WANT_READ;
  if ((size_t)len > s->count)
    len = (int)s->count;
  memcpy(out, s->buf, len);
  s->count -= len;
  memmove(s->buf, s->buf + len, s->count);
  return len;
}
int setup(void) {
  if (!read_entropy(seedbuf, sizeof(seedbuf)) ||
      wolfSSL_Init() != WOLFSSL_SUCCESS)
    return 0;
  WOLFSSL_CTX *cc = wolfSSL_CTX_new(wolfTLSv1_3_client_method());
  WOLFSSL_CTX *sc = wolfSSL_CTX_new(wolfTLSv1_3_server_method());
  if (!cc || !sc)
    return 0;
  if (wolfSSL_CTX_load_verify_buffer(
          cc, root, sizeof(root), WOLFSSL_FILETYPE_ASN1) != WOLFSSL_SUCCESS ||
      wolfSSL_CTX_use_certificate_buffer(
          sc, leaf, sizeof(leaf), WOLFSSL_FILETYPE_ASN1) != WOLFSSL_SUCCESS ||
      wolfSSL_CTX_use_PrivateKey_buffer(
          sc, key, sizeof(key), WOLFSSL_FILETYPE_ASN1) != WOLFSSL_SUCCESS)
    return 0;
  wolfSSL_CTX_set_verify(cc, WOLFSSL_VERIFY_PEER, NULL);
  wolfSSL_CTX_SetIORecv(cc, read_stream);
  wolfSSL_CTX_SetIOSend(cc, write_stream);
  wolfSSL_CTX_SetIORecv(sc, read_stream);
  wolfSSL_CTX_SetIOSend(sc, write_stream);
  client = wolfSSL_new(cc);
  server = wolfSSL_new(sc);
  if (!client || !server ||
      wolfSSL_check_domain_name(client, "www.wolfssl.com") != WOLFSSL_SUCCESS)
    return 0;
  wolfSSL_SetIOReadCtx(client, &down);
  wolfSSL_SetIOWriteCtx(client, &up);
  wolfSSL_SetIOReadCtx(server, &up);
  wolfSSL_SetIOWriteCtx(server, &down);
  return 1;
}
static int step(WOLFSSL *session, int rc, int *done) {
  if (rc == WOLFSSL_SUCCESS) {
    *done = 1;
    return 1;
  }
  int error = wolfSSL_get_error(session, rc);
  return error == WOLFSSL_ERROR_WANT_READ || error == WOLFSSL_ERROR_WANT_WRITE;
}
static int reply_len;
int exchange(void) {
  int c = 0, s = 0;
  for (unsigned i = 0; i < 256 && !(c && s); i++) {
    if (!c && !step(client, wolfSSL_connect(client), &c))
      return 0;
    if (!s && !step(server, wolfSSL_accept(server), &s))
      return 0;
  }
  if (!(c && s))
    return 0;
  unsigned char method[128];
  int req = (int)strlen(request), rep = (int)strlen(response);
  if (wolfSSL_write(client, request, req) != req ||
      wolfSSL_read(server, method, sizeof(method)) != req ||
      memcmp(method, request, req) ||
      wolfSSL_write(server, response, rep) != rep)
    return 0;
  reply_len = wolfSSL_read(client, received, sizeof(received));
  return reply_len > 0;
}
int verify(void) {
  return !strcmp(wolfSSL_get_version(client), "TLSv1.3") &&
         reply_len == (int)strlen(response) &&
         !memcmp(received, response, reply_len);
}

#ifdef RTOS_OPERATION_REVIEW
int deliver(int from_client, const unsigned char *src, size_t n, unsigned char *dst) {
  WOLFSSL *from=from_client?client:server,*to=from_client?server:client;
  if(wolfSSL_write(from,src,(int)n)!=(int)n)return 0;
  size_t got=0;
  while(got<n) {
    int k=wolfSSL_read(to,dst+got,(int)(n-got));
    if(k<=0)return 0;
    got+=(size_t)k;
  }
  return 1;
}
#endif
