/*
 * BIND collection module: sampling one stage of a known path.
 *
 * A stage is a stretch of straight-line code on one path of the function. Every run
 * replays the path from the function's entry, with the inputs that take it, and gives the
 * stage's own inputs new values when the stage starts. At the stage's end the outputs are
 * read and the function runs again. The samples then relate what goes into the stage to
 * what comes out of it, for any values, not only those the path itself puts there.
 *
 * Inputs and outputs in registers are declared in the settings. Those in memory are found
 * in the first run: a load of a location the stage has not written is an input, and a
 * store is an output. A memory input is tied to the definition that reaches it: the
 * function input, or the output of an earlier stage, that last wrote the location. The
 * definitions are handed from each stage of a path to the next.
 */
#include "bind.h"

#include <float.h>
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

#include <cjson/cJSON.h>

#include <fastdyn/arch/arm_v7m.h>

#define MAX_RUNS 10000000
#define MAX_REACHING_DEFINITIONS 1000
/* A float input whose value on the replayed path is larger than this is sampled around
 * that value. */
#define LARGE_INPUT 100.0f
/* Range of a converted integer input: small, like the floats' range. Over the range of
 * its width its terms would swamp those of the floats in single precision. */
#define CONVERTED_INTEGER_MAX 15u
/* The order of the declared outputs, which lies after every store of the stage. */
#define DECLARED_OUTPUT_TIME 10000

typedef struct {
    size_t count;
    BindValue data[BIND_MAX_SAMPLES_PER_PATH];
} ValueLog;

/* The inputs that take the path, each with its value. */
static BindArgSetting path_inputs[BIND_MAX_ARGS];
static size_t path_input_count;

/* The definitions that reach the stage, and those the stage adds. */
static BindArgSetting definitions[BIND_MAX_ARGS];
static size_t definition_count;

/* Memory inputs of the stage and the definition that reaches each. */
static struct {
    size_t input;   /* index in bind_arg_settings */
    int definition; /* index in definitions, -1 when no definition reaches the input */
} reaching[MAX_REACHING_DEFINITIONS];
static size_t reaching_count;

static ValueLog input_log[BIND_MAX_ARGS];  /* by index of bind_arg_settings */
static ValueLog output_log[BIND_MAX_ARGS]; /* by index of bind_ret_settings */

static bool stage_was_reached;
static uint64_t collection_start_ms;
static int run_count;
static int start_visits, end_visits; /* of the stage's start and end addresses, in this call */
static unsigned long store_clock;    /* counts the stores of the first run */

void bind_stage_mode_load_inputs(void) {
    bind_load_arg_settings("fstart_rand_setting.json", path_inputs, &path_input_count);
    bind_load_arg_settings("active_var_defs.json", definitions, &definition_count);
}

/* ---------------------------------------------------------------------------- results */

static bool is_data_input(const BindArgSetting *setting) {
    return setting->vtype == BIND_TYPE_FLOAT || setting->vtype == BIND_TYPE_DOUBLE
        || setting->numeric;
}

static bool is_float_output(const BindRetSetting *setting) {
    return setting->vtype == BIND_TYPE_FLOAT || setting->vtype == BIND_TYPE_DOUBLE;
}

static bool is_live_definition(const BindArgSetting *setting) {
    return !setting->is_redefined;
}

static void write_values(FILE *file, const ValueLog *values, BindValueType type,
                         const BindRetSetting *output) {
    for (size_t sample = 0; sample < values->count; sample++) {
        if (type == BIND_TYPE_FLOAT) {
            fprintf(file, "%.9g ", values->data[sample].f);
        } else if (type == BIND_TYPE_DOUBLE) {
            fprintf(file, "%.10g ", values->data[sample].d);
        } else if (output) {
            fprintf(file, "%u ", bind_integer_output_value(output, values->data[sample]));
        } else {
            fprintf(file, "%u ", values->data[sample].u32);
        }
    }
    fprintf(file, "\n");
}

/* in_outs.txt: one line per input and per output, with the value of every sample. An
 * output's line carries the order of its last store, which tells its final value from an
 * earlier one when two outputs are the same location. Integer inputs that keep the path's
 * value are the same in every sample and are left out. */
static void write_samples(void) {
    char path[4096];
    FILE *file;

    bind_output_path(path, sizeof(path), "collected_data/in_outs.txt");
    file = bind_open_output_file(path);
    for (size_t index = 0; index < bind_arg_count; index++) {
        const BindArgSetting *setting = &bind_arg_settings[index];

        if (is_data_input(setting)) {
            fprintf(file, "[IN] %s: ", setting->name);
            write_values(file, &input_log[index], setting->vtype, NULL);
        }
    }
    for (size_t index = 0; index < bind_ret_count; index++) {
        const BindRetSetting *setting = &bind_ret_settings[index];

        if (setting->vtype != BIND_TYPE_UNKNOWN) {
            fprintf(file, "[OUT %lu] %s: ", setting->written_time, setting->name);
            write_values(file, &output_log[index], setting->vtype, setting);
        }
    }
    fclose(file);
}

/* reach_defs_mem.json: pairs of a memory input and the definition that reaches it. The
 * definition's name is empty when none does. */
static void write_reaching_definitions(void) {
    cJSON *root = cJSON_CreateArray();
    char path[4096];
    char *text;
    FILE *file;

    for (size_t index = 0; index < reaching_count; index++) {
        cJSON *pair = cJSON_CreateArray();
        int definition = reaching[index].definition;
        const char *input_name = bind_arg_settings[reaching[index].input].name;
        const char *definition_name = definition < 0 ? "" : definitions[definition].name;

        cJSON_AddItemToArray(pair, cJSON_CreateString(input_name));
        cJSON_AddItemToArray(pair, cJSON_CreateString(definition_name));
        cJSON_AddItemToArray(root, pair);
    }
    bind_output_path(path, sizeof(path), "collected_data/reach_defs_mem.json");
    text = cJSON_Print(root);
    file = bind_open_output_file(path);
    fprintf(file, "%s\n", text ? text : "[]");
    fclose(file);
    cJSON_free(text);
    cJSON_Delete(root);
}

static void write_results(void) {
    char path[4096];

    write_samples();
    bind_output_path(path, sizeof(path), "collected_data/sub_sem_input.json");
    bind_write_arg_settings(path, bind_arg_settings, bind_arg_count, true, is_data_input);
    bind_output_path(path, sizeof(path), "collected_data/sub_sem_output.json");
    bind_write_ret_settings(path, bind_ret_settings, bind_ret_count, is_float_output);
    write_reaching_definitions();
    /* What the next stage of the path starts from. */
    bind_output_path(path, sizeof(path), "collected_data/active_var_defs.json");
    bind_write_arg_settings(path, definitions, definition_count, true, is_live_definition);
}

/* --------------------------------------------------------------------------- one run */

static void forget_samples(void) {
    for (size_t index = 0; index < bind_arg_count; index++) {
        input_log[index].count = 0;
    }
    for (size_t index = 0; index < bind_ret_count; index++) {
        output_log[index].count = 0;
    }
}

static void append_value(ValueLog *values, BindValue value, BindValueType type, const char *name) {
    if (values->count >= BIND_MAX_SAMPLES_PER_PATH) {
        return;
    }
    switch (type) {
    case BIND_TYPE_FLOAT:
        values->data[values->count++] = (BindValue) {.f = value.f};
        break;
    case BIND_TYPE_DOUBLE:
        values->data[values->count++] = (BindValue) {.d = value.d};
        break;
    case BIND_TYPE_UINT32:
    case BIND_TYPE_UINT16:
    case BIND_TYPE_UINT8:
        values->data[values->count++] = (BindValue) {.u32 = value.u32};
        break;
    default:
        bind_fail("'%s' has no type to record its value with", name);
    }
}

static void record_sample(void) {
    for (size_t index = 0; index < bind_arg_count; index++) {
        const BindArgSetting *setting = &bind_arg_settings[index];

        append_value(&input_log[index], setting->concrete_value, setting->vtype, setting->name);
    }
    for (size_t index = 0; index < bind_ret_count; index++) {
        const BindRetSetting *setting = &bind_ret_settings[index];

        append_value(&output_log[index], setting->concrete_value, setting->vtype, setting->name);
    }
}

/* A stage without inputs computes a constant, which is still recorded: its outputs are
 * what has to fill up then. */
static bool every_log_is_full(void) {
    if (bind_arg_count == 0) {
        for (size_t index = 0; index < bind_ret_count; index++) {
            if (output_log[index].count < BIND_MAX_SAMPLES_PER_PATH) {
                return false;
            }
        }
        return bind_ret_count > 0;
    }
    for (size_t index = 0; index < bind_arg_count; index++) {
        if (input_log[index].count < BIND_MAX_SAMPLES_PER_PATH) {
            return false;
        }
    }
    return true;
}

/* A float input that is large on the replayed path is sampled around that value, half of
 * it to either side, instead of in its configured range: sampled in a small range, a term
 * that matters at the path's magnitudes would be lost in the rounding of the others. */
static void widen_range_of_large_input(const BindArgSetting *setting, float *low, float *high) {
    BindValue on_path = {.u64 = 0};

    if (setting->location_type == BIND_LOCATION_REGISTER) {
        int reg = bind_register_number_of(setting->reg);

        if (reg < BIND_REGISTER_S0) {
            return;
        }
        on_path.u32 = bind_read_register_32(reg);
    } else if (virtual_read_memory(bind_context, setting->addr, 4, &on_path) != 0) {
        return;
    }
    if (isfinite(on_path.f) && fabsf(on_path.f) > LARGE_INPUT) {
        *low = on_path.f - fabsf(on_path.f);
        *high = on_path.f + fabsf(on_path.f);
    }
}

/* A new value for the input. Returns false for an input that keeps the value the path
 * gives it. */
static bool sample_stage_input(BindArgSetting *setting, BindValue *value) {
    float low, high;
    uint32_t span;

    value->u64 = 0;
    switch (setting->vtype) {
    case BIND_TYPE_FLOAT:
        if (setting->value_count == 1) {
            value->f = setting->value_range[0].f;
        } else if (setting->value_count == 2) {
            low = setting->value_range[0].f;
            high = setting->value_range[1].f;
            widen_range_of_large_input(setting, &low, &high);
            value->f = bind_random_float(low, high);
        } else {
            /* An input without a range, such as the output of an earlier stage. */
            setting->value_count = 2;
            setting->value_range[0].f = bind_settings.float_range[0];
            setting->value_range[1].f = bind_settings.float_range[1];
            value->f = bind_random_float(setting->value_range[0].f, setting->value_range[1].f);
        }
        return true;
    case BIND_TYPE_DOUBLE:
        if (setting->value_count == 1) {
            value->d = setting->value_range[0].d;
            return true;
        }
        if (setting->value_count != 2) {
            setting->value_count = 2;
            setting->value_range[0].d = bind_settings.float_range[0];
            setting->value_range[1].d = bind_settings.float_range[1];
        }
        value->d = bind_random_double(setting->value_range[0].d, setting->value_range[1].d);
        return true;
    case BIND_TYPE_UINT32:
    case BIND_TYPE_UINT16:
    case BIND_TYPE_UINT8:
        /* An integer of a stage is an index, a count or a value derived from a pointer:
         * a new value would change which memory the stage reads and how often a loop
         * runs. Only an integer the code converts to float is data. */
        if (!setting->numeric || setting->value_count != 2) {
            return false;
        }
        span = setting->value_range[1].u32 - setting->value_range[0].u32 + 1;
        value->u32 = setting->value_range[0].u32
            + (span ? bind_random_word() % span : bind_random_word());
        return true;
    default:
        bind_fail("stage input '%s' has no type", setting->name);
    }
}

void bind_stage_mode_replay_path_inputs(unsigned int cpu_index, void *userdata) {
    (void)cpu_index;
    (void)userdata;
    start_visits = 0;
    end_visits = 0;
    virtual_write_register(bind_context, VIRTUAL_ARM_V7M_SP, BIND_STACK_POINTER);
    for (size_t index = 0; index < path_input_count; index++) {
        bind_write_input_value(&path_inputs[index], path_inputs[index].concrete_value);
    }
}

void bind_stage_mode_start_run(unsigned int cpu_index, void *userdata) {
    int visit = (int)(uintptr_t)userdata;

    (void)cpu_index;
    start_visits++;
    if (visit != 0 && start_visits != visit) {
        return;
    }
    stage_was_reached = true;
    if (collection_start_ms == 0) {
        collection_start_ms = bind_now_ms();
    }

    if (run_count >= MAX_RUNS) {
        BIND_LOG_WARN("%d runs without 100 samples: ending the collection", MAX_RUNS);
        bind_end_collection();
    }
    if (every_log_is_full()) {
        write_results();
        /* Read from the log by the caller of the collection. */
        BIND_LOG_INFO("total fuzzing time: %f sec",
                      (double)(bind_now_ms() - collection_start_ms) / 1000.0);
        bind_end_collection();
    }

    if (run_count == 0) {
        forget_samples();
        for (size_t index = 0; index < bind_ret_count; index++) {
            bind_ret_settings[index].written_time = DECLARED_OUTPUT_TIME + index;
        }
        store_clock = 0;
    } else if (run_count == 1) {
        /* The first run found the inputs and outputs in memory: its sample lacks them. */
        forget_samples();
    } else {
        record_sample();
    }

    run_count++;
    BIND_LOG_DEBUG("run %d", run_count);
    for (size_t index = 0; index < bind_arg_count; index++) {
        BindArgSetting *setting = &bind_arg_settings[index];
        BindValue value;

        if (sample_stage_input(setting, &value)) {
            bind_write_input_value(setting, value);
            setting->concrete_value = value;
        }
    }
}

void bind_stage_mode_end_run(unsigned int cpu_index, void *userdata) {
    int visit = (int)(uintptr_t)userdata;

    (void)cpu_index;
    end_visits++;
    if (visit != 0 && end_visits != visit) {
        return;
    }
    for (size_t index = 0; index < bind_ret_count; index++) {
        bind_ret_settings[index].concrete_value = bind_read_output_value(&bind_ret_settings[index]);
    }
    bind_restart_function_from_entry();
}

/* -------------------------------------------------------------------- memory accesses */

/* An integer the code converts to float is data: it is sampled, in a small range. */
static void make_converted_integer_input(BindArgSetting *setting, unsigned size) {
    setting->vtype = size == 1 ? BIND_TYPE_UINT8
                               : (size == 2 ? BIND_TYPE_UINT16 : BIND_TYPE_UINT32);
    setting->sz = size;
    setting->is_pointer = BIND_POINTER_FALSE;
    setting->numeric = 1;
    setting->value_count = 2;
    setting->value_range[0].u32 = 0;
    setting->value_range[1].u32 = CONVERTED_INTEGER_MAX;
}

/* A load of a location the stage has not written: an input of the stage. */
static void add_stage_input(uint64_t address, unsigned size, int definition, bool is_integer,
                            bool is_converted) {
    BindArgSetting *input = &bind_arg_settings[bind_arg_count];

    /* A constant of the firmware is part of the stage, not an input. */
    if (definition < 0 && bind_is_flash_address(address, size)) {
        return;
    }
    if (bind_arg_count >= BIND_MAX_ARGS || reaching_count >= MAX_REACHING_DEFINITIONS) {
        bind_fail("too many stage inputs: no room for the one at 0x%" PRIx64, address);
    }

    bind_init_arg_setting(input);
    snprintf(input->name, sizeof(input->name), "x_s%u_%zu", bind_settings.stage_number,
             bind_arg_count);
    if (definition >= 0) {
        bind_copy_arg_setting(input, &definitions[definition]);
    } else {
        input->location_type = BIND_LOCATION_MEMORY;
        input->addr = address;
        input->sz = size;
        input->vtype = BIND_TYPE_FLOAT;
        input->is_pointer = BIND_POINTER_FALSE;
        input->value_count = 2;
        input->value_range[0].f = bind_settings.float_range[0];
        input->value_range[1].f = bind_settings.float_range[1];
    }
    if (is_converted) {
        make_converted_integer_input(input, size);
    } else if (is_integer) {
        /* What an integer instruction loads is an integer, whatever the function level
         * took the location for. Without a range it keeps the value the path gives it. */
        input->vtype = BIND_TYPE_UINT32;
        input->value_count = 0;
    }
    if (definition < 0 && bind_is_stack_address(address, size)) {
        snprintf(input->base_ptr_var_name, sizeof(input->base_ptr_var_name), "sp");
        input->base_ptr_offset = (int)(address - BIND_STACK_POINTER);
    }

    reaching[reaching_count].input = bind_arg_count;
    reaching[reaching_count].definition = definition;
    reaching_count++;
    bind_arg_count++;
    BIND_LOG_DEBUG("stage input '%s' at 0x%" PRIx64 " (%s)", input->name, address,
                   bind_value_type_name(input->vtype));
}

/* A store to a location that is not an output yet. */
static BindRetSetting *add_stage_output(uint64_t address, unsigned size, bool is_integer) {
    BindRetSetting *output = &bind_ret_settings[bind_ret_count];
    BindValue stored = {.u64 = 0};

    if (bind_ret_count >= BIND_MAX_ARGS) {
        bind_fail("too many stage outputs: no room for the one at 0x%" PRIx64, address);
    }
    bind_init_ret_setting(output);
    snprintf(output->name, sizeof(output->name), "y_s%u_%zu", bind_settings.stage_number,
             bind_ret_count);
    output->location_type = BIND_LOCATION_MEMORY;
    output->addr = address;
    output->sz = size;
    output->vtype = BIND_TYPE_FLOAT;
    /* An integer instruction can store float bits, a field copied through a core
     * register, or a small integer such as a size or a flag. Read as a float, a small
     * integer is a subnormal, which no float formula tells from its neighbours: such a
     * word is an integer output. */
    if (is_integer && virtual_read_memory(bind_context, address, 4, &stored) == 0
        && stored.u32 != 0 && fabsf(stored.f) < FLT_MIN) {
        output->vtype = BIND_TYPE_UINT32;
    }
    output->defined_stage = (int)bind_settings.stage_number;
    output->written_time = store_clock++;
    bind_ret_count++;
    BIND_LOG_DEBUG("stage output '%s' at 0x%" PRIx64 " (%s)", output->name, address,
                   bind_value_type_name(output->vtype));
    return output;
}

/* The output's location now holds what this stage wrote: a definition for later stages. */
static void add_definition_of_output(const BindRetSetting *output) {
    BindArgSetting *definition = &definitions[definition_count];

    if (definition_count >= BIND_MAX_ARGS) {
        bind_fail("too many definitions: no room for the one of '%s'", output->name);
    }
    /* A definition has a location and a type and nothing else. The other fields stay
     * zero, which the definitions file writes as a pointer without a value range. */
    memset(definition, 0, sizeof(*definition));
    snprintf(definition->name, sizeof(definition->name), "%s", output->name);
    definition->location_type = output->location_type;
    snprintf(definition->reg, sizeof(definition->reg), "%s", output->reg);
    definition->addr = output->addr;
    definition->sz = output->sz;
    definition->vtype = output->vtype;
    definition->defined_stage = output->defined_stage;
    definition_count++;
}

/* One access of the stage in its first run. `is_integer`: by an integer instruction;
 * `is_converted`: a load of an integer that is then converted to float. */
static void handle_stage_access(uint64_t address, unsigned size, bool is_store, bool is_integer,
                                bool is_converted) {
    BindRetSetting *output = NULL;
    bool is_input = false;
    int definition = -1;

    /* Words of 4 bytes, and the shorter integers that are converted to float. */
    if (size != 4 && !(is_converted && !is_store && size < 4)) {
        return;
    }
    for (size_t index = 0; index < bind_arg_count && !is_input; index++) {
        is_input = bind_is_memory_input_at(&bind_arg_settings[index], address, size);
    }
    for (size_t index = 0; index < bind_ret_count && !output; index++) {
        if (bind_ret_settings[index].location_type == BIND_LOCATION_MEMORY
            && bind_ret_settings[index].addr == address) {
            output = &bind_ret_settings[index];
        }
    }
    for (size_t index = 0; index < definition_count && definition < 0; index++) {
        if (bind_is_memory_input_at(&definitions[index], address, size)
            && !definitions[index].is_redefined) {
            definition = (int)index;
        }
    }

    if (!is_store) {
        if (!is_input && !output) {
            add_stage_input(address, size, definition, is_integer, is_converted);
        }
    } else if (!output) {
        output = add_stage_output(address, size, is_integer);
        if (definition >= 0) {
            definitions[definition].is_redefined = 1;
        }
        add_definition_of_output(output);
    } else {
        output->written_time = store_clock++;
        /* The first store of the stage to a declared output: the definition that reached
         * the location, a function input or an earlier stage's output, ends here. */
        if (definition >= 0
            && definitions[definition].defined_stage != (int)bind_settings.stage_number) {
            definitions[definition].is_redefined = 1;
            add_definition_of_output(output);
        }
    }
}

/* Memory inputs and outputs are found in the first run and are fixed after it. */
static bool is_first_run(void) {
    return stage_was_reached && run_count == 1;
}

void bind_stage_mode_handle_float_access(unsigned int cpu_index, qemu_plugin_meminfo_t info,
                                         uint64_t address, void *userdata) {
    (void)cpu_index;
    (void)userdata;
    if (is_first_run()) {
        handle_stage_access(address, 1u << qemu_plugin_mem_size_shift(info),
                            qemu_plugin_mem_is_store(info), false, false);
    }
}

void bind_stage_mode_handle_converted_integer_access(unsigned int cpu_index,
                                                     qemu_plugin_meminfo_t info,
                                                     uint64_t address, void *userdata) {
    (void)cpu_index;
    (void)userdata;
    if (is_first_run()) {
        handle_stage_access(address, 1u << qemu_plugin_mem_size_shift(info),
                            qemu_plugin_mem_is_store(info), true, true);
    }
}

void bind_stage_mode_handle_integer_access(unsigned int cpu_index, qemu_plugin_meminfo_t info,
                                           uint64_t address, void *userdata) {
    unsigned size = 1u << qemu_plugin_mem_size_shift(info);
    bool is_store = qemu_plugin_mem_is_store(info);

    (void)cpu_index;
    (void)userdata;
    if (!is_first_run()) {
        return;
    }
    if (size == 8) {
        /* Two 32-bit words moved by one instruction (ldrd, strd). */
        handle_stage_access(address, 4, is_store, true, false);
        handle_stage_access(address + 4, 4, is_store, true, false);
    } else {
        handle_stage_access(address, size, is_store, true, false);
    }
}
