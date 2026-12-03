/**
 * @file core.c
 * @brief Core module for the dynamic analysis QEMU plugin.
 *
 * This file implements the core functionality of a dynamic analysis
 * plugin for QEMU. It is responsible for initializing the plugin,
 * handling CPU and memory events, and providing hooks for analysis
 * routines during emulation.
 *
 * The core module sets up the plugin environment, registers callbacks,
 * and maintains the internal state required to track and analyze
 * the execution of guest code.
 *
 * @note This module is tightly coupled with QEMU's plugin API and
 *       should be used only within the context of QEMU dynamic analysis.
 *
 * @date 2025-09-06
 */
int isdigit(int c);
#include <ctype.h>
#include <errno.h>
#include <inttypes.h>
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <stdio.h>
#include <glib.h>

#include <qemu/qemu-plugin.h>
#include <stdio.h>

#define FD_LOG_SUBSYSTEM "core"
#include <fastdyn/log.h>
#include <stdint.h>
#include <limits.h>
#include <stdlib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
#include <core.h>
#include "common.h"
#include <utils.h>
#include <device.h>
#include <config.h>
#if ENABLE_LIBPY
#include <python.h>
#endif

#include <virtuals.h>  // For lookup_callback function
#include <virtuals/virt_fuzz.h> // Coverage handling whether built with fuzzer or not
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include <stdatomic.h>

static _Atomic uint64_t g_icount = 0;
static GArray *g_register_descriptors;
static __thread GByteArray *g_register_value;

static const char * runtime;

static int coverage = 0;

AddressList addressLists[MAX_LISTS];
size_t listCount = 0;

twintrace_mode_t twintrace_mode = TT_OFF;
const char *twintrace_bin_path = NULL;
static char run_artifacts_root[PATH_MAX];
static char guest_target_name[32];
#define MAX_INSTRUCTION_FRAGMENTS 1024
#define FRAGMENT_PC_SLOTS (2 * MAX_INSTRUCTION_FRAGMENTS)
_Static_assert((FRAGMENT_PC_SLOTS & (FRAGMENT_PC_SLOTS - 1)) == 0,
               "fragment PC table size must be a power of two");

typedef struct {
    uint64_t pc;
    bool occupied;
} FragmentPc;

/* Fragment PCs are registered during initialization and queried by vCPUs. */
static FragmentPc instruction_fragment_pcs[FRAGMENT_PC_SLOTS];
static size_t instruction_fragment_count;

/**
 * @brief Parses a token string into a logger entry.
 *
 * This function takes a string of the form "address:reg" and parses
 * it into a `LoggerEntry` structure. The address is interpreted as
 * an unsigned integer (hex or decimal), and the register number is
 * parsed as a simple integer.
 *
 * @param token The input string to parse, expected in "address:reg" format.
 * @param entry Pointer to a `LoggerEntry` structure where the parsed
 *              address and register will be stored.
 *
 * @return `true` if parsing was successful, `false` if the input
 *         string does not contain a colon or is otherwise invalid.
 *
 * @note The function modifies the input string by inserting a null
 *       terminator at the colon position.
 */
bool parse_entry(const char* token, LoggerEntry* entry);
bool parse_entry(const char* token, LoggerEntry* entry) {
    char* colonPos = strchr(token, ':');
    if (!colonPos) return false;

    *colonPos = '\0';
    const char* addrPart = token;
    const char* regPart = colonPos + 1;

    // Parse address
    uintptr_t addr = (uintptr_t)strtoull(addrPart, NULL, 0);

    // Parse register (as a simple integer)
    int regNum = atoi(regPart);

    entry->address = addr;
    entry->reg = regNum;
    return true;
}

// Parse a single line into an AddressList
void parse_logger(const char* line);
void parse_logger(const char* line) {
    if (listCount >= MAX_LISTS) {
        FD_LOG_ERROR("too many logger lists (at most %d)", MAX_LISTS);
        return;
    }

    AddressList* list = &addressLists[listCount];
    list->count = 0;

    char* lineCopy = strdup(line);
    if (!lineCopy) {
        FD_LOG_ERROR("strdup: %s", strerror(errno));
        exit(EXIT_FAILURE);
    }

    char* token = strtok(lineCopy, ",\n\r");
    while (token != NULL && list->count < MAX_ENTRIES_PER_LIST) {
        while (*token == ' ' || *token == '\t') token++; // trim leading whitespace

        LoggerEntry entry;
        if (parse_entry(token, &entry)) {
            list->entries[list->count++] = entry;
        } else {
            FD_LOG_ERROR("invalid logger entry: %s", token);
        }

        token = strtok(NULL, ",\n\r");
    }

    free(lineCopy);
    listCount++;
}

// Load logger configuration file
void load_logger_config(const char* filename);
void load_logger_config(const char* filename) {
    FILE* file = fopen(filename, "r");
    if (!file) {
        FD_LOG_ERROR("cannot open %s: %s", filename, strerror(errno));
        exit(EXIT_FAILURE);
    }

    char buffer[LINE_BUFFER_SIZE];
    while (fgets(buffer, sizeof(buffer), file)) {
        parse_logger(buffer);
    }

    fclose(file);
}

// Check if address+register exists in any list
bool address_in_any_list(uintptr_t addr, int reg);
bool address_in_any_list(uintptr_t addr, int reg) {
    for (size_t i = 0; i < listCount; i++) {
        AddressList* list = &addressLists[i];
        for (size_t j = 0; j < list->count; j++) {
            if (list->entries[j].address == addr && list->entries[j].reg == reg) {
                return true;
            }
        }
    }
    return false;
}
#define RULE_PC_BUCKETS (2 * MAX_RULES)
_Static_assert((RULE_PC_BUCKETS & (RULE_PC_BUCKETS - 1)) == 0,
               "virtual rule table size must be a power of two");

/* Append-only buckets preserve first-registered rule precedence and let
 * fragment validation inspect every rule at a PC, including duplicates. */
static rule_t rules[MAX_RULES];
static size_t rules_count;
static _Atomic unsigned rule_heads[RULE_PC_BUCKETS];
static _Atomic unsigned rule_next[MAX_RULES];
static unsigned rule_tails[RULE_PC_BUCKETS];
static GMutex rule_registration_lock;
static atomic_bool have_rules;

bool find_rule_by_address(unsigned long long addr, rule_t **out_rule);

static unsigned pc_hash(uint64_t pc)
{
    uint64_t mixed = (pc ^ (pc >> 33)) * UINT64_C(0x9e3779b97f4a7c15);
    return mixed ^ (mixed >> 32);
}

static FragmentPc *instruction_fragment_slot(uint64_t pc)
{
    unsigned slot = pc_hash(pc) & (FRAGMENT_PC_SLOTS - 1);
    while (instruction_fragment_pcs[slot].occupied &&
           instruction_fragment_pcs[slot].pc != pc) {
        slot = (slot + 1) & (FRAGMENT_PC_SLOTS - 1);
    }
    return &instruction_fragment_pcs[slot];
}

static unsigned rule_first(uint64_t pc)
{
    unsigned bucket = pc_hash(pc) & (RULE_PC_BUCKETS - 1);
    return atomic_load_explicit(&rule_heads[bucket], memory_order_acquire);
}

static unsigned rule_following(unsigned index)
{
    return atomic_load_explicit(&rule_next[index - 1], memory_order_acquire);
}

/* A PC maps to its first modifier. Entries at the same PC are linked in
 * registration order, and their addresses stay valid for translated code. */
#define UPDATE_PC_SLOTS (2 * MAX_ENTRIES)
_Static_assert((UPDATE_PC_SLOTS & (UPDATE_PC_SLOTS - 1)) == 0,
               "modifier table size must be a power of two");

static UpdateEntry update_entries[MAX_ENTRIES];
static size_t update_entry_count;
static _Atomic unsigned update_pc_heads[UPDATE_PC_SLOTS];
static _Atomic unsigned update_next[MAX_ENTRIES];
static unsigned update_pc_tails[UPDATE_PC_SLOTS];
static GMutex update_registration_lock;
static atomic_bool have_updates;

static unsigned update_pc_slot(uint64_t pc)
{
    unsigned slot = pc_hash(pc) & (UPDATE_PC_SLOTS - 1);

    for (;;) {
        unsigned head = atomic_load_explicit(&update_pc_heads[slot],
                                             memory_order_acquire);
        if (head == 0 || update_entries[head - 1].update_point == pc) {
            return slot;
        }
        slot = (slot + 1) & (UPDATE_PC_SLOTS - 1);
    }
}

static bool register_update(const UpdateEntry *entry)
{
    g_mutex_lock(&update_registration_lock);
    if (update_entry_count == MAX_ENTRIES) {
        g_mutex_unlock(&update_registration_lock);
        return false;
    }

    unsigned slot = update_pc_slot(entry->update_point);
    unsigned previous = update_pc_tails[slot];
    update_entries[update_entry_count] = *entry;
    unsigned index = ++update_entry_count;
    _Atomic unsigned *link = previous ? &update_next[previous - 1]
                                      : &update_pc_heads[slot];
    atomic_store_explicit(link, index, memory_order_release);
    update_pc_tails[slot] = index;
    if (index == 1) {
        atomic_store_explicit(&have_updates, true, memory_order_release);
    }
    g_mutex_unlock(&update_registration_lock);
    return true;
}



static int parse_update_line(const char *line, UpdateEntry *entry);
int parse_update_line(const char *line, UpdateEntry *entry) {
    char buf[128];
    char *token;
    char *endptr;

    entry->enabled = NULL;

    strncpy(buf, line, sizeof(buf));
    buf[sizeof(buf) - 1] = '\0'; // Ensure null termination

    // First token: update_point
    token = strtok(buf, " \t");
    if (!token) return -1;
    entry->update_point = strtoul(token, &endptr, 0);
    if (*endptr != '\0') return -1;

    // Second token: target (rX, [rX] or 0xADDRESS)
	token = strtok(NULL, " \t");
    if (!token) return -1;
    /*
     * Architectural TCG Register Slot Mapping Conventions:
     * - "rip" : Slot 16 (QEMU x86_64 TCG cpu_eip target)
     * - "rsp" : Slot 4  (QEMU x86_64 TCG RSP target)
     * - "pc"  : Slot 15 (QEMU ARM 32-bit TCG R15/PC target)
     * - "sp"  : Slot 13 (QEMU ARM 32-bit TCG R13/SP target)
     * - "rX"  : Slot X  (Numeric register index)
     */
	if (strcasecmp(token, "rip") == 0) {
        entry->type = TARGET_REGISTER;
        entry->target.reg_num = 16; // x86 RIP slot in TCG
	} else if (strcasecmp(token, "rsp") == 0) {
        entry->type = TARGET_REGISTER;
        entry->target.reg_num = 4; // x86 RSP slot in TCG
	} else if (strcasecmp(token, "riscv_pc") == 0 || strcasecmp(token, "pc32") == 0) {
        entry->type = TARGET_REGISTER;
        entry->target.reg_num = 32; // RISC-V PC slot in TCG
	} else if (strcasecmp(token, "pc") == 0) {
        entry->type = TARGET_REGISTER;
        entry->target.reg_num = 32; // Default PC slot to 32 for RISC-V / 15 for ARM
	} else if (strcasecmp(token, "sp") == 0) {
        entry->type = TARGET_REGISTER;
        entry->target.reg_num = 13; // ARM SP slot in TCG
	} else if (token[0] == 'x' || token[0] == 'r') {
        entry->type = TARGET_REGISTER;
        entry->target.reg_num = strtoul(token + 1, &endptr, 0);
        if (*endptr != '\0') return -1;
	} else if (token[0] == '[' && token[strlen(token) - 1] == ']') {
    // Target is [rX] or [xX] dereference
    token[strlen(token) - 1] = '\0'; // Remove trailing ']'
    if (token[1] != 'r' && token[1] != 'x') {
        FD_LOG_ERROR("invalid target dereference syntax: %s", token);
        return -1;
    }
    entry->type = TARGET_DEREF;
    entry->target.reg_num = strtoul(token + 2, &endptr, 0); // skip [r or [x
    if (*endptr != '\0') return -1;
	} else if (strncmp(token, "0x", 2) == 0) {
    entry->type = TARGET_MEMORY;
    entry->target.addr = strtoul(token, &endptr, 0);
    if (*endptr != '\0') return -1;
	} else {
    FD_LOG_ERROR("invalid target: %s", token);
    return -1;
	}


    // Third token: value (immediate, register, or dereference), optional assignment operator (<- = := ->)
    token = strtok(NULL, " \t");
    if (!token) return -1;

    if (strcmp(token, "<-") == 0 || strcmp(token, "=") == 0 ||
        strcmp(token, ":=") == 0 || strcmp(token, "->") == 0) {
        token = strtok(NULL, " \t");
        if (!token) return -1;
    }

    if (strcasecmp(token, "rip") == 0) {
        entry->value_type = VALUE_REGISTER;
        entry->value.reg_num = 16;
    } else if (strcasecmp(token, "rsp") == 0) {
        entry->value_type = VALUE_REGISTER;
        entry->value.reg_num = 4;
    } else if (strcasecmp(token, "riscv_pc") == 0 || strcasecmp(token, "pc32") == 0) {
        entry->value_type = VALUE_REGISTER;
        entry->value.reg_num = 32;
    } else if (strcasecmp(token, "pc") == 0) {
        entry->value_type = VALUE_REGISTER;
        entry->value.reg_num = 32;
    } else if (strcasecmp(token, "sp") == 0) {
        entry->value_type = VALUE_REGISTER;
        entry->value.reg_num = 13;
    } else if (token[0] == 'x' || token[0] == 'r') {
        // Source is a register value
        entry->value_type = VALUE_REGISTER;
        entry->value.reg_num = strtoul(token + 1, &endptr, 0);
        if (*endptr != '\0') return -1;
    } else if (token[0] == '[' && token[strlen(token) - 1] == ']') {
        // Source is [rX] or [xX] dereference
        token[strlen(token) - 1] = '\0'; // strip trailing ']'
        if (token[1] != 'r' && token[1] != 'x') {
            FD_LOG_ERROR("invalid dereference syntax: %s", token);
            return -1;
        }
        entry->value_type = VALUE_DEREF;
        entry->value.reg_num = strtoul(token + 2, &endptr, 0); // skip [r or [x
        if (*endptr != '\0') return -1;
    } else {
        // Must be an immediate
        entry->value_type = VALUE_IMMEDIATE;
        entry->value.imm = strtoul(token, &endptr, 0);
        if (*endptr != '\0') return -1;
    }

    return 0;
}

// Function to load all updates from a file into the global array
int load_update_entries(const char *filename);
int load_update_entries(const char *filename) {
    FILE *f = fopen(filename, "r");
    if (!f) {
        FD_LOG_ERROR("cannot open %s: %s", filename, strerror(errno));
        return 0;
    }

    char line[MAX_LINE_LEN];
    while (fgets(line, sizeof(line), f)) {
        // Strip newline
        line[strcspn(line, "\r\n")] = 0;
        if (line[0] == '\0' || line[0] == '#') continue;

        UpdateEntry entry = {0};
        if (parse_update_line(line, &entry) != 0) {
            FD_LOG_ERROR("cannot parse line: %s", line);
        } else if (!register_update(&entry)) {
            FD_LOG_ERROR("too many update entries (at most %d)", MAX_ENTRIES);
            fclose(f);
            return 0;
        }
    }

    fclose(f);
    return 1;
}

#define MAX_TUPLES 1000



static AddressTuple address_tuples[MAX_TUPLES];
static size_t num_tuples = 0;

/* Prototypes */
AddressTuple * is_target_address(uintptr_t addr);
void print_tuples(AddressTuple *tuples, size_t count);
size_t read_tuples_from_file(const char *filename, AddressTuple *tuples, size_t max_tuples);

AddressTuple * is_target_address(uintptr_t addr) {
    for (size_t i = 0; i < num_tuples; ++i) {
        if (address_tuples[i].target == addr) {
            return &address_tuples[i];
        }
    }
    return NULL;
}

size_t read_tuples_from_file(const char *filename, AddressTuple *tuples, size_t max_tuples) {
    FILE *f = fopen(filename, "r");
    if (!f) {
        FD_LOG_ERROR("cannot open %s: %s", filename, strerror(errno));
        exit(1);
    }

    size_t count = 0;
    while (count < max_tuples &&
           fscanf(f, "%lx %lx", &tuples[count].anchor, &tuples[count].target) == 2) {
        count++;
    }

    fclose(f);
    return count;
}

void print_tuples(AddressTuple *tuples, size_t count) {
    for (size_t i = 0; i < count; ++i) {
        FD_LOG_DEBUG("tuple %zu: %p -> %p", i,
               (void *)tuples[i].anchor,
               (void *)tuples[i].target);
    }
}
/* You can use these functions like this

int main() {
    AddressTuple tuples[MAX_TUPLES];

    size_t count = read_tuples_from_file("addrs.txt", tuples, MAX_TUPLES);
    print_tuples(tuples, count);

    return 0;
}

*/


QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;

/* Older FastDyn QEMU builds accept the original register and redirect flags. */
extern unsigned int qemu_plugin_fastdyn_callback_effects(void) __attribute__((weak));
static unsigned int observer_effect;

int counter;

#define HOOK_POINT	(0x106d6)
#define ANCHOR		(0x106cc)


uint32_t qemu_get_register(int reg);
uint32_t qemu_get_register(int reg)
{
	int offset = 0;
	int oreg = reg;

	if (reg >= ARM_V7M_S0)
		oreg = 17 + ((reg - ARM_V7M_S0) / 2);

	if ((reg >= ARM_V7M_S0) && ((reg - ARM_V7M_S0)  %2)) {
			//S1...
			offset = 4;
	}

    if (!g_register_descriptors) {
            g_register_descriptors = qemu_plugin_get_registers();
    }
#ifdef FASTDYN_FAST_REGISTER_READS
    GByteArray *value = g_register_value;
    if (!value) {
        value = g_byte_array_sized_new(8);
        g_register_value = value;
    }
    if (g_register_descriptors) {
        qemu_plugin_reg_descriptor *descriptor = &g_array_index(
            g_register_descriptors, qemu_plugin_reg_descriptor, oreg);
        g_byte_array_set_size(value, 0);
        int count = qemu_plugin_read_register(descriptor->handle, value);
        g_assert(count > offset + 3);
    }
    uint32_t word;
    memcpy(&word, value->data + offset, sizeof(word));
    return GUINT32_FROM_LE(word);
#else
    if (!g_register_value) {
            g_register_value = g_byte_array_sized_new(8);
    }

    if (g_register_descriptors) {
            qemu_plugin_reg_descriptor *rd = &g_array_index(
                g_register_descriptors, qemu_plugin_reg_descriptor, oreg);
            g_byte_array_set_size(g_register_value, 0);
            int count = qemu_plugin_read_register(rd->handle, g_register_value);
            g_assert(count > offset + 3);
    }

    uint32_t return_data = g_register_value->data[offset + 0];
    return_data = (((uint32_t) (g_register_value->data[offset + 1])) << 8)  | return_data;
    return_data = (((uint32_t) (g_register_value->data[offset + 2])) << 16) | return_data;
    return_data = (((uint32_t) (g_register_value->data[offset + 3])) << 24) | return_data;
    return return_data;
#endif
}

static struct qemu_plugin_register *g_pc_reg_handle = NULL;
static struct qemu_plugin_register *g_sp_reg_handle = NULL;

static void core_init_reg_handles(void)
{
    if (!g_register_descriptors) {
        g_register_descriptors = qemu_plugin_get_registers();
    }
    if (!g_register_descriptors) {
        return;
    }
    for (guint i = 0; i < g_register_descriptors->len; i++) {
        qemu_plugin_reg_descriptor *rd = &g_array_index(g_register_descriptors, qemu_plugin_reg_descriptor, i);
        if (rd->name) {
            if (!g_pc_reg_handle && (g_ascii_strcasecmp(rd->name, "rip") == 0 ||
                                     g_ascii_strcasecmp(rd->name, "pc") == 0 ||
                                     g_ascii_strcasecmp(rd->name, "r15") == 0)) {
                g_pc_reg_handle = rd->handle;
            }
            if (!g_sp_reg_handle && (g_ascii_strcasecmp(rd->name, "rsp") == 0 ||
                                     g_ascii_strcasecmp(rd->name, "sp") == 0 ||
                                     g_ascii_strcasecmp(rd->name, "r13") == 0)) {
                g_sp_reg_handle = rd->handle;
            }
        }
    }
}

uint64_t core_get_pc(void) {
    if (!g_pc_reg_handle) {
        core_init_reg_handles();
    }
    if (g_pc_reg_handle) {
        GByteArray *buf = g_byte_array_sized_new(8);
        if (qemu_plugin_read_register(g_pc_reg_handle, buf) > 0) {
            uint64_t val = 0;
            memcpy(&val, buf->data, MIN(buf->len, sizeof(val)));
            g_byte_array_free(buf, TRUE);
            return val;
        }
        g_byte_array_free(buf, TRUE);
    }
    return qemu_get_register(ARM_V7M_PC);
}

uint64_t core_get_sp(void) {
    if (!g_sp_reg_handle) {
        core_init_reg_handles();
    }
    if (g_sp_reg_handle) {
        GByteArray *buf = g_byte_array_sized_new(8);
        if (qemu_plugin_read_register(g_sp_reg_handle, buf) > 0) {
            uint64_t val = 0;
            memcpy(&val, buf->data, MIN(buf->len, sizeof(val)));
            g_byte_array_free(buf, TRUE);
            return val;
        }
        g_byte_array_free(buf, TRUE);
    }
    return qemu_get_register(ARM_V7M_SP);
}

uint64_t core_get_icount(void) {
    return atomic_load_explicit(&g_icount, memory_order_relaxed);
}

// Called from your QEMU/plugin TB callback:
void core_icount_add(uint32_t n_insns) {
    atomic_fetch_add_explicit(&g_icount, (uint64_t)n_insns, memory_order_relaxed);
}


void qemu_set_register(uint32_t value, int reg);
void qemu_set_register(uint32_t value, int reg) {
	if ((reg >= ARM_V7M_S0)) {
			DoubleConverter dc;
			dc.i[((reg - ARM_V7M_S0)  %2)] = value;
			dc.i[(((reg - ARM_V7M_S0)  %2) + 1) %2] = 0;
			reg = ARM_V7M_S0 + ((reg - ARM_V7M_S0) / 2);
			qemu_plugin_set_register((uint8_t *)&dc, reg);
    } else {
			qemu_plugin_set_register((uint8_t *)&value, reg);
	}
}

// cb_registry_len moved to virtuals.c



#include <stdio.h>
#include <stdlib.h>

#define MAX_IRQ_HOOKS 32

typedef void (*irq_cb_t)(int);

static irq_cb_t g_irq_entry_hooks[MAX_IRQ_HOOKS];
static irq_cb_t g_irq_exit_hooks[MAX_IRQ_HOOKS];
static size_t g_irq_hook_count = 0;

static void core_irq_entry_dispatch(int irq)
{
    for (size_t i = 0; i < g_irq_hook_count; i++) {
        if (g_irq_entry_hooks[i]) {
            g_irq_entry_hooks[i](irq);
        }
    }
}

static void core_irq_exit_dispatch(int irq)
{
    for (size_t i = 0; i < g_irq_hook_count; i++) {
        if (g_irq_exit_hooks[i]) {
            g_irq_exit_hooks[i](irq);
        }
    }
}

/* Public registration API */
void core_register_irq_hook(void (*cb)(int), void (*cb_end)(int))
{
    if (g_irq_hook_count >= MAX_IRQ_HOOKS)
        return;  // Or assert if you prefer

    g_irq_entry_hooks[g_irq_hook_count] = (irq_cb_t)cb;
    g_irq_exit_hooks[g_irq_hook_count]  = (irq_cb_t)cb_end;
    g_irq_hook_count++;

    /* Ensure QEMU only ever sees our dispatcher */
    static int registered = 0;
    if (!registered) {
        qemu_plugin_register_irq_hook(core_irq_entry_dispatch,
                                      core_irq_exit_dispatch);
        registered = 1;
    }
}

#define MAX_TB_TRANS_HOOKS 32

static core_tb_trans_hook_t g_tb_trans_hooks[MAX_TB_TRANS_HOOKS];
static size_t g_tb_trans_hook_count = 0;

static void core_tb_trans_dispatch(qemu_plugin_id_t id, struct qemu_plugin_tb *tb)
{
    for (size_t i = 0; i < g_tb_trans_hook_count; i++) {
        if (g_tb_trans_hooks[i]) {
            g_tb_trans_hooks[i](id, tb);
        }
    }
}

void core_register_tb_trans_hook(core_tb_trans_hook_t cb)
{
    if (!cb || g_tb_trans_hook_count >= MAX_TB_TRANS_HOOKS) {
        return;
    }

    g_tb_trans_hooks[g_tb_trans_hook_count] = cb;
    g_tb_trans_hook_count++;
}


/* Retrieve at most max_matches entries for a PC, in registration order. */
static size_t find_updates_for_address(uint64_t address, UpdateEntry **matches,
                                       size_t max_matches)
{
    unsigned slot = update_pc_slot(address);
    unsigned index = atomic_load_explicit(&update_pc_heads[slot],
                                          memory_order_acquire);
    size_t count = 0;

    /* A different PC can claim an empty slot after the lookup probes it. */
    if (index != 0 && update_entries[index - 1].update_point == address) {
        while (index != 0 && count < max_matches) {
            matches[count++] = &update_entries[index - 1];
            index = atomic_load_explicit(&update_next[index - 1],
                                         memory_order_acquire);
        }
    }
    return count;
}

int inline_ins = 0;
#define MAX_MATCHES 10




// Find an address in any list and return both the list and entry pointers
LookupResult lookup_addr(uintptr_t addr);
LookupResult lookup_addr(uintptr_t addr) {
    LookupResult result = {0};

    for (size_t i = 0; i < listCount; i++) {
        AddressList* list = &addressLists[i];
        for (size_t j = 0; j < list->count; j++) {
            if (list->entries[j].address == addr) {
                result.list = list;
                result.entry = &list->entries[j];
                return result; // First match returned
            }
        }
    }

    // Not found
    result.list = NULL;
    result.entry = NULL;
    return result;
}

#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <ctype.h>

#define MAX_DEV_NAME 64

typedef enum {
    ACCESS_READ,
    ACCESS_WRITE
} access_type_t;

typedef struct {
    uint64_t        pc;
    access_type_t  type;
    char            dev[MAX_DEV_NAME];
    uint64_t        offset;
	uint64_t        reg;
} access_t;

#if 0
static const char *rw_str(access_type_t t)
{
    return (t == ACCESS_READ) ? "R" : "W";
}
#endif

static size_t count;
static access_t *accesses;
static int parse_access_type(const char *s, access_type_t *out)
{
    if (!s || !*s)
        return -1;

    if (strcasecmp(s, "R") == 0 || strcasecmp(s, "READ") == 0) {
        *out = ACCESS_READ;
        return 0;
    }

    if (strcasecmp(s, "W") == 0 || strcasecmp(s, "WRITE") == 0) {
        *out = ACCESS_WRITE;
        return 0;
    }

    return -1;
}

static int parse_line(const char *line, access_t *out)
{
    char dev[MAX_DEV_NAME];
    char rw[16];
    unsigned long long pc, off, reg;

    /* Skip comments / empty lines */
    if (line[0] == '#' || line[0] == '\n')
        return 0;

    /*
     * Accepted formats:
     *   0x800123 R gpioa 0x1
     *   0x800123 READ gpioa 0x1
     */
    int n = sscanf(line, "%llx %15s %63s %llx %llx",
                   &pc, rw, dev, &off, &reg);
    if (n != 5)
        return -1;

    access_type_t type;
    if (parse_access_type(rw, &type) != 0)
        return -1;

    out->pc     = pc;
    out->type   = type;
    out->offset = off;
	out->reg    = reg;
    strncpy(out->dev, dev, MAX_DEV_NAME);
    out->dev[MAX_DEV_NAME - 1] = '\0';

    return 1;
}

static int arg_is_disabled(const char *s) {
    if (!s || !*s) return 1;
    return (strcasecmp(s, "none") == 0 ||
            strcasecmp(s, "null") == 0 ||
            strcasecmp(s, "false") == 0 ||
            strcmp(s, "0") == 0);
}

access_t *parse_access_file(const char *path, size_t *count)
{
    FILE *f = fopen(path, "r");
    if (!f) {
        FD_LOG_ERROR("cannot open %s: %s", path, strerror(errno));
        return NULL;
    }

    size_t cap = 128, n = 0;
    access_t *list = malloc(cap * sizeof(*list));
    if (!list) {
        fclose(f);
        return NULL;
    }

    char line[256];
    while (fgets(line, sizeof(line), f)) {
        access_t a;
        int r = parse_line(line, &a);
        if (r <= 0)
            continue;

        if (n == cap) {
            cap *= 2;
            access_t *tmp = realloc(list, cap * sizeof(*list));
            if (!tmp) {
                free(list);
                fclose(f);
                return NULL;
            }
            list = tmp;
        }

        list[n++] = a;
    }

    fclose(f);
    *count = n;
    return list;
}

static const access_t *find_access_by_pc(const access_t *list,
                                  size_t count,
                                  uint64_t pc)
{
    for (size_t i = 0; i < count; i++) {
        if (list[i].pc == pc)
            return &list[i];
    }
    return NULL;
}



static int init = 0;
AddressList core_cc_list;
LoggerEntry core_cc_entry;
LookupResult core_cc_ret;
char gpio_memory[0x400];
static uint16_t tracer_consumed_index = 0;

static void tb_exec_cb(unsigned int cpu_index, void *udata)
{
    (void)cpu_index;
    uint32_t n = (uint32_t)(uintptr_t)udata;
    core_icount_add(n);
}

static void vcpu_tb_trans(qemu_plugin_id_t id, struct qemu_plugin_tb *tb)
{
	if (runtime && !init) {
			qemu_plugin_load_elf((char *)runtime);
			init = 1;
	}
    size_t n = qemu_plugin_tb_n_insns(tb);
    size_t i;
	UpdateEntry *matches[MAX_MATCHES];

    core_tb_trans_dispatch(id, tb);

    /* TB hooks can register rules or modifiers for the block being translated. */
    bool check_rules = atomic_load_explicit(&have_rules, memory_order_acquire);
    bool check_updates = atomic_load_explicit(&have_updates, memory_order_acquire);

    if (twintrace_mode != TT_OFF) {
        qemu_plugin_register_vcpu_tb_exec_cb(
            tb, tb_exec_cb,
            QEMU_PLUGIN_CB_NO_REGS,
            (void *)(uintptr_t)n
        );
    }

	FD_LOG_TRACE("virtual clock: %llu", (unsigned long long)qemu_plugin_get_virtual_timer());

    for (i = 0; i < n; i++) {
        struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
        uint64_t insn_pc = qemu_plugin_insn_vaddr(insn);
        if (instruction_fragment_count &&
            instruction_fragment_slot(insn_pc)->occupied) {
            UpdateEntry *conflict_updates[MAX_MATCHES];
            size_t conflict_count = check_updates ? find_updates_for_address(
                insn_pc, conflict_updates, MAX_MATCHES) : 0;
            int pc_reg = !strcmp(guest_target_name, "arm") ? 15 :
                         !strcmp(guest_target_name, "x86_64") ||
                         !strcmp(guest_target_name, "i386") ? 16 : 32;

            for (unsigned index = check_rules ? rule_first(insn_pc) : 0;
                 index != 0; index = rule_following(index)) {
                rule_t *candidate = &rules[index - 1];
                if (candidate->address == insn_pc &&
                    !virtual_callback_is_observer(candidate->func)) {
                    FD_LOG_ERROR("instruction fragment at 0x%llx conflicts with an unclassified or state-changing virtual callback",
                                 (unsigned long long)insn_pc);
                    utils_die("instruction fragment callback conflict");
                }
            }
            for (size_t conflict_index = 0;
                 conflict_index < conflict_count; conflict_index++) {
                UpdateEntry *entry = conflict_updates[conflict_index];
                if ((entry->type == TARGET_REGISTER ||
                     entry->type == TARGET_DEREF) &&
                    entry->target.reg_num == pc_reg) {
                    FD_LOG_ERROR("instruction fragment at 0x%llx conflicts with a program-counter modifier",
                                 (unsigned long long)insn_pc);
                    utils_die("instruction fragment modifier conflict");
                }
            }
            if (num_tuples && is_target_address(insn_pc)) {
                FD_LOG_ERROR("instruction fragment at 0x%llx conflicts with a detour",
                             (unsigned long long)insn_pc);
                utils_die("instruction fragment detour conflict");
            }
        }

		//TODO: THis will bite us one day!!
		if (insn_pc == 0x20800050) {
				//Magic instruction
				qemu_plugin_u64 entry_tmp;
                // In TCG frontend it is already set, if you want to modify it you will have to
                // change CPSR.
                entry_tmp.data = NULL;
				qemu_plugin_register_vcpu_insn_exec_inline_per_vcpu(insn, QEMU_PLUGIN_INLINE_UPDATE_REG, entry_tmp, -1);
				return;
		}


		//Highest priority: Logger
        if (coverage) {
            if (i == 0) {
#if DEBUG
                    FD_LOG_TRACE("instrumenting 0x%lx with %ld instructions", insn_pc, n);
                    for (int iter = 0; iter <n; iter++) {
                            FD_LOG_TRACE("  0x%lx", qemu_plugin_insn_vaddr(qemu_plugin_tb_get_insn(tb, iter)));
                    }
#endif
                    fuzz_bbl_observe((uint32_t)insn_pc, (uint32_t)n);

                    qemu_plugin_u64 entry_tmp = {0};
                    entry_tmp.offset = (size_t)&core_cc_ret.list->log_buf;
                    entry_tmp.data = (void *)&tracer_consumed_index;

                    //LOG PC
                    qemu_plugin_register_vcpu_insn_exec_inline_per_vcpu(insn, QEMU_PLUGIN_INLINE_LOG_REG, entry_tmp, core_cc_ret.entry->reg);
            }
        }
		LookupResult ret = listCount ? lookup_addr(insn_pc) : (LookupResult){0};
		if (ret.list) {
			qemu_plugin_u64 entry_tmp = {0};
			if (!ret.list->log_buf.buffer) {
					ret.list->log_buf.buffer = malloc(UINT16_MAX + 1);
			}
			entry_tmp.offset = (size_t)&ret.list->log_buf;
			entry_tmp.data = NULL;
			qemu_plugin_register_vcpu_insn_exec_inline_per_vcpu(insn, QEMU_PLUGIN_INLINE_LOG_REG, entry_tmp, ret.entry->reg);
		}


		//Second Highest prioirity is Virtual instructions
		rule_t  *rule;
        if (check_rules && find_rule_by_address(insn_pc, &rule)) {
            /* The star requests a dispatcher exit after the callback. An
             * observer may read guest registers and cannot update the TB key. */
            enum qemu_plugin_cb_flags flags = QEMU_PLUGIN_CB_RW_REGS;
            if (rule->args[0] == '*') {
                flags |= QEMU_PLUGIN_CB_RW_CFI;
            } else if (virtual_callback_is_observer(rule->func)) {
                flags = QEMU_PLUGIN_CB_R_REGS | observer_effect;
            }
            qemu_plugin_register_vcpu_insn_exec_cb(insn, rule->func, flags, rule->args);
        }

		//2.5 Inline IO
		const access_t *a = count ? find_access_by_pc(accesses, count, insn_pc) : NULL;
		if (a) {
			qemu_plugin_u64 entry_tmp;
			// TODO: Get Device Memory
			entry_tmp.offset = (size_t)&gpio_memory[a->offset];
			if (a->type == ACCESS_WRITE) {
		        //STORE IO or LOAD IO Based on the address
		        qemu_plugin_register_vcpu_insn_exec_inline_per_vcpu(insn, QEMU_PLUGIN_INLINE_STORE_IO, entry_tmp, a->reg);
			} else {
				//STORE IO or LOAD IO Based on the address
                qemu_plugin_register_vcpu_insn_exec_inline_per_vcpu(insn, QEMU_PLUGIN_INLINE_LOAD_IO, entry_tmp, a->reg);
			}
		}


		//Third priority: Modifier
		//void * handle= qemu_plugin_register_vcpu_insn_exec_inline_per_vcpu(insn,  QEMU_PLUGIN_CB_GEN_LABEL, NULL, 0);
		size_t match_count = check_updates ?
            find_updates_for_address(insn_pc, matches, MAX_MATCHES) : 0;
		if (match_count > 0) {
		for (size_t match_idx = 0; match_idx < match_count; ++match_idx) {
			UpdateEntry *e = matches[match_idx];

			FD_LOG_TRACE("update point: 0x%lx", e->update_point);
	        if (e->type == TARGET_REGISTER || e->type == TARGET_DEREF) {
    	        FD_LOG_TRACE("  target: r%d", e->target.reg_num);
				qemu_plugin_u64 entry;
                // In TCG frontend it is already set, if you want to modify it you will have to
                // change CPSR.
                entry.offset = (size_t)(e->value.imm);
				entry.data = (void *)e;
				if (e->type == TARGET_REGISTER &&
				    e->value_type == VALUE_IMMEDIATE &&
				    e->enabled == NULL &&
				    (!num_tuples || !is_target_address(insn_pc))) {
					qemu_plugin_register_vcpu_insn_exec_inline_per_vcpu(
						insn, QEMU_PLUGIN_INLINE_CONST_REG, entry,
						e->target.reg_num);
				} else {
					qemu_plugin_register_vcpu_insn_exec_inline_per_vcpu(
						insn, QEMU_PLUGIN_INLINE_UPDATE_REG, entry,
						e->target.reg_num);
				}
	        } else if (e->type == TARGET_MEMORY) {
                unsigned long addr = e->target.addr;
                if (addr > 0x40000000) // This covers standard ARMv7-M / ARMv8-M memory map
                {
                    FD_LOG_WARN("requested memory access at 0x%lx does not belong to code or RAM sections", addr);
                    continue;
                }
                else
                {
                    qemu_plugin_u64 entry;
                    // In TCG frontend it is already set, if you want to modify it you will have to
                    // change CPSR.
                    entry.offset = (size_t)(e->value.imm);
                    qemu_plugin_register_vcpu_insn_exec_inline_per_vcpu(insn, QEMU_PLUGIN_INLINE_UPDATE_MEM, entry, e->target.addr);
                    FD_LOG_TRACE("  target: 0x%lx", e->target.addr);
                }
       		}

    	}
		}

		//Lowest priority is detour
		AddressTuple *tuple = num_tuples ? is_target_address(insn_pc) : NULL;
        if (tuple) {
                qemu_plugin_u64 entry;
                // In TCG frontend it is already set, if you want to modify it you will have to
                // change CPSR.
                entry.offset = (tuple->anchor & ~(0x1));
                qemu_plugin_register_vcpu_insn_exec_inline_per_vcpu(insn, QEMU_PLUGIN_INLINE_UPDATE_REG, entry, 15);
        }
    }
}

/*
 * A restored SuperCache TB already contains the host instrumentation emitted
 * by its original translation.  Replaying vcpu_tb_trans() is needed only when
 * the callback has live, translation-time work for this exact guest span.
 *
 * Keep this predicate deliberately mechanical and fail closed.  The tables it
 * reads are append-only after plugin setup (rules and updates publish their
 * counts/heads before translated execution starts).  A true result therefore
 * means that vcpu_tb_trans() would only enumerate the instructions: it would
 * neither register a callback nor invoke a translation hook.  QEMU still
 * performs its executable-page probes when it omits the replay.
 */
static bool vcpu_tb_restore_omittable(uint64_t pc, uint32_t guest_size)
{
    uint64_t end = pc + guest_size;

    if (!guest_size || end < pc || (runtime && !init) ||
        g_tb_trans_hook_count || coverage || twintrace_mode != TT_OFF) {
        return false;
    }

#define IN_RESTORED_SPAN(address) \
    ((uint64_t)(address) >= pc && (uint64_t)(address) < end)

    /* The magic instruction always installs an inline callback and returns. */
    if (IN_RESTORED_SPAN(UINT64_C(0x20800050))) {
        return false;
    }
    for (size_t i = 0; i < rules_count; i++) {
        if (IN_RESTORED_SPAN(rules[i].address)) {
            return false;
        }
    }
    for (size_t i = 0; i < update_entry_count; i++) {
        if (IN_RESTORED_SPAN(update_entries[i].update_point)) {
            return false;
        }
    }
    for (size_t i = 0; i < num_tuples; i++) {
        if (IN_RESTORED_SPAN(address_tuples[i].target)) {
            return false;
        }
    }
    for (size_t i = 0; i < listCount; i++) {
        for (size_t j = 0; j < addressLists[i].count; j++) {
            if (IN_RESTORED_SPAN(addressLists[i].entries[j].address)) {
                return false;
            }
        }
    }
    for (size_t i = 0; i < count; i++) {
        if (IN_RESTORED_SPAN(accesses[i].pc)) {
            return false;
        }
    }
    if (instruction_fragment_count) {
        for (size_t i = 0; i < FRAGMENT_PC_SLOTS; i++) {
            if (instruction_fragment_pcs[i].occupied &&
                IN_RESTORED_SPAN(instruction_fragment_pcs[i].pc)) {
                return false;
            }
        }
    }

#undef IN_RESTORED_SPAN
    return true;
}

#include <stdio.h>      // for printf, fopen, fwrite, etc.
#include <stdlib.h>     // for malloc, realloc, free, exit, abort
#include <string.h>     // for memcpy
#include <stdint.h>     // for uint32_t
#include <unistd.h>     // for access, sleep, close, getopt_long
#include <fcntl.h>      // for open
#include <signal.h>     // for signal, sig_atomic_t
#include <getopt.h>     // for command-line parsing
#include <sys/mman.h>   // for mmap, munmap
#include <stdint.h>
#include <stdio.h>
#include <time.h>
#include <pthread.h>
#include <immintrin.h>

static pthread_t thread;
static int tracer_ready = 0;

static void* tracer(void* arg) {
	core_cc_list.count =1;
	core_cc_ret.entry = &core_cc_entry;
    core_cc_ret.list = &core_cc_list;
	core_cc_ret.entry->reg = 15;
	core_cc_ret.list->log_buf.buffer = malloc(UINT16_MAX + 1);
	uint16_t tracer_index =0;

	tracer_ready = 1;

	//Maybe make read atomic
	while(true) {
		while((uint16_t) (core_cc_list.log_buf.index - tracer_index)) {
            uint32_t value = core_cc_list.log_buf.buffer[tracer_index/4];
            fuzz_add_observed_value(value);

			tracer_index +=4;//32bit PC
            tracer_consumed_index = tracer_index;
		}
	}

    return NULL;
}

void core_wait_for_trace_drain(void) {
    if (!coverage) return;

    while (!tracer_ready) {
        _mm_pause();
    }

    uint16_t target = __atomic_load_n(&core_cc_list.log_buf.index, __ATOMIC_ACQUIRE);
    while (tracer_consumed_index != target) {
        _mm_pause();
    }
}

#define MAX_EXIT_HOOKS 32

typedef void (*exit_cb_t)(void);

static exit_cb_t g_exit_hooks[MAX_EXIT_HOOKS];
static size_t g_exit_hook_count = 0;

static void core_exit_dispatch()
{
    for (size_t i = 0; i < g_exit_hook_count; i++) {
        if (g_exit_hooks[i]) {
            g_exit_hooks[i]();
        }
    }
}

/* Public registration API */
void core_register_exit_hook(void (*cb)(void))
{
    if (g_exit_hook_count >= MAX_EXIT_HOOKS)
        return;  // Or assert if you prefer

    g_exit_hooks[g_exit_hook_count] = (exit_cb_t)cb;
    g_exit_hook_count++;
}

static void plugin_exit(qemu_plugin_id_t id, void *p)
{
#if DEV_LOGGER
    dev_flush_logs();
#endif
	FD_LOG_INFO("FastDyn Exit.");
	core_exit_dispatch();
}

// lookup_callback function moved to virtuals.c

bool find_rule_by_address(unsigned long long addr, rule_t **out_rule)
{
    for (unsigned index = rule_first(addr); index != 0; index = rule_following(index)) {
        rule_t *rule = &rules[index - 1];
        if (rule->address == addr) {
            if (out_rule) {
                *out_rule = rule;
            }
            return true;
        }
    }
    return false;
}

bool core_register_virtual_rule(uint64_t address, cb_func_t func,
                                const char *args)
{
    if (!func) {
        return false;
    }
    g_mutex_lock(&rule_registration_lock);
    if (rules_count == MAX_RULES) {
        g_mutex_unlock(&rule_registration_lock);
        return false;
    }

    rule_t *rule = &rules[rules_count];
    rule->address = address;
    rule->func = func;
    g_strlcpy(rule->args, args ? args : "", sizeof(rule->args));

    unsigned bucket = pc_hash(address) & (RULE_PC_BUCKETS - 1);
    unsigned previous = rule_tails[bucket];
    unsigned index = ++rules_count;
    _Atomic unsigned *link = previous ? &rule_next[previous - 1] : &rule_heads[bucket];
    atomic_store_explicit(link, index, memory_order_release);
    rule_tails[bucket] = index;
    if (index == 1) {
        atomic_store_explicit(&have_rules, true, memory_order_release);
    }
    g_mutex_unlock(&rule_registration_lock);
    return true;
}

bool core_register_register_update(uint64_t address, int reg, uint64_t value)
{
    if (reg < 0) {
        return false;
    }

    UpdateEntry entry = {
        .update_point = (unsigned long)address,
        .type = TARGET_REGISTER,
        .target.reg_num = reg,
        .value_type = VALUE_IMMEDIATE,
        .value.imm = (unsigned long)value,
    };
    return register_update(&entry);
}

void core_set_guest_target(const char *target_name)
{
    snprintf(guest_target_name, sizeof(guest_target_name), "%s",
             target_name ? target_name : "");
}

static bool core_target_supports_spec(const FastDynCodeSpec *spec)
{
    if (!spec) {
        return false;
    }
    if (!strcmp(guest_target_name, "arm")) {
        return spec->isa == FASTDYN_GUEST_ISA_ARM &&
               (spec->mode == FASTDYN_CODE_MODE_A32 ||
                spec->mode == FASTDYN_CODE_MODE_THUMB);
    }
    if (!strcmp(guest_target_name, "aarch64")) {
        return (spec->isa == FASTDYN_GUEST_ISA_AARCH64 &&
                spec->mode == FASTDYN_CODE_MODE_A64) ||
               (spec->isa == FASTDYN_GUEST_ISA_ARM &&
                (spec->mode == FASTDYN_CODE_MODE_A32 ||
                 spec->mode == FASTDYN_CODE_MODE_THUMB));
    }
    if (!strcmp(guest_target_name, "x86_64") ||
        !strcmp(guest_target_name, "i386")) {
        return spec->isa == FASTDYN_GUEST_ISA_X86 &&
               spec->mode >= FASTDYN_CODE_MODE_X86_16 &&
               spec->mode <= (!strcmp(guest_target_name, "x86_64") ?
                             FASTDYN_CODE_MODE_X86_64 : FASTDYN_CODE_MODE_X86_32);
    }
    if (!strcmp(guest_target_name, "riscv32")) {
        return spec->isa == FASTDYN_GUEST_ISA_RISCV &&
               spec->mode == FASTDYN_CODE_MODE_RV32;
    }
    if (!strcmp(guest_target_name, "riscv64")) {
        return spec->isa == FASTDYN_GUEST_ISA_RISCV &&
               spec->mode == FASTDYN_CODE_MODE_RV64;
    }
    return false;
}

bool core_register_instruction_fragment(uint64_t guest_pc,
                                        const uint8_t *code,
                                        size_t code_size,
                                        const FastDynCodeSpec *code_spec,
                                        uint64_t *out_hook_id)
{
    if (out_hook_id) {
        *out_hook_id = 0;
    }
    if (!core_target_supports_spec(code_spec)) {
        FD_LOG_ERROR("instruction encoding profile is unavailable on QEMU target '%s'",
                     guest_target_name[0] ? guest_target_name : "unknown");
        return false;
    }
    if (instruction_fragment_count >= MAX_INSTRUCTION_FRAGMENTS) {
        FD_LOG_ERROR("instruction fragment registry is full");
        return false;
    }
    if (!qemu_plugin_register_fastdyn_fragment(guest_pc, code, code_size,
                                               code_spec, out_hook_id)) {
        return false;
    }
    *instruction_fragment_slot(guest_pc) = (FragmentPc) {
        .pc = guest_pc,
        .occupied = true,
    };
    instruction_fragment_count++;
    return true;
}

bool core_register_gated_modifier(uint64_t address, const char *patch,
                                  const volatile uint8_t *enabled)
{
    char line[MAX_LINE_LEN];
    UpdateEntry entry = {0};
    int written;

    if (patch == NULL || enabled == NULL) {
        return false;
    }

    written = snprintf(line, sizeof(line), "0x%llx %s",
                       (unsigned long long)address, patch);
    if (written < 0 || (size_t)written >= sizeof(line) ||
        parse_update_line(line, &entry) != 0) {
        return false;
    }

    entry.enabled = enabled;
    return register_update(&entry);
}

static const char* safe_arg(const char* s) {
    if (!s) return NULL;
    if (arg_is_disabled(s)) return NULL;
    if (s[0] == '\0') return NULL;
    return s;
}

static void parse_twintrace_args(int argc, char **argv)
{
    const char *tt  = safe_arg(utils_get_arg("twintrace", argc, argv));
    const char *bin = safe_arg(utils_get_arg("twintrace_binary", argc, argv));

    twintrace_mode = TT_OFF;
    twintrace_bin_path = NULL;

    if (tt) {
        if (!strcasecmp(tt, "replay")) {
            twintrace_mode = TT_REPLAY;
        } else if (!strcasecmp(tt, "record")) {
            twintrace_mode = TT_RECORD;
        } else if (!strcasecmp(tt, "true") || !strcasecmp(tt, "on") || !strcmp(tt, "1")) {
            // if user just says "true", pick a default; I'd default to REPLAY only if bin exists,
            // otherwise RECORD. Here's a reasonable default:
            twintrace_mode = bin ? TT_REPLAY : TT_RECORD;
        } else if (!strcasecmp(tt, "false") || !strcasecmp(tt, "off") || !strcmp(tt, "0")) {
            twintrace_mode = TT_OFF;
        } else {
            FD_LOG_ERROR("unknown twintrace mode: '%s'", tt);
            utils_die("bad twintrace mode");
        }
    }

    if (twintrace_mode == TT_REPLAY) {
        if (!bin) {
            utils_die("fastdyn: twintrace enabled but twintrace_binary is missing");
        }
        twintrace_bin_path = bin;
    }

    // fprintf(stderr, "fastdyn: twintrace_mode=%d twintrace_binary=%s\n",
            // (int)twintrace_mode,
            // twintrace_bin_path ? twintrace_bin_path : "(none)");
}

static void core_init_run_artifacts_root(int argc, char **argv) {
    const char *virtual_rules = utils_get_arg("virtual", argc, argv);
    char resolved[PATH_MAX];
    char *separator;

    run_artifacts_root[0] = '\0';
    if (!virtual_rules || !virtual_rules[0]) {
        return;
    }
    if (!realpath(virtual_rules, resolved)) {
        if (snprintf(resolved, sizeof(resolved), "%s", virtual_rules) >= (int)sizeof(resolved)) {
            return;
        }
    }

    /* ``.../<workdir>/virtuals/virtuals.txt`` -> ``.../<workdir>``. */
    separator = strrchr(resolved, '/');
    if (!separator) {
        return;
    }
    *separator = '\0';
    separator = strrchr(resolved, '/');
    if (!separator) {
        return;
    }
    *separator = '\0';
    if (snprintf(run_artifacts_root, sizeof(run_artifacts_root), "%s/run-artifacts", resolved)
        >= (int)sizeof(run_artifacts_root)) {
        run_artifacts_root[0] = '\0';
    }
}

int core_get_run_artifact_path(const char *relative, char *out, size_t out_size) {
    if (!relative || !relative[0] || !out || out_size == 0 || !run_artifacts_root[0]
        || relative[0] == '/' || strstr(relative, "..")) {
        return -1;
    }
    if (snprintf(out, out_size, "%s/%s", run_artifacts_root, relative) >= (int)out_size) {
        return -1;
    }
    return 0;
}

static int prepare_runtime_plugins(int argc, char **argv) {
    core_init_run_artifacts_root(argc, argv);
    return virtuals_init(argc, argv);
}

void parse_rules_file(const char *filename);
void parse_rules_file(const char *filename) {
    FILE *f = fopen(filename, "r");
    if (!f) {
        FD_LOG_ERROR("cannot open rules file %s: %s", filename, strerror(errno));
        return;
    }

    char line[512];
    while (fgets(line, sizeof(line), f)) {
        if (line[0] == '\n' || line[0] == '#') continue;
        line[strcspn(line, "\r\n")] = 0;

        char addr_str[64];
        char cb_name[64];
        char args[301] = {0};

        int n = sscanf(line, "%63s %63s %300[^\n]", addr_str, cb_name, args);
        if (n < 2) {
            FD_LOG_ERROR("invalid line in rules file: '%s'", line);
            continue;
        }

        cb_func_t cb = lookup_callback(cb_name);
        if (!cb) {
            FD_LOG_ERROR("callback '%s' not found in registry (line: '%s')", cb_name, line);
            continue;
        }

        if (!core_register_virtual_rule(strtoull(addr_str, NULL, 0), cb, args)) {
            FD_LOG_WARN("rules limit reached (%d), skipping the rest", MAX_RULES);
            break;
        }
    }

    fclose(f);
}
#if 0
static void print_rules(void) {
    FD_LOG_DEBUG("parsed %zu rules", rules_count);
    for (size_t i = 0; i < rules_count; i++) {
        FD_LOG_DEBUG("rule %zu: addr=0x%llx, func=%p, args='%s'",
               i, rules[i].address, (void *)rules[i].func, rules[i].args);
    }
}
#endif
static int core_parse_arguments(int argc, char ** argv) {

	/* Runtime plugins obtain only namespaced FastDyn-managed artifacts. */
    if (prepare_runtime_plugins(argc, argv) != 0) {
        return -1;
    }
	const char *filename= utils_get_arg("detour", argc, argv);
    if (filename) {
            num_tuples = read_tuples_from_file(filename, address_tuples, MAX_TUPLES);
    }

    filename = utils_get_arg("modifier", argc, argv);
    if (filename) {
        load_update_entries(filename);
    }

    filename = utils_get_arg("virtual", argc, argv);
    if (filename) {
        parse_rules_file(filename);
    }

	filename = utils_get_arg("finline", argc, argv);
    if (!arg_is_disabled(filename)) {
        accesses = parse_access_file(filename, &count);
    }

    filename = utils_get_arg("coverage", argc, argv);
    if (!arg_is_disabled(filename) &&
        (strcasecmp(filename, "true") == 0 || strcmp(filename, "1") == 0)) {
        coverage = 1;
        int rc = pthread_create(&thread, NULL, tracer, NULL);
        if (rc != 0) {
            FD_LOG_ERROR("cannot create the coverage tracer thread: %s", strerror(rc));
            exit(1);
        }

        while (!tracer_ready);
    }

    //parse args for twintrace
    parse_twintrace_args(argc, argv);


    filename = utils_get_arg("logger", argc, argv);
    if (filename) {
    load_logger_config(filename);
    }

    filename = utils_get_arg("monitor", argc, argv);
    if (filename) {
        runtime = filename; // Lazy Init
    }

    /*
     * Co-simulation budget precision. Off by default: the guest halts at the
     * first translation-block boundary at or after its deadline. When enabled,
     * QEMU stops synchronously on the deadline instead, so a co-simulation
     * master sees virtual time land exactly on the budget it granted.
     */
    filename = utils_get_arg("exact_budget_stop", argc, argv);
    if (!arg_is_disabled(filename) &&
        (strcasecmp(filename, "true") == 0 || strcmp(filename, "1") == 0)) {
        // qemu_plugin_set_budget_exact_stop(true);
    }

	return 0;
}

QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id,
                                           const qemu_info_t *info,
                                           int argc, char **argv)
{
	if (qemu_plugin_fastdyn_const_pc_chain_version() != 1) {
		utils_die("FastDyn requires the constant-PC QEMU overlay API v1");
	}
    if (qemu_plugin_fastdyn_callback_effects) {
        observer_effect = qemu_plugin_fastdyn_callback_effects() &
                          QEMU_PLUGIN_CB_PRESERVES_TB_KEY;
    }
	core_set_guest_target(info->target_name);
	qemu_plugin_vmstate();
	if (utils_init(argc, argv) != 0) {
			utils_die("Utils initialization failed");
	}
	if (core_parse_arguments(argc, argv) != 0) {
			utils_die("Core initialization failed");
	}

    #if ENABLE_LIBDEV  /* dev.c is only built with device models */
	if (dev_init(argc, argv) != 0) {
			utils_die("Device Init Failed");
	}
    #endif
	if (virtual_run_post_device_init() != 0) {
		utils_die("Runtime plugin post-device initialization failed");
	}

    qemu_plugin_register_vcpu_tb_trans_cb_with_restore_check(
        id, vcpu_tb_trans, vcpu_tb_restore_omittable);
    qemu_plugin_register_atexit_cb(id, plugin_exit, NULL);
    #if ENABLE_LIBPY
        if (python_vm_setup() != 0) {
                utils_die("Python VM Init Failed");
        }
    #endif

    return 0;
}
