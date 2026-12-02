/* Entry-observation fixture, deliberately NOT a real allocator implementation. */
#include <stdint.h>
#include <stddef.h>
#define NOINLINE __attribute__((noinline, noclone))
static volatile unsigned bodies;
NOINLINE void *malloc(size_t n) { bodies++; return (void *)0x20000100; }
NOINLINE void free(void *p) { bodies++; }
NOINLINE void *calloc(size_t n, size_t s) {
    bodies++;
    if (s && n > UINT32_MAX / s) { return NULL; }
    return malloc(n * s);
}
NOINLINE void *realloc(void *p, size_t n) { bodies++; return p; }
NOINLINE void profile_done(void) { for (;;) { __asm volatile("wfi"); } }
NOINLINE void profile_failed(void) { for (;;) { __asm volatile("wfi"); } }
void Reset_Handler(void) {
    bodies = 0;
    void *(*volatile allocate)(size_t) = malloc;
    const unsigned sizes[] = {0, 1, 13, 4095, 4096, 4097, 8196};
    for (unsigned i = 0; i < 7; i++) { allocate(sizes[i]); }
    allocate(13);
    calloc(3, 7);
    calloc(UINT32_MAX, 2);
    realloc((void *)0x20000100, 512);
    free(NULL);
    if (bodies != 13) { profile_failed(); }
    profile_done();
}
__attribute__((section(".isr_vector"), used))
const uintptr_t vectors[] = {0x20010000, (uintptr_t)Reset_Handler};
