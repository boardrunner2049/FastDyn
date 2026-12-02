/* Diagnostic entry census. No allocation truth or per-access instrumentation. */
#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <fastdyn_runtime.h>
#include <fastdyn/arch/arm32.h>

#define PROFILE_MAX 64
typedef struct {
    int size_arg, multiplier_arg;
    uint64_t calls, bytes, zero, under_page, at_page, over_page, overflow;
    uint64_t unknown, maximum, projected_payload, bins[33];
} ProfileEntry;
typedef struct {
    const VirtualContext *ctx;
    ProfileEntry entries[PROFILE_MAX];
    unsigned count;
    uint64_t start_ns;
    int active, error;
} HeapProfile;
static HeapProfile profile;

static uint64_t profile_now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static void profile_write(void) {
    HeapProfile *p = &profile;
    char path[4096];
    if (!p->active) { return; }
    if (virtual_artifact_path(p->ctx, "counts.json", path, sizeof(path))) { return; }
    FILE *out = fopen(path, "w");
    if (!out) { virtual_log(p->ctx, VIRTUAL_LOG_ERROR, "cannot write heap profile"); return; }
    fprintf(out, "{\"status\":\"%s\",\"observation_wall_ns\":%" PRIu64 ",\"entries\":[",
            p->error ? "measurement_error" : "observed", profile_now() - p->start_ns);
    for (unsigned i = 0; i < p->count; i++) {
        ProfileEntry *e = &p->entries[i];
        fprintf(out, "%s{\"index\":%u,\"calls\":%" PRIu64 ",\"requested_bytes\":%" PRIu64
                ",\"zero\":%" PRIu64 ",\"under_4k\":%" PRIu64 ",\"at_4k\":%" PRIu64
                ",\"over_4k\":%" PRIu64 ",\"size_overflow\":%" PRIu64
                ",\"unknown_size\":%" PRIu64 ",\"max_request\":%" PRIu64
                ",\"projected_payload_if_success\":%" PRIu64 ",\"ceil_log2_size_bins\":[",
                i ? "," : "", i, e->calls, e->bytes, e->zero, e->under_page, e->at_page,
                e->over_page, e->overflow, e->unknown, e->maximum, e->projected_payload);
        for (unsigned j = 0; j < 33; j++) {
            fprintf(out, "%s%" PRIu64, j ? "," : "", e->bins[j]);
        }
        fputs("]}", out);
    }
    fputs("]}\n", out);
    if (fclose(out)) { virtual_log(p->ctx, VIRTUAL_LOG_ERROR, "heap profile write failed"); }
}

static int profile_arg(int index, uint64_t *value) {
    uint8_t bytes[4];
    size_t size = 0;
    if (virtual_read_register_bytes(profile.ctx, VIRTUAL_ARM32_R0 + index,
                                    bytes, sizeof(bytes), &size) || size != 4) { return -1; }
    *value = (uint64_t)bytes[0] | (uint64_t)bytes[1] << 8 |
             (uint64_t)bytes[2] << 16 | (uint64_t)bytes[3] << 24;
    return 0;
}

static void profile_entry(unsigned cpu, void *userdata) {
    HeapProfile *p = &profile;
    char *end;
    if (!p->active || p->error || !userdata) { return; }
    errno = 0;
    long index = strtol(userdata, &end, 10);
    if (errno || end == userdata || *end || cpu || index < -1 || index >= p->count) {
        p->error = 1; return;
    }
    if (index == -1) { return; }
    ProfileEntry *e = &p->entries[index];
    if (e->calls == UINT64_MAX) { p->error = 1; return; }
    e->calls++;
    if (e->size_arg < 0) { e->unknown++; return; }
    uint64_t n, factor = 1;
    if (profile_arg(e->size_arg, &n) ||
        (e->multiplier_arg >= 0 && profile_arg(e->multiplier_arg, &factor))) {
        p->error = 1; return;
    }
    n *= factor; /* product of two uint32_t values fits uint64_t */
    if (n > UINT32_MAX) { e->overflow++; return; }
    uint64_t span = (n + 4095) & ~UINT64_C(4095);
    if (UINT64_MAX - e->bytes < n || UINT64_MAX - e->projected_payload < span) {
        p->error = 1; return;
    }
    e->bytes += n;
    e->projected_payload += span;
    if (n > e->maximum) { e->maximum = n; }
    if (!n) { e->zero++; }
    else if (n < 4096) { e->under_page++; }
    else if (n == 4096) { e->at_page++; }
    else { e->over_page++; }
    if (n) {
        unsigned bin = 0;
        for (uint64_t v = n - 1; v; v >>= 1) { bin++; }
        e->bins[bin]++;
    }
}

static int profile_configure(const VirtualContext *ctx) {
    if (!virtual_callback_configured(ctx, profile_entry)) { return 0; }
    char path[4096];
    if (virtual_artifact_path(ctx, "plan.txt", path, sizeof(path))) { return -1; }
    FILE *in = fopen(path, "r");
    if (!in) { return -1; }
    int valid = fscanf(in, "%u", &profile.count) == 1 && profile.count <= PROFILE_MAX;
    for (unsigned i = 0; valid && i < profile.count; i++) {
        ProfileEntry *e = &profile.entries[i];
        valid = fscanf(in, "%d %d", &e->size_arg, &e->multiplier_arg) == 2 &&
                e->size_arg >= -1 && e->size_arg <= 3 &&
                e->multiplier_arg >= -1 && e->multiplier_arg <= 3;
    }
    fclose(in);
    if (!valid) { return -1; }
    profile.ctx = ctx;
    profile.active = 1;
    profile.start_ns = profile_now();
    virtual_register_exit(ctx, profile_write);
    return 0;
}

static int profile_init(const VirtualContext *ctx) {
    if (virtual_register_callback(ctx, "heap_profile_entry", profile_entry)) { return -1; }
    return virtual_register_post_device_init(ctx, profile_configure);
}
VIRTUAL_PLUGIN("heap_profile", profile_init);
