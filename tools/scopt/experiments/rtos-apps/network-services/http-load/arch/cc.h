#include <stdint.h>
#define LWIP_PLATFORM_DIAG(x)                                                  \
  do {                                                                         \
  } while (0)
#define LWIP_PLATFORM_ASSERT(x)                                                \
  do {                                                                         \
    for (;;) {                                                                 \
    }                                                                          \
  } while (0)
extern uint32_t xTaskGetTickCount(void);
