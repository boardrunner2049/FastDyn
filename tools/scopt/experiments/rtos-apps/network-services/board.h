#pragma once
#include <stddef.h>
void uart_line(const char *message);
int read_entropy(void *buffer, size_t length);
extern const char request[];
extern const char response[];
int setup(void);
int exchange(void);
int verify(void);
