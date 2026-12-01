/* Cortex-M adapter and host-owned ledger. Each worker owns one QEMU process. */
#include <fastdyn_runtime.h>
#include <fastdyn/arch/arm_v7m.h>
#include <glib.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include "../../utils/heap_ledger.h"

typedef struct {
    unsigned begin, end, pointer, requested, rounded, alloc_pc, free_pc, id;
    uint64_t operation;
    PluginSpan *mapping;
} Allocation;

typedef struct {
    unsigned size, next, end;
} Bin;

typedef struct {
    const VirtualContext *sdk;
    const struct qemu_plugin_span_api *ops;
    PluginArena *arena;
    Allocation *slots;
    Bin *bins;
    unsigned bin_count, slot_count, prepared_slots, prepared_hits, prepared_bytes;
    unsigned base, bytes, limit, right, hits, start_pc, granule;
    unsigned cursor, count, capacity, frees, live, peak_live, peak_objects;
    unsigned live_span, peak_span, retired_bytes;
    unsigned mapping_operations, revocation_operations;
    uint64_t started, cpu_started, reservation_ns, mapping_ns, requested_total, preallocation_ns;
    bool restart;
    HeapIdentity identity;
    unsigned alloc_entry;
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
    VirtualBoundary event = {.source = "heap_sanitizer", .phase = code ? "aborted" : "shutdown",
                             .generation = 1, .sequence = h->identity.operation};
    if (virtual_publish_boundary(&event) && !code) { code = 89; status = "analysis_error"; }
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
            "\"preallocated_slots\":%u,\"preallocated_hits\":%u,"
            "\"preallocated_payload_bytes\":%u,\"bin_metadata_bytes\":%zu,"
            "\"preallocation_ns\":%" G_GUINT64_FORMAT ","
            "\"execution_after_setup_ns\":%" G_GUINT64_FORMAT ","
            "\"guest_interval_ns\":%" G_GUINT64_FORMAT ","
            "\"vcpu_thread_ns\":%" G_GUINT64_FORMAT,
            status, reason, address, pc, op, width, h->right ? "right" : "left",
            h->count, h->frees, h->requested_total, h->peak_live, h->peak_objects,
            h->cursor, h->capacity * sizeof(*a), h->peak_span, h->retired_bytes,
            h->arena ? h->bytes : 0, h->arena ? h->bytes / h->ops->translation_page : 0,
            h->granule, h->ops ? h->ops->host_page : 0, h->ops ? h->ops->translation_page : 0,
            h->reservation_ns, h->mapping_ns, h->mapping_operations, h->revocation_operations,
            h->prepared_slots, h->prepared_hits, h->prepared_bytes,
            h->bin_count * sizeof(*h->bins), h->preallocation_ns,
            elapsed - h->reservation_ns,
            elapsed, cpu_elapsed);
    if (a) {
        fprintf(out, ",\"allocation_id\":%u,\"pointer\":%u,\"requested\":%u,"
                "\"rounded\":%u,\"tail_slack\":%u,\"leading_guard\":[%u,%u],"
                "\"payload\":[%u,%u],\"trailing_guard\":[%u,%u],"
                "\"alloc_return_pc\":%u,\"free_return_pc\":%u",
                a->id, a->pointer, a->requested, a->rounded,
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
    size_t lo = 0, hi = h->slot_count;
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
    if (a && a->id) {
        reason = addr >= a->begin && addr < a->end ? "use_after_free" : "spatial_guard";
    } else {
        a = NULL;
    }
    finish(h, 86, "violation", reason, addr, pc, write ? "write" : "read", width, a);
}

static void grow_ledger(Heap *h, unsigned needed, unsigned pc)
{
    if (needed <= h->capacity) {
        return;
    }
    unsigned capacity = MIN((uint64_t)h->limit,
                            MAX(needed, MAX(16u, 2ull * h->capacity)));
    Allocation *slots = g_try_realloc_n(h->slots, capacity, sizeof(*slots));
    if (!slots) {
        finish(h, 87, "resource_exhausted", "history", 0, pc, "allocate", 0, NULL);
    }
    h->slots = slots;
    h->capacity = capacity;
}

static void prepare_bins(Heap *h, FILE *plan)
{
    uint64_t started = now(CLOCK_MONOTONIC);
    if (!h->bin_count) {
        return;
    }
    if (h->ops->version < 3 || !h->ops->prepare || !h->ops->activate) {
        finish(h, 88, "unsupported", "prepared_span_api", 0, h->start_pc, "prepare", 0, NULL);
    }
    h->bins = g_try_new0(Bin, h->bin_count);
    if (!h->bins) {
        finish(h, 87, "resource_exhausted", "bin_metadata", 0, h->start_pc, "prepare", 0, NULL);
    }
    for (unsigned i = 0; i < h->bin_count; ++i) {
        unsigned size, count;
        if (fscanf(plan, "%u%u", &size, &count) != 2) {
            exit(74);
        }
        uint64_t g = h->granule;
        uint64_t span = ((uint64_t)size + g - 1) & ~(g - 1);
        if (!size || !count || count > h->limit - h->slot_count ||
            (span + 2*g) * count > h->bytes - h->cursor) {
            finish(h, 87, "resource_exhausted", "preallocation_budget", 0,
                   h->start_pc, "prepare", 0, NULL);
        }
        grow_ledger(h, h->slot_count + count, h->start_pc);
        h->bins[i] = (Bin){span, h->slot_count, h->slot_count + count};
        for (unsigned j = 0; j < count; ++j) {
            unsigned begin = h->base + h->cursor + g;
            PluginSpan *mapping = h->ops->prepare(h->arena, begin - h->base, span, true);
            if (!mapping) {
                finish(h, 87, "resource_exhausted", "payload_preparation", begin,
                       h->start_pc, "prepare", 0, NULL);
            }
            h->slots[h->slot_count++] = (Allocation){
                .begin = begin, .end = begin + span, .mapping = mapping,
            };
            h->cursor += span + 2*g;
            h->prepared_bytes += span;
            h->prepared_slots++;
        }
    }
    h->preallocation_ns = now(CLOCK_MONOTONIC) - started;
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
                      &h->right, &h->hits, &h->start_pc) != 6) {
        exit(74);
    }
    /* A six-field plan from an older host means no prepared bins. */
    int fields = fscanf(in, "%u", &h->bin_count);
    if ((fields != 1 && fields != EOF) || h->bin_count > h->limit) {
        exit(74);
    }
    for (unsigned i = 0; i < sizeof(h->identity.instance); i += 4) {
        uint32_t random = g_random_int();
        memcpy(h->identity.instance + i, &random, 4);
    }
    h->identity.generation = 1;
    h->ops = virtual_span_api(h->sdk);
    if (!h->ops || h->ops->version < 2 || h->ops->version > 3) {
        finish(h, 88, "unsupported", "mapping_api", 0, h->start_pc, "reserve", 0, NULL);
    }
    h->granule = MAX(h->ops->translation_page, h->ops->host_page);
    if ((h->base | h->bytes) % h->granule || h->granule % 8 ||
        !(h->arena = h->ops->reserve(h->base, h->bytes, fault, h))) {
        finish(h, 88, "unsupported", "arena_reservation", h->base, h->start_pc, "reserve", 0, NULL);
    }
    prepare_bins(h, in);
    if (fclose(in)) {
        exit(74);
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
    Allocation *a = NULL;
    for (unsigned i = 0; i < h->bin_count; ++i) {
        Bin *bin = &h->bins[i];
        if (span <= bin->size && bin->next < bin->end) {
            a = &h->slots[bin->next++];
            break;
        }
    }
    if (!a) {
        if (h->slot_count >= h->limit || span + 2*g > h->bytes - h->cursor) {
            finish(h, 87, "resource_exhausted", "slot_budget", 0, lr, "allocate", n, NULL);
        }
        grow_ledger(h, h->slot_count + 1, lr);
        unsigned begin = h->base + h->cursor + g;
        a = &h->slots[h->slot_count++];
        *a = (Allocation){ .begin = begin, .end = begin + span };
        h->cursor += span + 2*g;
    }
    span = a->end - a->begin;
    uint64_t t = now(CLOCK_MONOTONIC);
    if (a->mapping) {
        if (!h->ops->activate(h->arena, a->mapping)) {
            finish(h, 88, "unsupported", "payload_activation", a->begin, lr, "allocate", n, NULL);
        }
        h->prepared_hits++;
    } else {
        a->mapping = h->ops->map(h->arena, a->begin - h->base, span);
    }
    h->mapping_ns += now(CLOCK_MONOTONIC) - t;
    if (!a->mapping) {
        finish(h, 87, "resource_exhausted", "payload_mapping", a->begin, lr, "allocate", n, NULL);
    }
    h->mapping_operations++;
    a->id = ++h->count;
    a->pointer = h->right ? a->end - rounded : a->begin;
    a->requested = n;
    a->rounded = rounded;
    a->alloc_pc = lr;
    a->operation = h->identity.operation;
    h->alloc_entry = virtual_pc(h->sdk);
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
        if (!a || !a->id || p != a->pointer || !a->mapping) {
            const char *reason = "invalid_free";
            if (a && p == a->pointer) {
                reason = "double_free";
            } else if (a && p > a->pointer && p - a->pointer < a->requested) {
                reason = "interior_free";
            }
            finish(h, 86, "violation", reason, p, lr, "free", 0, a && a->id ? a : NULL);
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
    if (!h->arena) { return; }
    VirtualBoundary event = {.source = "heap_sanitizer", .phase = "completed",
                             .generation = 1, .sequence = ++h->identity.operation};
    if (virtual_publish_boundary(&event)) {
        finish(h, 89, "analysis_error", "boundary_subscriber", 0, virtual_pc(h->sdk), "finish", 0, NULL);
    }
    if (--h->hits == 0) {
        finish(h, 0, "completed", "workload_endpoint", 0, virtual_pc(h->sdk), "finish", 0, NULL);
    }
}

static bool ledger(HeapIdentity *identity, HeapVisitor visit, void *opaque, void *owner)
{
    Heap *h = owner;
    if (!h->arena) { return false; }
    *identity = h->identity;
    identity->allocations = h->count;
    identity->frees = h->frees;
    identity->live_bytes = h->live;
    identity->granule = h->granule;
    for (unsigned i = 0; visit && i < h->slot_count; ++i) {
        Allocation *a = &h->slots[i];
        if (a->id && a->mapping) {
            HeapObject object = {a->id, a->pointer, a->requested, a->alloc_pc,
                                 h->alloc_entry, a->operation, a->begin, a->end - a->begin};
            if (!visit(&object, opaque)) { return false; }
        }
    }
    return true;
}

static int initialize(const VirtualContext *ctx)
{
    worker.sdk = ctx;
    if (!heap_ledger_register(ledger, &worker)) { return -1; }
    return virtual_register_callback(ctx, "heap_sanitizer_start", start) ||
           virtual_register_callback(ctx, "heap_sanitizer_alloc", allocate) ||
           virtual_register_callback(ctx, "heap_sanitizer_free", release) ||
           virtual_register_callback(ctx, "heap_sanitizer_finish", checkpoint) ? -1 : 0;
}
VIRTUAL_PLUGIN("heap_sanitizer", initialize);
