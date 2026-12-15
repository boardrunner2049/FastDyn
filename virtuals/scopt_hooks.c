/* Bind offline-compiled functions to the initialized FastDyn run. */
#include <dlfcn.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <glib.h>
#include <fastdyn/scopt_hooks.h>
#include "config.h"
#if ENABLE_LIBDEV
#include <mmio_opt.h>
#endif

typedef uint32_t (*FragmentFn)(uint64_t *);
typedef uint32_t (*ReadFn)(const uint8_t *);

typedef struct {
    FragmentFn run;
    const uint32_t *masks;
    unsigned mode;
    size_t bytes;
} Fragment;

typedef struct {
    uint64_t pc;
    uint64_t address;
    const void *state;
    unsigned size;
} ReadKey;

typedef struct {
    ReadKey key;
    ReadFn read;
    uint64_t *fast;
    uint64_t *fallback;
    const int *disabled;
} BoundRead;

static GHashTable *fragments;
static GHashTable *reads;
static bool closed;
static uint64_t next_id;
static void *catalog;
static void *(*get_cpu)(int);
static bool (*unwind_insn)(void *, uintptr_t, uint64_t *);

static bool bind_arm_recovery(void)
{
    if (unwind_insn) {
        return true;
    }
    const intptr_t *offsets = dlsym(catalog, "scopt_arm_recovery_offsets");
    const char *expected = dlsym(catalog, "scopt_arm_qemu_sha256");
    if (!offsets || !expected) {
        return false;
    }
    g_autoptr(GMappedFile) image = g_mapped_file_new("/proc/self/exe", FALSE, NULL);
    if (!image) {
        return false;
    }
    g_autofree char *digest = g_compute_checksum_for_data(G_CHECKSUM_SHA256,
            (const guchar *)g_mapped_file_get_contents(image), g_mapped_file_get_length(image));
    if (strcmp(expected, digest)) {
        return false;
    }
    uintptr_t base = (uintptr_t)dlsym(RTLD_DEFAULT, "qemu_plugin_get_registers");
    if (!base) {
        return false;
    }
    get_cpu = (void *(*)(int))(base + offsets[0]);
    unwind_insn = (bool (*)(void *, uintptr_t, uint64_t *))(base + offsets[1]);
    return true;
}

static void *bind_request(GString *request, const uint32_t **masks)
{
    const char *record = g_getenv("SCOPT_HOOK_REQUESTS");
    const char *path = g_getenv("SCOPT_HOOK_LIBRARY");
    g_autofree char *digest = g_compute_checksum_for_string(G_CHECKSUM_SHA256,
                                                             request->str, request->len);
    g_autofree char *symbol = g_strconcat("scopt_hook_", digest, NULL);
    if (record) {
        FILE *out = fopen(record, "a");
        if (!out) {
            g_error("Cannot write SCOPT hook requests to %s", record);
        }
        if (fprintf(out, "%s\n", request->str) < 0 || fclose(out)) {
            g_error("Failed writing SCOPT hook requests to %s", record);
        }
    }
    if (!path) {
        return NULL;
    }
    if (!catalog) {
        catalog = dlopen(path, RTLD_NOW | RTLD_LOCAL);
        if (!catalog) {
            g_error("Cannot load SCOPT hook catalog: %s", dlerror());
        }
    }
    if (masks) {
        g_autofree char *name = g_strconcat("scopt_masks_", digest, NULL);
        *masks = dlsym(catalog, name);
    }
    return dlsym(catalog, symbol);
}

void scopt_close_fragment_registration(void)
{
    closed = true;
}

bool scopt_bind_fragment(uint64_t pc, const FastDynCodeSpec *spec, const uint8_t *code,
                         size_t size, uint64_t *id)
{
    if (closed || !code || !spec || !size || size > FASTDYN_FRAGMENT_MAX_BYTES ||
        spec->isa != FASTDYN_GUEST_ISA_ARM || spec->instruction_order != FASTDYN_INSN_ORDER_LITTLE_ENDIAN ||
        (spec->mode != FASTDYN_CODE_MODE_THUMB && spec->mode != FASTDYN_CODE_MODE_A32) ||
        pc > UINT32_MAX || pc % (spec->mode == FASTDYN_CODE_MODE_THUMB ? 2 : 4)) {
        return false;
    }
    const char *mode = spec->mode == FASTDYN_CODE_MODE_THUMB ? "thumb" : "a32";
    g_autoptr(GString) request = g_string_new(NULL);
    g_string_append_printf(request, "{\"kind\":\"fragment\",\"mode\":\"%s\",\"code\":\"", mode);
    for (size_t i = 0; i < size; i++) {
        g_string_append_printf(request, "%02x", code[i]);
    }
    g_string_append(request, "\"}");
    Fragment f = { .mode = spec->mode, .bytes = size };
    f.run = bind_request(request, &f.masks);
    if (!f.run || !f.masks || !bind_arm_recovery() || !f.masks[2] || f.masks[2] > FASTDYN_FRAGMENT_MAX_INSNS ||
        (f.masks[0] | f.masks[1]) & ~UINT32_C(0x11fff)) {
        return false;
    }
    if (!fragments) {
        fragments = g_hash_table_new(g_direct_hash, g_direct_equal);
    }
    gpointer key = GSIZE_TO_POINTER((size_t)pc);
    GArray *site = g_hash_table_lookup(fragments, key);
    if (!site) {
        site = g_array_new(FALSE, FALSE, sizeof(Fragment));
        g_hash_table_insert(fragments, key, site);
    }
    unsigned count = f.masks[2];
    size_t bytes = size;
    for (guint i = 0; i < site->len; i++) {
        const Fragment *old = &g_array_index(site, Fragment, i);
        if (old->mode == f.mode) {
            count += old->masks[2];
            bytes += old->bytes;
        }
    }
    if (count > FASTDYN_FRAGMENT_MAX_INSNS || bytes > FASTDYN_FRAGMENT_MAX_BYTES) {
        return false;
    }
    g_array_append_val(site, f);
    if (id) {
        *id = ++next_id;
    }
    return true;
}

/* The FastDyn register ABI addresses the first vCPU. Validate the status
 * register type before applying a fragment to a translated ARM instruction. */
static void run_fragment(unsigned int vcpu, const Fragment *f, uintptr_t host_pc)
{
    uint64_t regs[17] = {0};
    static struct qemu_plugin_register *handles[17];
    static bool m_profile;
    static bool bound;
    if (vcpu != 0) {
        g_error("SCOPT register fragments require a single vCPU");
    }
    if (!bound) {
        g_autoptr(GArray) desc = qemu_plugin_get_registers();
        for (guint i = 0; i < desc->len; i++) {
            qemu_plugin_reg_descriptor d = g_array_index(desc, qemu_plugin_reg_descriptor, i);
            int index = GPOINTER_TO_INT(d.handle) - 1;
            if (index >= 0 && index <= 12) {
                handles[index] = d.handle;
            } else if (index == 25 && (!strcmp(d.name, "xpsr") || !strcmp(d.name, "cpsr"))) {
                handles[16] = d.handle;
                m_profile = !strcmp(d.name, "xpsr");
            }
        }
        bound = true;
    }
    g_autoptr(GByteArray) buf = g_byte_array_sized_new(4);
    for (int i = 16; i >= 0; i--) {
        if (i != 16 && !(f->masks[0] & (1u << i))) {
            continue;
        }
        g_byte_array_set_size(buf, 0);
        if (!handles[i] || qemu_plugin_read_register(handles[i], buf) != 4) {
            g_error("SCOPT fragment cannot read its ARM register layout");
        }
        uint32_t value;
        memcpy(&value, buf->data, sizeof(value));
        regs[i] = GUINT32_FROM_LE(value);
        if (i == 16) {
            bool thumb = regs[16] & (1u << (m_profile ? 24 : 5));
            if (thumb != (f->mode == FASTDYN_CODE_MODE_THUMB)) {
                return;
            }
            /* The recovery row carries the incoming IT state cleared in the live TB. */
            uint64_t data[3];
            if (!unwind_insn(get_cpu(vcpu), host_pc, data) || data[1]) {
                g_error("SCOPT fragment needs an ordinary ARM instruction outside IT/ECI state");
            }
            if ((regs[16] & 0x0600fc00u) || (!m_profile && (regs[16] & (1u << 9)))) {
                g_error("SCOPT fragment cannot execute in this ARM continuation or byte order");
            }
        }
    }
    f->run(regs);
    for (int i = 0; i <= 16; i++) {
        if (f->masks[1] & (1u << i)) {
            uint32_t value = GUINT32_TO_LE((uint32_t)regs[i]);
            qemu_plugin_set_register((uint8_t *)&value, i == 16 ? 25 : i);
        }
    }
}

static __attribute__((noinline)) void execute_site(unsigned int vcpu, void *site_pc)
{
    uintptr_t host_pc = (uintptr_t)__builtin_extract_return_addr(__builtin_return_address(0));
    /* Cached code carries only the guest address across processes. */
    GArray *site = fragments ? g_hash_table_lookup(fragments, site_pc) : NULL;
    for (guint i = 0; site && i < site->len; i++) {
        run_fragment(vcpu, &g_array_index(site, Fragment, i), host_pc);
    }
}

void scopt_fragment_callbacks(uint64_t pc, struct qemu_plugin_insn *insn)
{
    uint8_t opcode[2];
    GArray *site = g_hash_table_lookup(fragments, GSIZE_TO_POINTER((size_t)pc));
    for (guint i = 0; site && i < site->len; i++) {
        if (g_array_index(site, Fragment, i).mode == FASTDYN_CODE_MODE_THUMB &&
            qemu_plugin_insn_size(insn) == 2 &&
            (qemu_plugin_insn_data(insn, opcode, 2) != 2 ||
             (opcode[1] == 0xbf && (opcode[0] & 15)))) {
            g_error("SCOPT fragment needs a decoded Thumb instruction outside IT");
        }
    }
    qemu_plugin_register_vcpu_insn_exec_cb(insn, execute_site, QEMU_PLUGIN_CB_RW_REGS,
                                           GSIZE_TO_POINTER((size_t)pc));
}

static guint read_hash(gconstpointer ptr)
{
    const ReadKey *k = ptr;
    return g_int64_hash(&k->pc) ^ g_int64_hash(&k->address) ^ g_direct_hash(k->state) ^ k->size;
}

static gboolean same_read(gconstpointer a, gconstpointer b)
{
    const ReadKey *x = a, *y = b;
    return x->pc == y->pc && x->address == y->address && x->state == y->state && x->size == y->size;
}

#if ENABLE_LIBDEV
static bool scopt_mmio_read(const void *state, uint64_t pc, uint64_t address, unsigned size, uint64_t *value);
#endif

bool scopt_bind_mmio(const FastDynMmioReplacement *r, uint64_t *id)
{
    if (id) {
        *id = 0;
    }
    if (!r || !r->state || !r->expr || !r->expr_count || r->expr_count > FASTDYN_MMIO_MAX_EXPR_INSNS ||
        (r->transfer_size != 1 && r->transfer_size != 2 && r->transfer_size != 4) ||
        r->expected_address % r->transfer_size || r->guest_pc % 2 ||
        r->spec.isa != FASTDYN_GUEST_ISA_ARM || r->spec.mode != FASTDYN_CODE_MODE_THUMB ||
        r->spec.instruction_order != FASTDYN_INSN_ORDER_LITTLE_ENDIAN) {
        return false;
    }
    g_autoptr(GString) request = g_string_new(NULL);
    g_string_append_printf(request, "{\"kind\":\"mmio\",\"state_size\":%u,\"expr\":[", r->state_size);
    for (unsigned i = 0; i < r->expr_count; i++) {
        const FastDynMmioExprInsn *op = &r->expr[i];
        g_string_append_printf(request, "%s[%u,%u,%" PRIu64 "]", i ? "," : "",
                               op->opcode, op->state_offset, op->value);
    }
    g_string_append(request, "]}");
    ReadFn fn = bind_request(request, NULL);
    if (!fn) {
        return false;
    }
    if (!reads) {
        reads = g_hash_table_new_full(read_hash, same_read, NULL, g_free);
    }
    ReadKey key = {r->guest_pc, r->expected_address, r->state, r->transfer_size};
    if (g_hash_table_contains(reads, &key)) {
        return false;
    }
    BoundRead *b = g_new0(BoundRead, 1);
    *b = (BoundRead){key, fn, r->fast_count, r->fallback_count, r->disabled};
    g_hash_table_insert(reads, &b->key, b);
#if ENABLE_LIBDEV
    elder_set_mmio_read_hook(scopt_mmio_read);
#endif
    if (id) {
        *id = ++next_id;
    }
    return true;
}

#if ENABLE_LIBDEV
static bool scopt_mmio_read(const void *state, uint64_t pc, uint64_t address, unsigned size, uint64_t *value)
{
    if (reads) {
        ReadKey key = {pc, address, state, size};
        BoundRead *b = g_hash_table_lookup(reads, &key);
        if (b) {
            if (b->disabled && *b->disabled) {
                if (b->fallback) {
                    (*b->fallback)++;
                }
                return false;
            }
            *value = b->read(state) & (UINT32_MAX >> (32u - 8u * size));
            if (b->fast) {
                (*b->fast)++;
            }
            return true;
        }
    }
    return false;
}
#endif
