/* Exercise the public register getter from a built plugin with a checked
 * register provider. Run this through check.py. */
#include <assert.h>
#include <dlfcn.h>
#include <glib.h>
#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef struct {
    void *handle;
    const char *name;
    const char *feature;
} RegisterDescriptor;

enum { NUM_DESCRIPTORS = 33, S0 = 26 };
static GArray *descriptors;
static uint32_t (*read_word)(int);
static _Thread_local GByteArray *seen_buffer;
static _Thread_local unsigned int requested_handle;
static _Thread_local unsigned int seed;
static int forced_count = -1;

GArray *qemu_plugin_get_registers(void)
{
    return descriptors;
}

static uint8_t byte_at(unsigned int descriptor, unsigned int offset)
{
    return (uint8_t)(seed + descriptor * 7U + offset * 39U);
}

int qemu_plugin_read_register(void *handle, GByteArray *value)
{
    unsigned int opaque = (uintptr_t)handle;
    assert(opaque == requested_handle);
    assert(value->len == 0);
    assert(!seen_buffer || value == seen_buffer);
    seen_buffer = value;
    unsigned int descriptor = (opaque - 1000U) / 3U;
    uint8_t bytes[128];
    for (unsigned int i = 0; i < sizeof bytes; ++i) {
        bytes[i] = byte_at(descriptor, i);
    }
    if (forced_count == -2) {
        return -1;
    }
    unsigned int count = descriptor >= 17 ? 8U : 4U;
    if (descriptor == NUM_DESCRIPTORS - 1) {
        /* Force the provider to grow the array beyond its initial capacity. */
        count = sizeof(bytes);
    }
    if (forced_count >= 0) {
        count = (unsigned int)forced_count;
    }
    g_byte_array_append(value, bytes, count);
    return count;
}

static void check(int reg)
{
    unsigned int descriptor = reg >= S0 ? 17U + (reg - S0) / 2U : (unsigned int)reg;
    unsigned int offset = reg >= S0 && (reg - S0) % 2 ? 4U : 0U;
    requested_handle = 1000U + 3U * descriptor;
    uint32_t expected = 0;
    for (unsigned int byte = 0; byte < 4; ++byte) {
        expected |= (uint32_t)byte_at(descriptor, offset + byte) << (8 * byte);
    }
    assert(read_word(reg) == expected);
}

static void *exercise_thread(void *arg)
{
    seed = (uintptr_t)arg;
    for (int pass = 0; pass < 4; ++pass) {
        for (int reg = 0; reg < S0 + 32; ++reg) {
            check(reg);
        }
    }
    return seen_buffer;
}

int main(int argc, char **argv)
{
    assert(argc == 3);
    descriptors = g_array_new(FALSE, FALSE, sizeof(RegisterDescriptor));
    for (uintptr_t i = 0; i < NUM_DESCRIPTORS; ++i) {
        RegisterDescriptor reg = {(void *)(1000U + 3U * i), "fixture", "fixture"};
        g_array_append_val(descriptors, reg);
    }
    void *module = dlopen(argv[1], RTLD_LAZY | RTLD_LOCAL);
    if (!module) {
        fprintf(stderr, "%s\n", dlerror());
        return 1;
    }
    read_word = dlsym(module, "qemu_get_register");
    assert(read_word);
    if (!strcmp(argv[2], "error") || !strcmp(argv[2], "empty") || !strcmp(argv[2], "short-low")) {
        if (!strcmp(argv[2], "error")) {
            forced_count = -2;
        } else {
            forced_count = !strcmp(argv[2], "empty") ? 0 : 3;
        }
        check(0);
    } else if (!strcmp(argv[2], "short-high")) {
        forced_count = 7;
        check(S0 + 1);
    } else {
        assert(!strcmp(argv[2], "ok"));
        check(0);
        pthread_t first, second;
        assert(pthread_create(&first, NULL, exercise_thread, (void *)11) == 0);
        assert(pthread_create(&second, NULL, exercise_thread, (void *)173) == 0);
        void *a, *b;
        assert(pthread_join(first, &a) == 0 && pthread_join(second, &b) == 0);
        assert(a && b && a != b && a != seen_buffer && b != seen_buffer);
    }
    return 0;
}
