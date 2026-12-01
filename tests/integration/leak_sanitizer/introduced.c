/* Detection fixture: deliberately abandon two objects in the real queue path.
 * This file is linked only for the introduced-leak corpus variant. */
#include "FreeRTOS.h"
#include "queue.h"

void __real_vQueueDelete(QueueHandle_t queue);
void __wrap_vQueueDelete(QueueHandle_t queue)
{
    static unsigned deletes;
    if (++deletes <= 2) {
        (void)pvPortMalloc(24);
    }
    __real_vQueueDelete(queue);
}
