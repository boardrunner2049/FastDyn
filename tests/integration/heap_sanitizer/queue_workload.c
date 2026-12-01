/* Exercise real FreeRTOS queue allocation, copy and deletion from both LED tasks. */
#include <stdint.h>
#include "FreeRTOS.h"
#include "queue.h"
#include "task.h"

void *memcpy(void *dst, const void *src, size_t len)
{
    unsigned char *d = dst;
    const unsigned char *s = src;
    while (len--) {
        *d++ = *s++;
    }
    return dst;
}

void __real_vTaskDelay(TickType_t delay);
void __wrap_vTaskDelay(TickType_t delay)
{
    for (uint32_t seq = 1; seq <= 32; ++seq) {
        QueueHandle_t queue = xQueueCreate(seq % 7 + 1, sizeof(seq));
        uint32_t received = 0;
        configASSERT(queue);
        configASSERT(xQueueSend(queue, &seq, 0) == pdPASS);
        configASSERT(xQueueReceive(queue, &received, 0) == pdPASS);
        configASSERT(received == seq);
        vQueueDelete(queue);
    }
    __real_vTaskDelay(delay);
}
