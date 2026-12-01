/* Eager snapshots at committed operation boundaries. No memory-access hooks. */
#define _GNU_SOURCE
#include <fastdyn_runtime.h>
#include "../../utils/heap_ledger.h"
#include <glib.h>
#include <errno.h>
#include <limits.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/resource.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define HEADER 88
#define MAX_ROOTS 32
#define MAX_TASKS 128

typedef struct { uint64_t address, size; } Range;
typedef struct {
    uint8_t *bytes;
    size_t used;
    uint64_t sequence;
    uint32_t objects, roots, registers, providers, status;
} Slot;
typedef struct {
    const VirtualContext *sdk;
    const struct qemu_plugin_capture_api *capture;
    int fd;
    unsigned budget, mode, timeout, expected, pending, head, requested, failed, peak_pending;
    unsigned stack_low, stack_high, task_count, current_task, offsets[7];
    Range roots[MAX_ROOTS];
    unsigned lists[MAX_ROOTS], nroots, nlists;
    Slot slots[2];
    bool active, done;
    uint32_t msp, psp;
    bool saw_msp, saw_psp;
    uint64_t copy_ns, wait_ns, transport_ns, drain_ns, bytes, peak_bytes;
    uint64_t worker_cpu_ns, worker_latency_ns;
    FILE *pauses;
    char output[PATH_MAX];
    uint8_t *manifest;
    size_t manifest_size;
} Leak;
static Leak worker;

static uint64_t now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}
static uint64_t get(const uint8_t *p, unsigned n)
{
    uint64_t value = 0;
    for (unsigned i = 0; i < n; ++i) { value |= (uint64_t)p[i] << (8*i); }
    return value;
}
static void put(uint8_t *p, uint64_t value, unsigned n)
{
    for (unsigned i = 0; i < n; ++i) { p[i] = value >> (8*i); }
}
static uint8_t *record(Leak *l, Slot *s, unsigned kind, size_t length)
{
    if (length > l->budget || s->used > l->budget - length ||
        l->budget - s->used - length < 8 || length > UINT32_MAX) {
        s->status = 1;
        return NULL;
    }
    uint8_t *out = s->bytes + s->used;
    put(out, kind, 4);
    put(out + 4, length, 4);
    s->used += length + 8;
    return out + 8;
}
static bool io(Leak *l, void *buffer, size_t length, bool write)
{
    uint8_t *p = buffer;
    uint64_t deadline = now() + (uint64_t)l->timeout * 1000000;
    while (length) {
        uint64_t t = now();
        if (t >= deadline) { return false; }
        struct pollfd fd = {l->fd, write ? POLLOUT : POLLIN, 0};
        int rc = poll(&fd, 1, (deadline - t + 999999) / 1000000);
        if (rc < 0 && errno == EINTR) { continue; }
        if (rc <= 0 || !(fd.revents & fd.events)) { return false; }
        ssize_t n = write ? send(l->fd, p, length, MSG_NOSIGNAL | MSG_DONTWAIT)
                          : recv(l->fd, p, length, MSG_DONTWAIT);
        if (n < 0 && (errno == EINTR || errno == EAGAIN)) { continue; }
        if (n <= 0) { return false; }
        p += n;
        length -= n;
    }
    return true;
}
static bool acknowledge(Leak *l)
{
    uint8_t ack[32];
    if (!l->pending || !io(l, ack, sizeof(ack), false) ||
        get(ack, 8) != l->slots[l->head].sequence) {
        l->failed++;
        return false;
    }
    unsigned status = get(ack + 8, 4);
    if (status != (l->mode == 2 ? 3u : 0u)) { l->failed++; }
    l->worker_cpu_ns += get(ack + 16, 8);
    l->worker_latency_ns += get(ack + 24, 8);
    l->slots[l->head].used = 0;
    l->head = (l->head + 1) % 2;
    l->pending--;
    return true;
}
static bool payload(const HeapObject *object, void *opaque)
{
    Leak *l = opaque;
    Slot *s = &l->slots[(l->head + l->pending) % 2];
    size_t before = s->used;
    if (object->size > l->budget - 72) { s->status = 1; return false; }
    uint8_t *p = record(l, s, 1, 64 + object->size);
    if (!p) { return false; }
    const uint64_t fields[] = {object->id, object->base, object->size, object->caller_pc,
                              object->entry_pc, object->operation, object->span_base, object->span_size};
    for (unsigned i = 0; i < 8; ++i) { put(p + i*8, fields[i], 8); }
    if (!l->capture->read_ram(object->base, p + 64, object->size)) {
        s->used = before;
        s->status = 1;
        return false;
    }
    s->objects++;
    return true;
}
static bool read32(Leak *l, uint64_t address, uint32_t *value)
{
    uint8_t data[4];
    if (address > UINT32_MAX - 3 || !l->capture->read_ram(address, data, 4)) { return false; }
    *value = get(data, 4);
    return true;
}
static bool root(Leak *l, Slot *s, unsigned provider, uint64_t address, size_t size, uint64_t owner)
{
    size_t before = s->used;
    uint8_t *p = record(l, s, 2, 32 + size);
    if (!p) { return false; }
    put(p, provider, 4); put(p+4, size ? 0 : 1, 4);
    put(p+8, address, 8); put(p+16, owner, 8); put(p+24, size, 8);
    if (size && !l->capture->read_ram(address, p+32, size)) {
        s->used = before;
        s->status = 1;
        return false;
    }
    s->roots++;
    return true;
}
static bool reg(void *opaque, const char *name, const uint8_t *bytes, size_t size)
{
    Leak *l = opaque;
    Slot *s = &l->slots[(l->head + l->pending) % 2];
    uint8_t *p = record(l, s, 3, 40 + size);
    if (!p || strlen(name) >= 32) { s->status = 1; return false; }
    memset(p, 0, 32); memcpy(p, name, strlen(name));
    put(p+32, size, 4); put(p+36, 0, 4); memcpy(p+40, bytes, size);
    s->registers++;
    if (!strcmp(name, "msp") && size == 4) { l->msp = get(bytes, 4); l->saw_msp = true; }
    if (!strcmp(name, "psp") && size == 4) { l->psp = get(bytes, 4); l->saw_psp = true; }
    return true;
}
static void provider(Leak *l, Slot *s, const char *name, bool complete, unsigned reason)
{
    uint8_t *p = record(l, s, 4, 40);
    if (!p) { return; }
    memset(p, 0, 32); memcpy(p, name, MIN(strlen(name), 31));
    put(p+32, complete ? 0 : 1, 4); put(p+36, complete ? 0 : reason, 4);
    s->providers++;
    if (!complete) { s->status = 1; }
}
/* Query already copied records, never another version of the allocator ledger. */
static bool owner(Slot *s, uint64_t address, uint64_t *base, uint64_t *size)
{
    for (size_t i = HEADER; i < s->used; i += 8 + get(s->bytes+i+4, 4)) {
        if (get(s->bytes+i, 4) != 1) { continue; }
        uint8_t *p = s->bytes + i + 8;
        uint64_t b = get(p+8, 8), n = get(p+16, 8);
        if (address >= b && address - b < n) { *base = b; *size = n; return true; }
    }
    return false;
}
static bool tasks(Leak *l, Slot *s)
{
    uint32_t count, current;
    uint32_t found[MAX_TASKS];
    unsigned nfound = 0;
    if (!read32(l, l->task_count, &count) || !count || count > MAX_TASKS ||
        !read32(l, l->current_task, &current)) { return false; }
    for (unsigned i = 0; i < l->nlists; ++i) {
        uint32_t n, item;
        uint64_t sentinel = (uint64_t)l->lists[i] + l->offsets[1];
        if (!read32(l, (uint64_t)l->lists[i] + l->offsets[0], &n) || n > count ||
            !read32(l, sentinel + l->offsets[2], &item)) { return false; }
        for (unsigned j = 0; j < n; ++j) {
            uint32_t task;
            if (item == sentinel || !read32(l, (uint64_t)item + l->offsets[4], &task)) { return false; }
            unsigned k;
            for (k = 0; k < nfound && found[k] != task; ++k) {}
            if (k == nfound) {
                if (nfound == MAX_TASKS) { return false; }
                found[nfound++] = task;
            }
            if (!read32(l, (uint64_t)item + l->offsets[3], &item)) { return false; }
        }
        if (item != sentinel) { return false; }
    }
    if (nfound != count) { return false; }
    bool saw_current = false;
    for (unsigned i = 0; i < nfound; ++i) {
        uint32_t stack, top;
        uint64_t base, size;
        if (!owner(s, found[i], &base, &size) || base != found[i] ||
            l->offsets[5] + 4 > size || l->offsets[6] + 4 > size ||
            !root(l, s, 2, 0, 0, base) ||
            !read32(l, (uint64_t)found[i] + l->offsets[5], &stack) ||
            !read32(l, (uint64_t)found[i] + l->offsets[6], &top) ||
            !owner(s, stack, &base, &size) || base != stack ||
            top < base || top >= base + size || !root(l, s, 2, 0, 0, base)) { return false; }
        if (found[i] == current) {
            saw_current = true;
            if (!l->saw_psp || l->psp < base || l->psp > base + size) { return false; }
        }
    }
    return saw_current;
}
static void capture(Leak *l, Slot *s, uint64_t sequence)
{
    s->used = HEADER;
    s->sequence = sequence;
    s->objects = s->roots = s->registers = s->providers = s->status = 0;
    HeapIdentity identity = {0};
    bool entered = l->capture && l->capture->version == 1 && l->capture->begin();
    if (entered) {
        if (!heap_ledger_visit(&identity, payload, l)) { s->status = 1; }
        /* Independent totals from the ledger at this safe point allow the worker
         * to reconcile copied records and detect incomplete payload inventories. */
        uint8_t *ledger = record(l, s, 6, 24);
        if (ledger) {
            put(ledger, identity.allocations, 8);
            put(ledger + 8, identity.frees, 8);
            put(ledger + 16, identity.live_bytes, 8);
        }
        l->saw_msp = l->saw_psp = false;
        bool registers = l->capture->registers(reg, l);
        provider(l, s, "cpu_registers", registers, 1);
        bool globals = true;
        for (unsigned i = 0; i < l->nroots; ++i) {
            globals &= root(l, s, 1, l->roots[i].address, l->roots[i].size, 0);
        }
        provider(l, s, "globals_excluding_heap", globals, 2);
        bool task_roots = tasks(l, s);
        provider(l, s, "all_task_contexts_and_stacks", task_roots, 3);
        bool stack = l->saw_msp && l->msp >= l->stack_low && l->msp <= l->stack_high;
        if (stack) { stack = root(l, s, 3, l->msp, l->stack_high - l->msp, 0); }
        provider(l, s, "exception_stack", stack, 4);
        provider(l, s, "cpu_only_devices_no_references", true, 0);
        l->capture->end();
    } else {
        s->status = 1;
        provider(l, s, "safe_capture", false, 5);
    }
    if (s->status) {
        /* A failed capture contains no partial payload presented as valid state. */
        unsigned reason = s->status;
        s->used = HEADER;
        s->objects = s->roots = s->registers = s->providers = 0;
        provider(l, s, "capture_incomplete", false, reason);
    }
    uint8_t *metadata = record(l, s, 5, l->manifest_size);
    if (metadata) { memcpy(metadata, l->manifest, l->manifest_size); }
    uint8_t *p = s->bytes;
    memcpy(p, "FDLEAK01", 8); put(p+8, 2, 4); put(p+12, 4, 4); put(p+16, 0, 4);
    put(p+20, s->status, 4); put(p+24, identity.generation, 8); put(p+32, sequence, 8);
    memcpy(p+40, identity.instance, 16);
    put(p+56, s->objects, 4); put(p+60, s->roots, 4); put(p+64, s->registers, 4);
    put(p+68, s->providers, 4); put(p+72, identity.granule ? identity.granule : 4096, 8);
    put(p+80, s->used, 8);
}
static void leak_shutdown(void)
{
    Leak *l = &worker;
    if (!l->active || l->done) { return; }
    l->done = true;
    uint64_t started = now();
    while (l->pending) { if (!acknowledge(l)) { break; } }
    uint8_t end[8] = {0};
    if (!io(l, end, 8, true)) { l->failed++; }
    close(l->fd);
    l->drain_ns = now() - started;
    struct rusage usage;
    getrusage(RUSAGE_SELF, &usage);
    FILE *out = fopen(l->output, "w");
    if (out) {
        fprintf(out, "{\"requested\":%u,\"failed\":%u,\"pending\":%u,\"peak_slots\":%u,"
                "\"snapshot_bytes\":%" G_GUINT64_FORMAT ",\"peak_queued_bytes\":%" G_GUINT64_FORMAT ","
                "\"copy_ns\":%" G_GUINT64_FORMAT ",\"producer_wait_ns\":%" G_GUINT64_FORMAT ","
                "\"transport_ns\":%" G_GUINT64_FORMAT ",\"final_drain_ns\":%" G_GUINT64_FORMAT ","
                "\"worker_cpu_ns\":%" G_GUINT64_FORMAT ",\"worker_latency_ns\":%" G_GUINT64_FORMAT ","
                "\"snapshot_buffer_reservation\":%u,\"qemu_peak_rss_kib\":%ld}\n",
                l->requested, l->failed, l->pending, l->peak_pending, l->bytes, l->peak_bytes,
                l->copy_ns, l->wait_ns, l->transport_ns, l->drain_ns, l->worker_cpu_ns,
                l->worker_latency_ns, l->budget * 2, usage.ru_maxrss);
        if (fclose(out)) { l->failed++; }
    } else { l->failed++; }
    if (l->pauses) { fclose(l->pauses); }
}
static int boundary(const VirtualBoundary *event, void *opaque)
{
    Leak *l = opaque;
    if (strcmp(event->phase, "completed")) {
        leak_shutdown();
        return l->failed ? -1 : 0;
    }
    if (l->done || event->generation != 1) { l->failed++; return -1; }
    if (event->sequence != (uint64_t)l->requested + 1 || l->requested >= l->expected) {
        l->failed++;
        return -1;
    }
    ++l->requested;
    uint64_t t = now();
    /* Reserve a slot before taking BQL. Acknowledgements release ownership. */
    if (l->pending == 2 && !acknowledge(l)) { return -1; }
    l->wait_ns += now() - t;
    Slot *s = &l->slots[(l->head + l->pending) % 2];
    t = now();
    capture(l, s, event->sequence);
    uint64_t pause = now() - t;
    l->copy_ns += pause;
    if (l->pauses) { fprintf(l->pauses, "%" G_GUINT64_FORMAT " %" G_GUINT64_FORMAT " %zu\n", event->sequence, pause, s->used); }
    l->bytes += s->used;
    uint64_t queued = s->used;
    for (unsigned i = 0; i < l->pending; ++i) { queued += l->slots[(l->head+i)%2].used; }
    l->peak_bytes = MAX(l->peak_bytes, queued);
    l->peak_pending = MAX(l->peak_pending, l->pending + 1);
    uint8_t *frame = s->bytes - 8;
    put(frame, s->used, 8);
    t = now();
    if (!io(l, frame, s->used + 8, true)) { l->failed++; return -1; }
    l->transport_ns += now() - t;
    ++l->pending;
    if (l->mode == 1 && !acknowledge(l)) { return -1; }
    return 0;
}
static int activate(const VirtualContext *ctx)
{
    Leak *l = &worker;
    char path[PATH_MAX], address[80];
    if (virtual_artifact_path(ctx, "plan.txt", path, sizeof(path))) { return -1; }
    FILE *plan = fopen(path, "r");
    if (!plan) { return -1; }
    l->sdk = ctx;
    if (fscanf(plan, "%79s%u%u%u%u", address, &l->budget, &l->mode, &l->timeout, &l->expected) != 5 ||
        l->mode > 2 || !l->timeout || l->timeout > 300000 || !l->expected ||
        l->budget < 1024 || l->budget > 64*1024*1024 ||
        fscanf(plan, "%u%u%u%u", &l->stack_low, &l->stack_high, &l->task_count, &l->current_task) != 4) { fclose(plan); return -1; }
    for (unsigned i = 0; i < 7; ++i) { if (fscanf(plan, "%u", &l->offsets[i]) != 1) { fclose(plan); return -1; } }
    if (fscanf(plan, "%u", &l->nroots) != 1 || l->nroots > MAX_ROOTS) { fclose(plan); return -1; }
    for (unsigned i = 0; i < l->nroots; ++i) {
        if (fscanf(plan, "%" G_GUINT64_FORMAT "%" G_GUINT64_FORMAT, &l->roots[i].address, &l->roots[i].size) != 2) { fclose(plan); return -1; }
    }
    if (fscanf(plan, "%u", &l->nlists) != 1 || l->nlists > MAX_ROOTS) { fclose(plan); return -1; }
    for (unsigned i = 0; i < l->nlists; ++i) { if (fscanf(plan, "%u", &l->lists[i]) != 1) { fclose(plan); return -1; } }
    fclose(plan);
    if (virtual_artifact_path(ctx, "manifest.json", path, sizeof(path))) { return -1; }
    gchar *metadata = NULL;
    if (!g_file_get_contents(path, &metadata, &l->manifest_size, NULL) || l->manifest_size > 65536) { return -1; }
    l->manifest = (uint8_t *)metadata;
    l->capture = virtual_capture_api(ctx);
    if (!l->capture || l->capture->version != 1) { return -1; }
    for (unsigned i = 0; i < 2; ++i) {
        /* The prefix precedes the immutable snapshot so a single socket write
         * transfers an entire small frame without copying the payload. */
        uint8_t *frame = g_try_malloc(l->budget + 8u);
        if (!frame) { return -1; }
        l->slots[i].bytes = frame + 8;
    }
    l->fd = socket(AF_UNIX, SOCK_STREAM, 0);
    struct sockaddr_un remote = {.sun_family = AF_UNIX};
    memcpy(remote.sun_path + 1, address, strlen(address));
    if (l->fd < 0 || connect(l->fd, (struct sockaddr *)&remote,
                            offsetof(struct sockaddr_un, sun_path) + 1 + strlen(address))) { return -1; }
    struct ucred peer;
    socklen_t peer_size = sizeof(peer);
    if (getsockopt(l->fd, SOL_SOCKET, SO_PEERCRED, &peer, &peer_size) ||
        peer_size != sizeof(peer) || peer.uid != geteuid()) { return -1; }
    if (virtual_artifact_path(ctx, "capture.json", l->output, sizeof(l->output)) ||
        virtual_artifact_path(ctx, "pauses.txt", path, sizeof(path))) { return -1; }
    l->pauses = fopen(path, "w");
    if (!l->pauses) { return -1; }
    l->active = true;
    atexit(leak_shutdown);
    return virtual_subscribe_boundary(ctx, "heap_sanitizer", boundary, l);
}
static void start(unsigned cpu, void *opaque)
{
    if (!worker.active) {
        virtual_log(worker.sdk, VIRTUAL_LOG_ERROR, "leak worker activation failed");
        exit(89);
    }
}
static int prepare_worker(const VirtualContext *ctx)
{
    if (!virtual_callback_configured(ctx, start)) { return 0; }
    return activate(ctx);
}

static int initialize(const VirtualContext *ctx)
{
    worker.sdk = ctx;
    if (virtual_register_callback(ctx, "leak_sanitizer_start", start)) { return -1; }
    return virtual_register_post_device_init(ctx, prepare_worker);
}
VIRTUAL_PLUGIN("leak_sanitizer", initialize);
