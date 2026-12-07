/*
 * BIND collection module: the samples of every path, the function's coverage, and the
 * files both are written to (collected_data/ in the module's artifact folder).
 *
 * A path is the sequence of blocks one call executes. Its samples are the inputs and
 * outputs of the calls that took it: one formula is later fitted per path.
 */
#include "bind.h"

#include <errno.h>
#include <inttypes.h>
#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#include <cjson/cJSON.h>

typedef struct {
    size_t count;
    BindValue data[BIND_MAX_SAMPLES_PER_PATH];
} ValueLog;

typedef struct {
    uint64_t *blocks; /* the path: block starts in the order they ran */
    size_t length;
    ValueLog args[BIND_MAX_ARGS]; /* by index of bind_arg_settings */
    ValueLog rets[BIND_MAX_ARGS]; /* by index of bind_ret_settings */
    BindValue concrete_inputs[BIND_MAX_ARGS]; /* one sample of inputs that takes the path */
    bool concrete_inputs_are_finite;
    uint64_t read_signature;         /* of the path's first sample */
    size_t samples_with_other_reads; /* dropped: their signature differs */
} PathLog;

static PathLog **paths; /* in the order they were first taken */
static size_t path_count;
static size_t path_capacity;

static uint8_t block_was_entered[BIND_MAX_BASIC_BLOCKS];
/* Two sets of edges, by block index. An edge that is executed but never recorded is
 * reached only by runs whose sample is dropped: another value range does not help there. */
static uint8_t edge_was_executed[BIND_MAX_BASIC_BLOCKS][BIND_MAX_BASIC_BLOCKS];
static uint8_t edge_was_recorded[BIND_MAX_BASIC_BLOCKS][BIND_MAX_BASIC_BLOCKS];
static int previous_block = -1; /* of the running call; -1 at its entry */

/* ---------------------------------------------------------------------------- samples */

void bind_forget_all_paths(void) {
    for (size_t index = 0; index < path_count; index++) {
        free(paths[index]->blocks);
        free(paths[index]);
    }
    path_count = 0;
}

size_t bind_path_count(void) {
    return path_count;
}

static PathLog *find_path(const uint64_t *blocks, size_t length) {
    for (size_t index = 0; index < path_count; index++) {
        PathLog *log = paths[index];

        if (log->length == length && memcmp(log->blocks, blocks, length * sizeof(*blocks)) == 0) {
            return log;
        }
    }
    return NULL;
}

static PathLog *add_path(const uint64_t *blocks, size_t length) {
    PathLog *log = calloc(1, sizeof(*log));

    if (path_count == path_capacity) {
        path_capacity = path_capacity ? 2 * path_capacity : 64;
        paths = realloc(paths, path_capacity * sizeof(*paths));
    }
    if (!log || !paths || !(log->blocks = malloc(length * sizeof(*blocks) + 1))) {
        bind_fail("out of memory for path %zu", path_count);
    }
    memcpy(log->blocks, blocks, length * sizeof(*blocks));
    log->length = length;
    paths[path_count++] = log;
    return log;
}

/* The value as its type stores it, with the unused bytes cleared. */
static BindValue typed_value(BindValue value, BindValueType type, const char *name) {
    switch (type) {
    case BIND_TYPE_FLOAT:
        return (BindValue) {.f = value.f};
    case BIND_TYPE_DOUBLE:
        return (BindValue) {.d = value.d};
    case BIND_TYPE_UINT32:
    case BIND_TYPE_UINT16:
    case BIND_TYPE_UINT8:
        return (BindValue) {.u32 = value.u32};
    default:
        bind_fail("'%s' has no type to record its value with", name);
    }
}

/* A path's concrete inputs are what later analysis replays the path with. A NaN among them
 * does not survive that (it is compared, and a replay with another value can leave the
 * path), so a sample of finite inputs is preferred. */
static bool inputs_are_finite(void) {
    for (size_t index = 0; index < bind_arg_count; index++) {
        const BindArgSetting *setting = &bind_arg_settings[index];

        if ((setting->vtype == BIND_TYPE_FLOAT && !isfinite(setting->concrete_value.f))
            || (setting->vtype == BIND_TYPE_DOUBLE && !isfinite(setting->concrete_value.d))) {
            return false;
        }
    }
    return true;
}

void bind_record_sample(const uint64_t *path, size_t length, uint64_t read_signature) {
    PathLog *log = find_path(path, length);
    bool finite;

    if (!log) {
        log = add_path(path, length);
        log->read_signature = read_signature;
    } else if (log->read_signature != read_signature) {
        /* The blocks of a path do not fix which memory inputs it reads: an integer input
         * used as an index selects them without changing a branch. A path keeps the
         * samples of one selection, so that its outputs are one formula of its inputs. */
        log->samples_with_other_reads++;
        return;
    }

    for (size_t index = 0; index < bind_arg_count; index++) {
        const BindArgSetting *setting = &bind_arg_settings[index];
        ValueLog *values = &log->args[index];

        if (values->count < BIND_MAX_SAMPLES_PER_PATH) {
            values->data[values->count++] =
                typed_value(setting->concrete_value, setting->vtype, setting->name);
        }
    }
    for (size_t index = 0; index < bind_ret_count; index++) {
        const BindRetSetting *setting = &bind_ret_settings[index];
        ValueLog *values = &log->rets[index];

        if (values->count < BIND_MAX_SAMPLES_PER_PATH) {
            values->data[values->count++] =
                typed_value(setting->concrete_value, setting->vtype, setting->name);
        }
    }

    finite = inputs_are_finite();
    if (finite || !log->concrete_inputs_are_finite) {
        for (size_t index = 0; index < bind_arg_count; index++) {
            const BindArgSetting *setting = &bind_arg_settings[index];

            log->concrete_inputs[index] =
                typed_value(setting->concrete_value, setting->vtype, setting->name);
        }
        log->concrete_inputs_are_finite = log->concrete_inputs_are_finite || finite;
    }
}

static bool path_has_samples(const PathLog *log, size_t min_samples) {
    for (size_t index = 0; index < bind_arg_count; index++) {
        if (log->args[index].count >= min_samples) {
            return true;
        }
    }
    return false;
}

bool bind_every_path_is_full(void) {
    for (size_t index = 0; index < path_count; index++) {
        if (!path_has_samples(paths[index], BIND_MAX_SAMPLES_PER_PATH)) {
            return false;
        }
    }
    return path_count > 0;
}

/* -------------------------------------------------------------------------- the files */

static void output_path(char *path, size_t size, const char *format, ...)
    __attribute__((format(printf, 3, 4)));

static void output_path(char *path, size_t size, const char *format, ...) {
    char relative[512];
    va_list arguments;
    int length;

    va_start(arguments, format);
    length = vsnprintf(relative, sizeof(relative), format, arguments);
    va_end(arguments);
    if (length < 0 || (size_t)length >= sizeof(relative)
        || virtual_artifact_path(bind_context, relative, path, size) != 0) {
        bind_fail("no path for an output file (%s)", format);
    }
}

static FILE *open_output_file(const char *path) {
    FILE *file = fopen(path, "w");

    if (!file) {
        bind_fail("cannot write %s: %s", path, strerror(errno));
    }
    return file;
}

/* The integer columns of in_outs.txt: an integer output, cut to its size (an output in
 * memory is read as 4 bytes). */
static uint32_t integer_output_value(const BindRetSetting *setting, BindValue value) {
    if (setting->sz == 1 || setting->vtype == BIND_TYPE_UINT8) {
        return value.u32 & 0xFFu;
    }
    if (setting->sz == 2 || setting->vtype == BIND_TYPE_UINT16) {
        return value.u32 & 0xFFFFu;
    }
    return value.u32;
}

/* in_outs.txt: one line per input and per output, with the value of every sample. */
static void write_samples(const PathLog *log, const char *directory) {
    char path[4096];
    FILE *file;

    snprintf(path, sizeof(path), "%s/in_outs.txt", directory);
    file = open_output_file(path);
    for (size_t index = 0; index < bind_arg_count; index++) {
        const BindArgSetting *setting = &bind_arg_settings[index];
        const ValueLog *values = &log->args[index];

        /* A pointer has the same value in every sample and means nothing to a formula. */
        if (bind_is_integer_type(setting->vtype) && setting->is_pointer != BIND_POINTER_FALSE) {
            continue;
        }
        if (setting->vtype == BIND_TYPE_UNKNOWN) {
            continue;
        }
        fprintf(file, "[IN] %s: ", setting->name);
        for (size_t sample = 0; sample < values->count; sample++) {
            if (setting->vtype == BIND_TYPE_FLOAT) {
                fprintf(file, "%.9g ", values->data[sample].f);
            } else if (setting->vtype == BIND_TYPE_DOUBLE) {
                fprintf(file, "%.10g ", values->data[sample].d);
            } else {
                fprintf(file, "%u ", values->data[sample].u32);
            }
        }
        fprintf(file, "\n");
    }
    for (size_t index = 0; index < bind_ret_count; index++) {
        const BindRetSetting *setting = &bind_ret_settings[index];
        const ValueLog *values = &log->rets[index];

        if (setting->vtype == BIND_TYPE_UNKNOWN) {
            continue;
        }
        fprintf(file, "[OUT] %s: ", setting->name);
        for (size_t sample = 0; sample < values->count; sample++) {
            if (setting->vtype == BIND_TYPE_FLOAT) {
                fprintf(file, "%.9g ", values->data[sample].f);
            } else if (setting->vtype == BIND_TYPE_DOUBLE) {
                fprintf(file, "%.10g ", values->data[sample].d);
            } else {
                fprintf(file, "%u ", integer_output_value(setting, values->data[sample]));
            }
        }
        fprintf(file, "\n");
    }
    fclose(file);
    if (log->samples_with_other_reads) {
        BIND_LOG_DEBUG("%s: %zu samples dropped, they read other memory inputs than the "
                       "path's first sample", directory, log->samples_with_other_reads);
    }
}

/* bb_seqs.txt holds the function's own blocks, which is what later analysis of the path
 * reads. With callee blocks in the path, bb_seqs_full.txt holds all of it: the path's
 * identity. */
static void write_block_sequence(const PathLog *log, const char *directory) {
    char path[4096];
    FILE *file;

    snprintf(path, sizeof(path), "%s/bb_seqs.txt", directory);
    file = open_output_file(path);
    for (size_t index = 0; index < log->length; index++) {
        if (bind_settings.callee_block_count == 0
            || bind_basic_block_index_of((uint32_t)log->blocks[index]) >= 0) {
            fprintf(file, "0x%08" PRIx64 "\n", log->blocks[index]);
        }
    }
    fclose(file);
    if (bind_settings.callee_block_count == 0) {
        return;
    }

    snprintf(path, sizeof(path), "%s/bb_seqs_full.txt", directory);
    file = open_output_file(path);
    for (size_t index = 0; index < log->length; index++) {
        fprintf(file, "0x%08" PRIx64 "\n", log->blocks[index]);
    }
    fclose(file);
}

/* calling_interface_memory_output.json: every memory output, the input field it re-reads
 * at return, and where that field lives. Not written when there is none. */
static void write_memory_outputs(void) {
    cJSON *root = cJSON_CreateObject();
    char path[4096];
    char *text;
    FILE *file;

    for (size_t index = 0; index < bind_ret_count; index++) {
        const BindRetSetting *output = &bind_ret_settings[index];
        const BindArgSetting *input;
        cJSON *object;

        if (!output->is_mirror || output->mirror_idx >= bind_arg_count) {
            continue;
        }
        input = &bind_arg_settings[output->mirror_idx];
        object = cJSON_AddObjectToObject(root, output->name);
        cJSON_AddNumberToObject(object, "addr", output->addr);
        cJSON_AddStringToObject(object, "type", bind_value_type_name(output->vtype));
        cJSON_AddNumberToObject(object, "size", output->sz);
        cJSON_AddStringToObject(object, "input", input->name);
        if (input->base_ptr_var_name[0] != '\0') {
            cJSON_AddStringToObject(object, "base_ptr_var_name", input->base_ptr_var_name);
            cJSON_AddNumberToObject(object, "base_ptr_offset", input->base_ptr_offset);
        }
    }
    if (cJSON_GetArraySize(root) > 0) {
        output_path(path, sizeof(path), "collected_data/calling_interface_memory_output.json");
        text = cJSON_Print(root);
        file = open_output_file(path);
        fprintf(file, "%s\n", text ? text : "{}");
        fclose(file);
        cJSON_free(text);
    }
    cJSON_Delete(root);
}

void bind_write_paths(size_t min_samples) {
    char directory[4096];
    char path[4096];
    int path_id = 0;

    for (size_t index = 0; index < path_count; index++) {
        const PathLog *log = paths[index];

        if (min_samples > 0 && !path_has_samples(log, min_samples)) {
            continue;
        }
        output_path(directory, sizeof(directory), "collected_data/path_id_%d_len_%zu", path_id,
                    log->length);
        if (mkdir(directory, 0755) != 0 && errno != EEXIST) {
            bind_fail("cannot create %s: %s", directory, strerror(errno));
        }
        write_samples(log, directory);
        write_block_sequence(log, directory);

        for (size_t input = 0; input < bind_arg_count; input++) {
            bind_arg_settings[input].concrete_value = log->concrete_inputs[input];
        }
        output_path(path, sizeof(path), "collected_data/path_id_%d_len_%zu/concrete_inputs.json",
                    path_id, log->length);
        bind_write_arg_settings(path, bind_arg_settings, bind_arg_count, true);
        path_id++;
    }

    output_path(path, sizeof(path), "collected_data/calling_interface_input.json");
    bind_write_arg_settings(path, bind_arg_settings, bind_arg_count, false);
    output_path(path, sizeof(path), "collected_data/calling_interface_output.json");
    bind_write_ret_settings(path, bind_ret_settings, bind_ret_count);
    write_memory_outputs();
}

/* --------------------------------------------------------------------------- coverage */

void bind_coverage_begin_run(void) {
    /* A restarted call does not come from the block the abandoned one was in. */
    previous_block = -1;
}

void bind_coverage_mark_block_entry(int block) {
    if (block < 0 || block >= bind_settings.basic_block_count) {
        return;
    }
    block_was_entered[block] = 1;
    if (previous_block >= 0) {
        edge_was_executed[previous_block][block] = 1;
    }
    previous_block = block;
}

void bind_coverage_mark_recorded_path(const uint64_t *path, size_t length) {
    int previous = -1;

    for (size_t index = 0; index < length; index++) {
        int block = bind_basic_block_index_of((uint32_t)path[index]);

        /* A callee's block in the path does not break an edge of the function. */
        if (block < 0) {
            continue;
        }
        if (previous >= 0) {
            edge_was_recorded[previous][block] = 1;
        }
        previous = block;
    }
}

/* coverage.json: how many blocks and edges ran, and the edges that never did. */
void bind_write_coverage(void) {
    const BindSettings *s = &bind_settings;
    int entered = 0, executed = 0, recorded = 0;
    const char *separator = "";
    char path[4096];
    FILE *file;

    for (int block = 0; block < s->basic_block_count; block++) {
        entered += block_was_entered[block];
    }
    for (int edge = 0; edge < s->edge_count; edge++) {
        int source = bind_basic_block_index_of(s->edge_sources[edge]);
        int target = bind_basic_block_index_of(s->edge_targets[edge]);

        if (source >= 0 && target >= 0) {
            executed += edge_was_executed[source][target];
            recorded += edge_was_recorded[source][target];
        }
    }

    output_path(path, sizeof(path), "collected_data/coverage.json");
    file = open_output_file(path);
    fprintf(file, "{\n  \"blocks_total\": %d,\n  \"blocks_hit\": %d,\n"
            "  \"edges_total\": %d,\n  \"edges_executed\": %d,\n"
            "  \"edges_recorded\": %d,\n  \"uncovered_edges\": [",
            s->basic_block_count, entered, s->edge_count, executed, recorded);
    for (int edge = 0; edge < s->edge_count; edge++) {
        int source = bind_basic_block_index_of(s->edge_sources[edge]);
        int target = bind_basic_block_index_of(s->edge_targets[edge]);

        if (source < 0 || target < 0 || !edge_was_executed[source][target]) {
            fprintf(file, "%s\"0x%x -> 0x%x\"", separator, s->edge_sources[edge],
                    s->edge_targets[edge]);
            separator = ", ";
        }
    }
    fprintf(file, "]\n}\n");
    fclose(file);
    BIND_LOG_INFO("coverage: blocks %d/%d, edges executed %d/%d, recorded %d/%d", entered,
                  s->basic_block_count, executed, s->edge_count, recorded, s->edge_count);
}
