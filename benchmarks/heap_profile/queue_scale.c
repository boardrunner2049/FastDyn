/* Controlled allocation-churn experiment on the real FreeRTOS queue API.
 * This is an introduced workload, not an unmodified production application. */
#include <stdint.h>
#include "FreeRTOS.h"
#include "queue.h"
#include "task.h"

#ifndef SCALE_CALLS
#define SCALE_CALLS 64
#endif
#ifndef SCALE_BATCH
#define SCALE_BATCH 1
#endif
_Static_assert(SCALE_CALLS % SCALE_BATCH == 0, "whole batches required");
static QueueHandle_t queues[SCALE_BATCH];
static volatile unsigned started;

void *memcpy(void *dst, const void *src, size_t len) {
    unsigned char *d = dst;
    const unsigned char *s = src;
    while (len--) { *d++ = *s++; }
    return dst;
}

__attribute__((noinline)) void heap_scale_done(void) {
    __asm volatile("nop");
}

void __real_vTaskDelay(TickType_t delay);
void __wrap_vTaskDelay(TickType_t delay) {
    taskENTER_CRITICAL();
    unsigned mine = !started;
    started = 1;
    taskEXIT_CRITICAL();
    if (mine) {
        for (unsigned base = 0; base < SCALE_CALLS; base += SCALE_BATCH) {
            for (unsigned j = 0; j < SCALE_BATCH; j++) {
                uint32_t value = base + j + 1;
                queues[j] = xQueueCreate(value % 7 + 1, sizeof(value));
                configASSERT(queues[j]);
                configASSERT(xQueueSend(queues[j], &value, 0) == pdPASS);
            }
            for (unsigned j = 0; j < SCALE_BATCH; j++) {
                uint32_t value = 0;
                configASSERT(xQueueReceive(queues[j], &value, 0) == pdPASS);
                configASSERT(value == base + j + 1);
                vQueueDelete(queues[j]);
                queues[j] = NULL;
            }
        }
        heap_scale_done();
    }
    __real_vTaskDelay(delay);
}
