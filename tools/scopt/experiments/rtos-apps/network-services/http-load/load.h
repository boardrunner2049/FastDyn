#pragma once
#include <stddef.h>
#include <stdint.h>

enum { CONNECTIONS = 16, SEQUENTIAL = 64, CAPACITY = 4096 };
struct reply {
  size_t size;
  uint8_t bytes[CAPACITY];
};
extern const uint8_t *expected;
extern size_t expected_size;
extern int failed;
int start_network(void);
int connect_client(unsigned i);
int submit(unsigned i, struct reply *reply);
int wait_for_reply(unsigned i);
int stage_requests(void);
int serve_ready(void);
int receive_batch(void);
