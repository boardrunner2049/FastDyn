/* Cortex-M adapter and host-owned ledger. Each worker owns one QEMU process. */
#include <fastdyn_runtime.h>
#include <fastdyn/arch/arm_v7m.h>
#include <glib.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

typedef struct {
    unsigned begin, end, pointer, requested, rounded, alloc_pc, free_pc;
    PluginSpan *mapping;
} Allocation;

typedef struct {
    const VirtualContext *sdk;
    const struct qemu_plugin_span_api *ops;
    PluginArena *arena;
    Allocation *slots;
    unsigned base, bytes, limit, right, hits, start_pc, granule;
    unsigned cursor, count, capacity, frees, live, peak_live, peak_objects;
    unsigned live_span, peak_span, retired_bytes;
    unsigned mapping_operations, revocation_operations;
    uint64_t started, cpu_started, reservation_ns, mapping_ns, requested_total;
    bool restart;
    char output[PATH_MAX];
} Heap;

/* The virtual rule ABI provides its text argument as userdata. This is the
 * adapter for the one run context supported by that ABI. */
static Heap worker;

static uint64_t now(clockid_t clock)
{
    struct timespec t;
    clock_gettime(clock, &t);
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static void finish(Heap *h, int code, const char *status, const char *reason,
                   unsigned address, uint64_t pc, const char *op, unsigned width,
                   Allocation *a)
{
    uint64_t elapsed = now(CLOCK_MONOTONIC) - h->started;
    uint64_t cpu_elapsed = now(CLOCK_THREAD_CPUTIME_ID) - h->cpu_started;
    FILE *out = fopen(h->output, "w");
    if (!out) {
        virtual_log(h->sdk, VIRTUAL_LOG_ERROR, "cannot write heap result");
        exit(74);
    }
    fprintf(out, "{\"status\":\"%s\",\"reason\":\"%s\",\"address\":%u,"
            "\"pc\":%" G_GUINT64_FORMAT ",\"access\":\"%s\",\"width\":%u,\"vcpu\":0,"
            "\"placement\":\"%s\",\"heap\":\"freertos\",\"alignment\":8,"
            "\"allocations\":%u,\"frees\":%u,\"requested_total\":%" G_GUINT64_FORMAT ","
            "\"peak_live_bytes\":%u,\"peak_objects\":%u,\"arena_used\":%u,"
            "\"ledger_bytes\":%zu,\"peak_payload_mapping_bytes\":%u,"
            "\"revoked_payload_bytes\":%u,\"reclaimed_payload_bytes\":0,"
            "\"backing_reserved_bytes\":%u,\"page_state_bytes\":%u,"
            "\"granule\":%u,\"host_page\":%u,\"tcg_page\":%u,"
            "\"reservation_ns\":%" G_GUINT64_FORMAT ",\"mapping_ns\":%" G_GUINT64_FORMAT ",\"mapping_operations\":%u,"
            "\"revocation_operations\":%u,\"translated_live_access_checks\":0,"
            "\"guest_interval_ns\":%" G_GUINT64_FORMAT ","
            "\"vcpu_thread_ns\":%" G_GUINT64_FORMAT,
            status, reason, address, pc, op, width, h->right ? "right" : "left",
            h->count, h->frees, h->requested_total, h->peak_live, h->peak_objects,
            h->cursor, h->capacity * sizeof(*a), h->peak_span, h->retired_bytes,
            h->arena ? h->bytes : 0, h->arena ? h->bytes / h->ops->translation_page : 0,
            h->granule, h->ops ? h->ops->host_page : 0, h->ops ? h->ops->translation_page : 0,
            h->reservation_ns, h->mapping_ns, h->mapping_operations, h->revocation_operations,
            elapsed, cpu_elapsed);
    if (a) {
        fprintf(out, ",\"allocation_id\":%zu,\"pointer\":%u,\"requested\":%u,"
                "\"rounded\":%u,\"tail_slack\":%u,\"leading_guard\":[%u,%u],"
                "\"payload\":[%u,%u],\"trailing_guard\":[%u,%u],"
                "\"alloc_return_pc\":%u,\"free_return_pc\":%u",
                (size_t)(a - h->slots) + 1, a->pointer, a->requested, a->rounded,
                a->rounded - a->requested, a->begin - h->granule, a->begin,
                a->begin, a->end, a->end, a->end + h->granule, a->alloc_pc, a->free_pc);
    }
    fputs("}\n", out);
    if (fclose(out)) {
        exit(74);
    }
    if (code) {
        virtual_log(h->sdk, VIRTUAL_LOG_ERROR, "%s: %s at 0x%x", status, reason, address);
    }
    exit(code);
}

static Allocation *lookup(Heap *h, uint64_t addr)
{
    size_t lo = 0, hi = h->count;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        Allocation *a = &h->slots[mid];
        if (addr < a->begin - h->granule) {
            hi = mid;
        } else if (addr >= a->end + h->granule) {
            lo = mid + 1;
        } else {
            return a;
        }
    }
    return NULL;
}

static void fault(void *opaque, uint64_t addr, unsigned width, bool write, uint64_t pc)
{
    Heap *h = opaque;
    Allocation *a = lookup(h, addr);
    const char *reason = "unallocated_arena";
    if (a) {
        reason = addr >= a->begin && addr < a->end ? "use_after_free" : "spatial_guard";
    }
    finish(h, 86, "violation", reason, addr, pc, write ? "write" : "read", width, a);
}

static void start(unsigned cpu, void *userdata)
{
    Heap *h = &worker;
    char plan[PATH_MAX];
    if (h->restart) {
        h->restart = false;
        h->reservation_ns = now(CLOCK_MONOTONIC) - h->started;
        return;
    }
    if (h->arena) {
        finish(h, 88, "unsupported", "in_process_reset", 0, h->start_pc, "reset", 0, NULL);
    }
    h->started = now(CLOCK_MONOTONIC);
    h->cpu_started = now(CLOCK_THREAD_CPUTIME_ID);
    if (virtual_artifact_path(h->sdk, "plan.txt", plan, sizeof(plan)) ||
        virtual_artifact_path(h->sdk, "result.json", h->output, sizeof(h->output))) {
        exit(74);
    }
    FILE *in = fopen(plan, "r");
    if (!in || fscanf(in, "%u%u%u%u%u%u", &h->base, &h->bytes, &h->limit,
                      &h->right, &h->hits, &h->start_pc) != 6 || fclose(in)) {
        exit(74);
    }
    h->ops = virtual_span_api(h->sdk);
    if (!h->ops || h->ops->version != 2) {
        finish(h, 88, "unsupported", "mapping_api", 0, h->start_pc, "reserve", 0, NULL);
    }
    h->granule = MAX(h->ops->translation_page, h->ops->host_page);
    if ((h->base | h->bytes) % h->granule || h->granule % 8 ||
        !(h->arena = h->ops->reserve(h->base, h->bytes, fault, h))) {
        finish(h, 88, "unsupported", "arena_reservation", h->base, h->start_pc, "reserve", 0, NULL);
    }
    h->restart = true;
    h->ops->resume_at(h->start_pc | 1);
}

static unsigned caller(Heap *h)
{
    unsigned lr = virtual_read_register(h->sdk, VIRTUAL_ARM_V7M_LR);
    if (!h->arena || !(lr & 1) || lr >= 0xffffffe0) {
        finish(h, 88, "unsupported", "allocator_return", 0, lr, "call", 0, NULL);
    }
    return lr;
}

static void allocate(unsigned cpu, void *userdata)
{
    Heap *h = &worker;
    unsigned lr = caller(h);
    unsigned n = virtual_read_register(h->sdk, VIRTUAL_ARM_V7M_R0);
    if (!n) {
        virtual_write_register(h->sdk, VIRTUAL_ARM_V7M_R0, 0);
        virtual_write_register(h->sdk, VIRTUAL_ARM_V7M_PC, lr);
        return;
    }
    uint64_t g = h->granule;
    uint64_t rounded = ((uint64_t)n + 7) & ~UINT64_C(7);
    uint64_t span = (rounded + g - 1) & ~(g - 1);
    if (h->count >= h->limit || span + 2*g > h->bytes - h->cursor) {
        finish(h, 87, "resource_exhausted", "slot_budget", 0, lr, "allocate", n, NULL);
    }
    if (h->count == h->capacity) {
        unsigned capacity = MIN((uint64_t)h->limit, MAX(16u, 2ull * h->capacity));
        Allocation *slots = g_try_realloc_n(h->slots, capacity, sizeof(*slots));
        if (!slots) {
            finish(h, 87, "resource_exhausted", "history", 0, lr, "allocate", n, NULL);
        }
        h->slots = slots;
        h->capacity = capacity;
    }
    unsigned begin = h->base + h->cursor + g;
    unsigned end = begin + span;
    uint64_t t = now(CLOCK_MONOTONIC);
    PluginSpan *mapping = h->ops->map(h->arena, begin - h->base, span);
    h->mapping_ns += now(CLOCK_MONOTONIC) - t;
    if (!mapping) {
        finish(h, 87, "resource_exhausted", "payload_mapping", begin, lr, "allocate", n, NULL);
    }
    Allocation *a = &h->slots[h->count++];
    h->mapping_operations++;
    *a = (Allocation){begin, end, h->right ? end - rounded : begin, n, rounded, lr, 0, mapping};
    h->cursor += span + 2*g;
    h->requested_total += n;
    h->live += n;
    h->live_span += span;
    h->peak_live = MAX(h->peak_live, h->live);
    h->peak_objects = MAX(h->peak_objects, h->count - h->frees);
    h->peak_span = MAX(h->peak_span, h->live_span);
    virtual_write_register(h->sdk, VIRTUAL_ARM_V7M_R0, a->pointer);
    /* The rule's RW_CFI flag emits an unconditional exit from this TB. */
    virtual_write_register(h->sdk, VIRTUAL_ARM_V7M_PC, lr);
}

static void release(unsigned cpu, void *userdata)
{
    Heap *h = &worker;
    unsigned lr = caller(h);
    unsigned p = virtual_read_register(h->sdk, VIRTUAL_ARM_V7M_R0);
    if (p) {
        Allocation *a = lookup(h, p);
        if (!a || p != a->pointer || !a->mapping) {
            const char *reason = "invalid_free";
            if (a && p == a->pointer) {
                reason = "double_free";
            } else if (a && p > a->pointer && p - a->pointer < a->requested) {
                reason = "interior_free";
            }
            finish(h, 86, "violation", reason, p, lr, "free", 0, a);
        }
        a->free_pc = lr;
        uint64_t t = now(CLOCK_MONOTONIC);
        h->ops->revoke(h->arena, a->mapping);
        h->mapping_ns += now(CLOCK_MONOTONIC) - t;
        h->revocation_operations++;
        a->mapping = NULL;
        h->frees++;
        h->live -= a->requested;
        h->live_span -= a->end - a->begin;
        h->retired_bytes += a->end - a->begin;
    }
    virtual_write_register(h->sdk, VIRTUAL_ARM_V7M_PC, lr);
}

static void checkpoint(unsigned cpu, void *userdata)
{
    Heap *h = &worker;
    if (h->arena && --h->hits == 0) {
        finish(h, 0, "completed", "workload_endpoint", 0, virtual_pc(h->sdk), "finish", 0, NULL);
    }
}

static int initialize(const VirtualContext *ctx)
{
    worker.sdk = ctx;
    return virtual_register_callback(ctx, "heap_sanitizer_start", start) ||
           virtual_register_callback(ctx, "heap_sanitizer_alloc", allocate) ||
           virtual_register_callback(ctx, "heap_sanitizer_free", release) ||
           virtual_register_callback(ctx, "heap_sanitizer_finish", checkpoint) ? -1 : 0;
}
VIRTUAL_PLUGIN("heap_sanitizer", initialize);
