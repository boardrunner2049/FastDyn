/*
 * BIND collection module: sampling a whole function, from its entry to its return.
 *
 * A run starts at the function's entry with newly sampled inputs and ends at a return,
 * where the outputs are read and the function is entered again. A memory access of the
 * function that no input owns shows a new input: it is added, the running call is
 * abandoned, and the function runs again with a value for it. The samples collected so
 * far lack the new input and are dropped.
 *
 * A 4-byte field read by an integer instruction may be a pointer or a number. It starts as
 * a pointer candidate, with an object of its own to point to, and becomes
 *   - a pointer, once the function accesses that object;
 *   - a float, once a float instruction accesses the field itself;
 *   - an integer, when neither happened for many runs or a run did not end (the candidate's
 *     value, an address, makes a loop over a count or an index run away).
 */
#include "bind.h"

#include <float.h>
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

#include <fastdyn/arch/arm_v7m.h>

/* A call that enters more blocks than this is in a loop that does not end. Below the
 * longest path that can be stored. */
#define BLOCK_BUDGET_PER_RUN (BIND_MAX_PATH_LENGTH - 16)
/* A call that runs more instructions than this is stuck outside the function's own blocks,
 * for example in a fault handler that spins. Far more than any call that returns. */
#define INSTRUCTION_BUDGET_PER_RUN 2000000UL
#define MAX_RUNS 10000000
/* Runs after which a pointer candidate that was never used as a pointer is an integer. */
#define MAX_RUNS_AS_POINTER_CANDIDATE 50
/* The collection ends this long after the first run, when some path is not full by then:
 * a path that is rarely taken must not hold the others up. */
#define TIME_BUDGET_MS 2500
/* About one sample in this many of a float input is a special value. */
#define SPECIAL_VALUE_ODDS 12

static bool function_was_reached;
static uint64_t collection_start_ms;
static int run_count; /* runs started so far, which is the number of the running one */
static bool run_is_valid = true;   /* its sample may be recorded */
static bool run_made_stray_access; /* it accessed memory that no input owns */
static unsigned long instructions_in_run;
static uint64_t current_path[BIND_MAX_PATH_LENGTH];
static size_t current_path_length;

static bool is_pointer_candidate(const BindArgSetting *setting) {
    return setting->vtype == BIND_TYPE_UINT32 && setting->is_pointer == BIND_POINTER_UNKNOWN;
}

static void make_integer_input(BindArgSetting *setting, BindValueType type, const int range[2]) {
    setting->vtype = type;
    setting->is_pointer = BIND_POINTER_FALSE;
    setting->value_count = 2;
    setting->value_range[0].u32 = (uint32_t)range[0];
    setting->value_range[1].u32 = (uint32_t)range[1];
}

static void make_float_input(BindArgSetting *setting, unsigned size) {
    if (size == 4) {
        setting->vtype = BIND_TYPE_FLOAT;
        setting->value_range[0].f = bind_settings.float_range[0];
        setting->value_range[1].f = bind_settings.float_range[1];
    } else if (size == 8) {
        setting->vtype = BIND_TYPE_DOUBLE;
        setting->value_range[0].d = bind_settings.double_range[0];
        setting->value_range[1].d = bind_settings.double_range[1];
    } else {
        bind_fail("a float input of %u bytes at 0x%lx is not supported", size, setting->addr);
    }
    setting->sz = size;
    setting->is_pointer = BIND_POINTER_FALSE;
    setting->value_count = 2;
}

/* A pointer candidate gets an object of its own to point to. */
static void make_pointer_candidate(BindArgSetting *setting) {
    setting->vtype = BIND_TYPE_UINT32;
    setting->is_pointer = BIND_POINTER_UNKNOWN;
    setting->non_ptr_iters = 0;
    setting->value_count = 1;
    setting->value_range[0].u32 = bind_allocate_object_block(setting->sz, false);
}

static void abandon_run(void) __attribute__((noreturn));

static void abandon_run(void) {
    run_is_valid = false;
    bind_restart_function_from_entry();
}

/* ----------------------------------------------------------------------- memory outputs */

/* With memory outputs on, a float field of an object argument is an output as well: its
 * value at return, whoever wrote it. That is how a function's result is seen when a callee
 * stores it into the object. A field nothing writes comes back equal to its input. */
static void add_memory_output_of_input(size_t input_index) {
    const BindArgSetting *input = &bind_arg_settings[input_index];
    BindRetSetting *output;

    if (!bind_settings.memory_outputs || input->location_type != BIND_LOCATION_MEMORY
        || input->vtype != BIND_TYPE_FLOAT || input->sz != 4
        || input->base_ptr_var_name[0] == '\0' || strcmp(input->base_ptr_var_name, "sp") == 0) {
        return;
    }
    for (size_t index = 0; index < bind_ret_count; index++) {
        const BindRetSetting *other = &bind_ret_settings[index];

        if (other->is_mirror && other->mirror_idx == input_index) {
            return;
        }
    }
    if (bind_ret_count >= BIND_MAX_ARGS) {
        return;
    }
    output = &bind_ret_settings[bind_ret_count++];
    bind_init_ret_setting(output);
    snprintf(output->name, sizeof(output->name), "%.*s_out", (int)sizeof(output->name) - 5,
             input->name);
    output->location_type = BIND_LOCATION_MEMORY;
    output->addr = input->addr;
    output->sz = 4;
    output->vtype = BIND_TYPE_FLOAT;
    output->is_mirror = true;
    output->mirror_idx = input_index;
    BIND_LOG_DEBUG("output '%s' re-reads field '%s' (%s+%d) at return", output->name, input->name,
                   input->base_ptr_var_name, input->base_ptr_offset);
}

void bind_function_mode_add_memory_outputs(void) {
    for (size_t index = 0; index < bind_arg_count; index++) {
        add_memory_output_of_input(index);
    }
}

/* ----------------------------------------------------------------- the end of a run */

/* Signature of the memory inputs the run read: a hash of their indices. */
static uint64_t read_signature_of_run(int run) {
    uint64_t hash = UINT64_C(1469598103934665603);

    for (size_t index = 0; index < bind_arg_count; index++) {
        const BindArgSetting *setting = &bind_arg_settings[index];

        if (setting->location_type == BIND_LOCATION_MEMORY && setting->read_iter == run) {
            hash ^= (uint64_t)(index + 1);
            hash *= UINT64_C(1099511628211);
        }
    }
    return hash;
}

static void log_collection_time(void) {
    /* Read from the log by the caller of the collection. */
    BIND_LOG_INFO("total fuzzing time: %f sec",
                  (double)(bind_now_ms() - collection_start_ms) / 1000.0);
}

static void end_collection_if_done(void) {
    bool is_full, is_out_of_budget;

    if (run_count >= MAX_RUNS) {
        BIND_LOG_WARN("%d runs without filling every path: writing the paths that are at "
                      "least half full", MAX_RUNS);
        bind_write_paths(BIND_MAX_SAMPLES_PER_PATH / 2);
        bind_write_coverage();
        log_collection_time();
        bind_end_collection();
    }

    is_full = bind_every_path_is_full();
    if (bind_settings.iteration_budget > 0) {
        is_out_of_budget = (unsigned long)run_count >= bind_settings.iteration_budget;
    } else {
        is_out_of_budget = bind_now_ms() - collection_start_ms >= TIME_BUDGET_MS;
    }
    /* Out of budget, every path found is written with the samples it has: later analysis
     * of a path needs one sample of it. */
    if (is_full || (is_out_of_budget && bind_path_count() > 0)) {
        BIND_LOG_INFO("collection done after %d runs: %zu paths", run_count, bind_path_count());
        bind_write_paths(0);
        bind_write_coverage();
        log_collection_time();
        bind_end_collection();
    }
}

static void keep_or_drop_sample_of_last_run(void) {
    if (run_count == 0) {
        bind_forget_all_paths();
        for (size_t index = 0; index < bind_arg_count; index++) {
            bind_arg_settings[index].non_ptr_iters = 0;
        }
    } else if (run_is_valid && run_made_stray_access) {
        BIND_LOG_DEBUG("run %d made a stray memory access: its sample is dropped", run_count);
    } else if (run_is_valid) {
        bind_record_sample(current_path, current_path_length, read_signature_of_run(run_count));
        bind_coverage_mark_recorded_path(current_path, current_path_length);
    } else {
        /* The inputs changed during the run: the samples collected with the old ones do
         * not fit any more. */
        bind_forget_all_paths();
        bind_log_arg_settings();
    }
}

/* A pointer candidate that is neither accessed through nor accessed by a float instruction
 * for many runs is an integer. In memory it is typically a count or a loop bound, so it
 * gets the small range that starts at 1. */
static void demote_pointer_candidates_never_used(void) {
    for (size_t index = 0; index < bind_arg_count; index++) {
        BindArgSetting *setting = &bind_arg_settings[index];

        if (!is_pointer_candidate(setting)
            || ++setting->non_ptr_iters <= MAX_RUNS_AS_POINTER_CANDIDATE) {
            continue;
        }
        BIND_LOG_DEBUG("input '%s' was not used as a pointer in %d runs: it is an integer",
                       setting->name, setting->non_ptr_iters);
        make_integer_input(setting, BIND_TYPE_UINT32,
                           setting->location_type == BIND_LOCATION_MEMORY
                               ? bind_settings.demote_range : bind_settings.int_range);
        bind_forget_all_paths();
    }
}

/* ------------------------------------------------------------------ the start of a run */

static bool sample_special_float(float *value) {
    /* Values a uniform sample of a range practically never gives, and which the guards of
     * a function test for. No infinity and no huge value: through a computed threshold
     * they reach edges no realistic input does. */
    static const float special_values[] = {0.0f, FLT_EPSILON, -FLT_EPSILON, 1.0f, -1.0f, NAN};
    const size_t count = sizeof(special_values) / sizeof(special_values[0]);

    if (!bind_settings.special_values || bind_random_word() % SPECIAL_VALUE_ODDS != 0) {
        return false;
    }
    *value = special_values[bind_random_word() % count];
    return true;
}

/* The float input a special-value pass sets in this run: each run the next one, in turn. */
static const BindArgSetting *float_input_of_special_pass(int run) {
    size_t float_count = 0, wanted;

    for (size_t index = 0; index < bind_arg_count; index++) {
        BindValueType type = bind_arg_settings[index].vtype;

        float_count += type == BIND_TYPE_FLOAT || type == BIND_TYPE_DOUBLE;
    }
    if (float_count == 0) {
        return NULL;
    }
    wanted = (size_t)run % float_count;
    for (size_t index = 0; index < bind_arg_count; index++) {
        BindValueType type = bind_arg_settings[index].vtype;

        if ((type == BIND_TYPE_FLOAT || type == BIND_TYPE_DOUBLE) && wanted-- == 0) {
            return &bind_arg_settings[index];
        }
    }
    return NULL;
}

static uint32_t sample_integer(const BindArgSetting *setting) {
    uint32_t low = setting->value_range[0].u32;
    uint32_t span = setting->value_range[1].u32 - low + 1; /* 0 for the whole 32-bit range */

    return low + (span ? bind_random_word() % span : bind_random_word());
}

static BindValue sample_input_value(BindArgSetting *setting, const BindArgSetting *special_input) {
    BindValue value = {.u64 = 0};

    if (setting->vtype == BIND_TYPE_UNKNOWN) {
        if (setting->value_count != 0) {
            bind_fail("input '%s' has a value range but no type", setting->name);
        }
        /* Sampled as a small integer; whether it is a pointer stays as the settings say. */
        setting->vtype = BIND_TYPE_UINT32;
        setting->value_count = 2;
        setting->value_range[0].u32 = (uint32_t)bind_settings.int_range[0];
        setting->value_range[1].u32 = (uint32_t)bind_settings.int_range[1];
    }

    switch (setting->vtype) {
    case BIND_TYPE_FLOAT:
        if (setting == special_input) {
            value.f = (float)bind_settings.special_pass_value;
        } else if (setting->value_count == 1) {
            value.f = setting->value_range[0].f;
        } else if (setting->value_count == 2) {
            if (!sample_special_float(&value.f)) {
                value.f = bind_random_float(setting->value_range[0].f, setting->value_range[1].f);
            }
        } else {
            bind_fail("float input '%s' has no value range", setting->name);
        }
        break;
    case BIND_TYPE_DOUBLE:
        if (setting == special_input) {
            value.d = bind_settings.special_pass_value;
        } else if (setting->value_count == 1) {
            value.d = setting->value_range[0].d;
        } else if (setting->value_count == 2) {
            value.d = bind_random_double(setting->value_range[0].d, setting->value_range[1].d);
        } else {
            bind_fail("double input '%s' has no value range", setting->name);
        }
        break;
    case BIND_TYPE_UINT32:
        if (setting->value_count == 0 && setting->is_pointer != BIND_POINTER_FALSE) {
            /* A pointer, or a candidate, without a value yet: it gets its object. */
            if (setting->sz != 4) {
                bind_fail("pointer input '%s' is not 4 bytes", setting->name);
            }
            setting->value_range[0].u32 =
                bind_allocate_object_block(setting->sz, setting->is_pointer == BIND_POINTER_TRUE);
            setting->value_count = 1;
        }
        /* fall through */
    case BIND_TYPE_UINT16:
    case BIND_TYPE_UINT8:
        if (setting->value_count == 1) {
            value.u32 = setting->value_range[0].u32;
        } else if (setting->value_count == 2) {
            value.u32 = sample_integer(setting);
        } else {
            bind_fail("integer input '%s' has no value range", setting->name);
        }
        break;
    default:
        bind_fail("input '%s' has an unsupported type", setting->name);
    }
    return value;
}

void bind_function_mode_start_run(unsigned int cpu_index, void *userdata) {
    const BindArgSetting *special_input;

    (void)cpu_index;
    (void)userdata;
    function_was_reached = true;
    if (collection_start_ms == 0) {
        collection_start_ms = bind_now_ms();
    }
    bind_coverage_begin_run();

    end_collection_if_done();
    keep_or_drop_sample_of_last_run();

    virtual_write_register(bind_context, VIRTUAL_ARM_V7M_SP, BIND_STACK_POINTER);
    bind_forget_stack_writes();
    demote_pointer_candidates_never_used();

    current_path_length = 0;
    instructions_in_run = 0;
    run_made_stray_access = false;
    run_is_valid = true;
    run_count++;
    BIND_LOG_DEBUG("run %d", run_count);

    special_input = bind_settings.special_pass ? float_input_of_special_pass(run_count) : NULL;
    for (size_t index = 0; index < bind_arg_count; index++) {
        BindArgSetting *setting = &bind_arg_settings[index];

        setting->concrete_value = sample_input_value(setting, special_input);
        bind_write_input_value(setting, setting->concrete_value);
    }
}

void bind_function_mode_capture_outputs(unsigned int cpu_index, void *userdata) {
    (void)cpu_index;
    (void)userdata;
    for (size_t index = 0; index < bind_ret_count; index++) {
        bind_ret_settings[index].concrete_value = bind_read_output_value(&bind_ret_settings[index]);
    }
}

/* -------------------------------------------------------------- runs that do not end */

/*
 * Turn pointer candidates into small integers and run the function again. A candidate
 * holds an address, a huge number: as a loop bound it makes the loop run away, and as an
 * index it sends an access far outside every object.
 *
 *  - A loop that runs away inside the function recovers cleanly, so the candidate found
 *    first is demoted alone. The same check can fire again for the next one.
 *  - A call stuck outside the function usually went through a fault, and a second fault
 *    while the first is active locks the emulated CPU up. So every candidate is demoted at
 *    once, except the one found last: compiled code loads the base pointer right before
 *    the indexed access, which makes that one the likely base pointer.
 *
 * Pointers already confirmed are not touched. With no candidate left, the paths that are
 * at least half full are written and the collection ends.
 */
static void demote_pointer_candidates_and_restart(const char *reason, bool keep_last_candidate) {
    size_t candidates[BIND_MAX_ARGS];
    size_t count = 0, demoted_count;

    for (size_t index = 0; index < bind_arg_count; index++) {
        if (is_pointer_candidate(&bind_arg_settings[index])) {
            candidates[count++] = index;
        }
    }
    if (count == 0) {
        BIND_LOG_WARN("%s, and no pointer candidate is left to demote: ending the collection",
                      reason);
        bind_write_paths(BIND_MAX_SAMPLES_PER_PATH / 2);
        bind_end_collection();
    }

    demoted_count = !keep_last_candidate ? 1 : (count >= 2 ? count - 1 : count);
    for (size_t index = 0; index < demoted_count; index++) {
        BindArgSetting *setting = &bind_arg_settings[candidates[index]];

        make_integer_input(setting, BIND_TYPE_UINT32, bind_settings.demote_range);
        BIND_LOG_DEBUG("%s: input '%s' is an integer in [%u, %u]", reason, setting->name,
                       setting->value_range[0].u32, setting->value_range[1].u32);
    }

    bind_forget_all_paths();
    current_path_length = 0;
    instructions_in_run = 0;
    abandon_run();
}

void bind_function_mode_count_instruction(unsigned int cpu_index, void *userdata) {
    (void)cpu_index;
    (void)userdata;
    if (function_was_reached && ++instructions_in_run > INSTRUCTION_BUDGET_PER_RUN) {
        demote_pointer_candidates_and_restart("the call does not return", true);
    }
}

/* ------------------------------------------------------------------------------ paths */

static void append_block_to_path(uint64_t block_start) {
    if (current_path_length >= BLOCK_BUDGET_PER_RUN) {
        demote_pointer_candidates_and_restart("a loop of the call does not end", false);
    }
    current_path[current_path_length++] = block_start;
}

void bind_function_mode_record_block_entry(unsigned int cpu_index, void *userdata) {
    int block = (int)(uintptr_t)userdata;

    (void)cpu_index;
    /* Before the path, which a loop that runs away cuts short: the blocks of such a run,
     * and of a run whose sample is dropped later, were executed all the same. */
    bind_coverage_mark_block_entry(block);
    append_block_to_path(bind_settings.basic_blocks[block]);
}

/* A callee's branch can decide the function's result as much as one of its own. The
 * blocks of the chosen callees join the path, so that such a branch splits it. They take
 * no part in the function's coverage. */
void bind_function_mode_record_callee_block_entry(unsigned int cpu_index, void *userdata) {
    (void)cpu_index;
    if (function_was_reached) {
        append_block_to_path(bind_settings.callee_blocks[(uintptr_t)userdata]);
    }
}

/* -------------------------------------------------------------------- memory accesses */

static BindArgSetting *add_memory_input(uint64_t address, unsigned size) {
    BindArgSetting *setting;

    if (bind_arg_count >= BIND_MAX_ARGS) {
        bind_fail("more than %d inputs: no room for the one at 0x%" PRIx64, BIND_MAX_ARGS, address);
    }
    setting = &bind_arg_settings[bind_arg_count++];
    bind_init_arg_setting(setting);
    snprintf(setting->name, sizeof(setting->name), "arg%zu", bind_arg_count);
    setting->location_type = BIND_LOCATION_MEMORY;
    setting->addr = address;
    setting->sz = size;
    return setting;
}

/* Add the input for a field of the object in `block`. Returns NULL when no pointer input
 * points to the block any more: the input it was made for has become an integer. */
static BindArgSetting *add_object_field_input(int block, uint64_t address, unsigned size) {
    uint32_t base = bind_object_block_base(block);
    int pointer_index =
        bind_find_pointer_input_of_block(base, bind_object_block_pointer_size(block));
    BindArgSetting *pointer, *field;

    if (pointer_index < 0) {
        return NULL;
    }
    /* The access shows that the input is a pointer. */
    pointer = &bind_arg_settings[pointer_index];
    pointer->is_pointer = BIND_POINTER_TRUE;
    bind_confirm_object_block(block);

    field = add_memory_input(address, size);
    snprintf(field->base_ptr_var_name, sizeof(field->base_ptr_var_name), "%s", pointer->name);
    field->base_ptr_offset = (int)(address - base);
    return field;
}

static BindArgSetting *add_stack_input(uint64_t address, unsigned size) {
    BindArgSetting *slot = add_memory_input(address, size);

    snprintf(slot->base_ptr_var_name, sizeof(slot->base_ptr_var_name), "sp");
    slot->base_ptr_offset = (int)(address - BIND_STACK_POINTER);
    return slot;
}

/* An access to the stack that no input owns. Returns true for a read of a slot the call
 * has not written: an argument passed on the stack. */
static bool is_read_of_stack_argument(uint64_t address, unsigned size, bool is_store) {
    if (is_store) {
        bind_record_stack_write(address, size);
        return false;
    }
    return !bind_stack_write_covers(address, size);
}

static void abandon_run_for_stray_store(uint64_t address) __attribute__((noreturn));

/* A store that is neither to the stack nor to an object: the call ran past an object,
 * for example copying as many elements as a count that is still a pointer candidate says. */
static void abandon_run_for_stray_store(uint64_t address) {
    BIND_LOG_DEBUG("stray store at 0x%" PRIx64 ": the call is abandoned", address);
    run_made_stray_access = true;
    abandon_run();
}

/* One access of 1, 2 or 4 bytes by an instruction that uses core registers. */
static void handle_integer_word_access(uint64_t address, unsigned size, bool is_store) {
    bool is_known = false;
    BindArgSetting *input;
    int block;

    if (address < BIND_NULL_PAGE_LIMIT) {
        run_made_stray_access = true;
        return;
    }
    for (size_t index = 0; index < bind_arg_count; index++) {
        BindArgSetting *setting = &bind_arg_settings[index];

        if (bind_is_memory_input_at(setting, address, size)) {
            is_known = true;
            if (!is_store) {
                setting->read_iter = run_count;
            }
        }
    }
    if (is_known) {
        return;
    }

    block = bind_find_object_block_of((uint32_t)address, size);
    if (block >= 0) {
        input = add_object_field_input(block, address, size);
        if (!input) {
            /* What such an access reads is whatever the block holds. */
            BIND_LOG_DEBUG("stray access at 0x%" PRIx64 ": no pointer input owns its block",
                           address);
            run_made_stray_access = true;
            return;
        }
        if (size == 4) {
            make_pointer_candidate(input);
        } else if (size == 2) {
            make_integer_input(input, BIND_TYPE_UINT16, bind_settings.int_range);
        } else if (size == 1) {
            make_integer_input(input, BIND_TYPE_UINT8, bind_settings.int_range);
        } else {
            bind_fail("an object field of %u bytes at 0x%" PRIx64 " is not supported", size,
                      address);
        }
    } else if (bind_is_stack_address(address, size)) {
        if (!is_read_of_stack_argument(address, size, is_store)) {
            return;
        }
        if (size != 4) {
            bind_fail("a stack argument of %u bytes at 0x%" PRIx64 " is not supported", size,
                      address);
        }
        /* Every 4-byte stack argument is taken for a float. */
        input = add_stack_input(address, size);
        make_float_input(input, size);
    } else if (bind_is_flash_address(address, size)) {
        if (is_store) {
            abandon_run_for_stray_store(address);
        }
        /* A constant of the firmware. It keeps its value, and when it is a pointer, the
         * memory behind it is its object. */
        input = add_memory_input(address, size);
        if (size == 4) {
            uint32_t constant = 0;

            virtual_read_memory(bind_context, address, sizeof(constant), &constant);
            input->vtype = BIND_TYPE_UINT32;
            input->is_pointer = BIND_POINTER_UNKNOWN;
            input->value_count = 1;
            input->value_range[0].u32 = constant;
            bind_add_object_block(constant, input->sz, false);
        } else if (size == 2) {
            make_integer_input(input, BIND_TYPE_UINT16, bind_settings.int_range);
        } else if (size == 1) {
            make_integer_input(input, BIND_TYPE_UINT8, bind_settings.int_range);
        } else {
            bind_fail("a constant of %u bytes at 0x%" PRIx64 " is not supported", size, address);
        }
    } else {
        /* An access outside every object, the stack and the firmware image. The usual
         * cause is a pointer candidate that is an index or a count: its value, an address,
         * sends the access far away. Demote the first candidate and try again. */
        input = NULL;
        for (size_t index = 0; index < bind_arg_count && !input; index++) {
            if (is_pointer_candidate(&bind_arg_settings[index])) {
                input = &bind_arg_settings[index];
            }
        }
        if (!input) {
            bind_fail("access at 0x%" PRIx64 " is outside every object, and no pointer candidate "
                      "is left to demote", address);
        }
        BIND_LOG_DEBUG("access at 0x%" PRIx64 " is outside every object: input '%s' is an integer",
                       address, input->name);
        make_integer_input(input, BIND_TYPE_UINT32, bind_settings.int_range);
        bind_forget_all_paths();
        abandon_run();
    }

    BIND_LOG_DEBUG("new input '%s' at 0x%" PRIx64 " (%u bytes, %s)", input->name, address, size,
                   bind_value_type_name(input->vtype));
    abandon_run();
}

void bind_function_mode_handle_integer_access(unsigned int cpu_index, qemu_plugin_meminfo_t info,
                                              uint64_t address, void *userdata) {
    unsigned size = 1u << qemu_plugin_mem_size_shift(info);
    bool is_store = qemu_plugin_mem_is_store(info);

    (void)cpu_index;
    (void)userdata;
    if (!function_was_reached) {
        return;
    }
    if (size != 8) {
        handle_integer_word_access(address, size, is_store);
        return;
    }
    /* An 8-byte access by core registers moves two 32-bit words (ldrd, strd). Nothing
     * says what they are, so they are handled like two accesses of 4 bytes, unless the
     * 8 bytes are a known input as a whole. The first word may abandon the call: the
     * second is then handled when the instruction runs again. */
    for (size_t index = 0; index < bind_arg_count; index++) {
        if (bind_is_memory_input_at(&bind_arg_settings[index], address, size)) {
            return;
        }
    }
    handle_integer_word_access(address, 4, is_store);
    handle_integer_word_access(address + 4, 4, is_store);
}

/* An access of 4 or 8 bytes by a floating-point instruction. */
void bind_function_mode_handle_float_access(unsigned int cpu_index, qemu_plugin_meminfo_t info,
                                            uint64_t address, void *userdata) {
    unsigned size = 1u << qemu_plugin_mem_size_shift(info);
    bool is_store = qemu_plugin_mem_is_store(info);
    bool is_known = false;
    BindArgSetting *input;
    int block;

    (void)cpu_index;
    (void)userdata;
    if (!function_was_reached) {
        return;
    }
    if (size != 4 && size != 8) {
        bind_fail("a float access of %u bytes at 0x%" PRIx64 " is not supported", size, address);
    }
    if (address < BIND_NULL_PAGE_LIMIT) {
        run_made_stray_access = true;
        return;
    }

    for (size_t index = 0; index < bind_arg_count; index++) {
        BindArgSetting *setting = &bind_arg_settings[index];
        bool is_typed = (size == 4 && setting->vtype == BIND_TYPE_FLOAT)
            || (size == 8 && setting->vtype == BIND_TYPE_DOUBLE);

        if (!bind_is_memory_input_at(setting, address, size)) {
            continue;
        }
        is_known = true;
        if (!is_store) {
            setting->read_iter = run_count;
        }
        if (!is_typed) {
            /* The callback runs after the access, so the call has already used the value
             * the input had under its old type. */
            make_float_input(setting, size);
            add_memory_output_of_input(index);
            BIND_LOG_DEBUG("input '%s' at 0x%" PRIx64 " is a %s", setting->name, address,
                           bind_value_type_name(setting->vtype));
            abandon_run();
        }
    }
    if (is_known) {
        return;
    }

    block = bind_find_object_block_of((uint32_t)address, size);
    if (block >= 0) {
        input = add_object_field_input(block, address, size);
        if (!input) {
            BIND_LOG_DEBUG("stray access at 0x%" PRIx64 ": no pointer input owns its block",
                           address);
            run_made_stray_access = true;
            return;
        }
    } else if (bind_is_stack_address(address, size)) {
        if (!is_read_of_stack_argument(address, size, is_store)) {
            return;
        }
        input = add_stack_input(address, size);
    } else if (is_store) {
        abandon_run_for_stray_store(address);
    } else {
        /* A constant of the firmware (a literal the function loads): it is part of the
         * function, not an input, and keeps its value. */
        return;
    }

    make_float_input(input, size);
    add_memory_output_of_input(bind_arg_count - 1);
    BIND_LOG_DEBUG("new input '%s' at 0x%" PRIx64 " (%u bytes, %s)", input->name, address, size,
                   bind_value_type_name(input->vtype));
    abandon_run();
}
