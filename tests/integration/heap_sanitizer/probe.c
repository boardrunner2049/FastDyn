/* Cortex-M guest acceptance probe. The link retains genuine indirect calls.
 * Running an original allocator body or the failure endpoint fails the test. */
#include <stdint.h>
#include <stddef.h>

#define NOINLINE __attribute__((noinline, noclone))
NOINLINE static void failed(void) { for (;;) __asm volatile("wfi"); }
NOINLINE void *pvPortMalloc(unsigned n) { failed(); return NULL; }
NOINLINE void vPortFree(void *p) { failed(); }
NOINLINE void probe_done(void) { failed(); }

typedef unsigned char Byte;
static volatile uint32_t observed;
NOINLINE static void touch(volatile Byte *p, int write)
{
    if (write) *p = 17;
    else observed = *p;
}
NOINLINE static void wide(volatile Byte *p, int write)
{
    unsigned value = 13;
    if (write) __asm volatile("str %0,[%1]" :: "r"(value), "r"(p) : "memory");
    else __asm volatile("ldr %0,[%1]" : "=r"(value) : "r"(p) : "memory");
}
void Reset_Handler(void)
{
    /* Use flash-resident addresses; this tiny fixture has no C startup. */
    void *(*volatile get)(unsigned) = pvPortMalloc;
    void (*volatile put)(void *) = vPortFree;
    const unsigned sizes[] = {1, 13, 7, 8, 9, 4095, 4096, 4097, 12320};
    unsigned width = 4096;
    if (CASE == 0) {
        uintptr_t previous_end = 0;
        for (unsigned i = 0; i < sizeof(sizes)/sizeof(sizes[0]); ++i) {
            unsigned n = sizes[i];
            volatile Byte *p = get(n);
            if (((uintptr_t)p & 7) || (uintptr_t)p <= previous_end) failed();
            p[0] = 3;
            p[n-1] = 4;
            if (p[n-1] != 4) failed();
            previous_end = (uintptr_t)p + n - 1;
            put((void *)p);
        }
        put(NULL);
        if (get(0) != NULL) failed();
    } else {
        volatile Byte *p = get(CASE == 3 ? 13 : 3 * width);
        if (CASE == 1) touch(p - 1, WRITE);
        if (CASE == 2) touch(p + 3 * width, WRITE);
        if (CASE == 3) touch(p + 15, WRITE); /* ABI tail padding on the right */
        if (CASE == 4) wide(p + 3 * width - 2, WRITE);
        if (CASE == 5) {
            volatile Byte *q = p + INDEX * width + OFFSET;
            touch(q, WRITE);
            put((void *)p);
            volatile Byte *pressure = get(2 * 1024 * 1024);
            for (unsigned i = 0; i < 2 * 1024 * 1024; i += 1024) touch(pressure+i, WRITE);
            touch(q, WRITE); /* same translated instruction after eviction */
        }
        if (CASE == 6) { put((void *)p); put((void *)p); }
        if (CASE == 7) put((void *)(p + 1));
        if (CASE == 8) put((void *)0x20001000);
        if (CASE == 9) get(0xfffffff9);
        if (CASE == 10) {
            volatile Byte *other = get(3 * width);
            /* Finite guards cannot catch a jump that lands in another live slot. */
            touch(p + 5 * width, 1);
            if (*other != 17) failed();
            touch(p + sizeof(uint32_t), 1); /* intra-allocation access */
        }
        if (CASE == 11) {
            volatile Byte *q = p + INDEX * width + OFFSET;
            touch(q, WRITE);
            put((void *)p);
            touch(q, WRITE);
        }
        if (CASE == 12) get(1);
        if (CASE == 13) {
            /* Consume a large bin first, then smaller bins at lower addresses.
             * Retired large slots must never feed the smaller bin or fallback. */
            put((void *)p);
            uintptr_t previous = 0;
            for (unsigned i = 0; i < 12; ++i) {
                volatile Byte *small = get(13);
                if ((uintptr_t)small <= previous ||
                    ((uintptr_t)small >= (uintptr_t)p &&
                     (uintptr_t)small < (uintptr_t)p + 3 * width)) failed();
                previous = (uintptr_t)small;
                touch(small, 1);
                put((void *)small);
            }
        }
        if (CASE == 14) {
            /* A prepared, unissued small-bin payload must still fault. */
            touch((volatile Byte *)0x60001000, 0);
        }
    }
    probe_done();
}
__attribute__((section(".isr_vector"), used))
void (*const vectors[])(void) = {(void (*)(void))0x20030000, Reset_Handler, failed, failed};
