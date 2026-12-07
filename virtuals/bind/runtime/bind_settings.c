/* BIND collection module: the settings its host side writes for one run (settings.json). */
#include "bind.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cjson/cJSON.h>

BindSettings bind_settings = {
    .int_range = {0, 3},
    /* From 1: a count of 0 makes a do-while loop wrap around to 2^32 iterations. */
    .demote_range = {1, 3},
    .float_range = {-5.0f, 5.0f},
    .double_range = {-5.0, 5.0},
    .special_values = true,
};

static const cJSON *required_item(const cJSON *object, const char *key) {
    const cJSON *item = cJSON_GetObjectItemCaseSensitive(object, key);

    if (!item) {
        bind_fail("settings.json: '%s' is missing", key);
    }
    return item;
}

static uint64_t required_number(const cJSON *object, const char *key) {
    const cJSON *item = required_item(object, key);

    if (!cJSON_IsNumber(item) || item->valuedouble < 0) {
        bind_fail("settings.json: '%s' must be a number that is not negative", key);
    }
    return (uint64_t)item->valuedouble;
}

static const cJSON *required_array(const cJSON *object, const char *key, size_t max_size) {
    const cJSON *item = required_item(object, key);

    if (!cJSON_IsArray(item) || (size_t)cJSON_GetArraySize(item) > max_size) {
        bind_fail("settings.json: '%s' must be a list of at most %zu entries", key, max_size);
    }
    return item;
}

static bool required_flag(const cJSON *object, const char *key) {
    const cJSON *item = required_item(object, key);

    if (!cJSON_IsBool(item)) {
        bind_fail("settings.json: '%s' must be true or false", key);
    }
    return cJSON_IsTrue(item);
}

static void read_triggers(const cJSON *root) {
    /* The names the collection's input files use for the actions. */
    static const struct {
        const char *name;
        BindAction action;
        bool stage_mode;
    } actions[] = {
        {"randargs", BIND_ACTION_START_FUNCTION_RUN, false},
        {"logrets", BIND_ACTION_CAPTURE_OUTPUTS, false},
        {"setargs", BIND_ACTION_REPLAY_PATH_INPUTS, true},
        {"randargs_sub_semantics", BIND_ACTION_START_STAGE_RUN, true},
        {"logrets_sub_semantics", BIND_ACTION_END_STAGE_RUN, true},
    };
    const cJSON *list = required_array(root, "triggers", BIND_MAX_TRIGGERS);
    const cJSON *entry;

    cJSON_ArrayForEach(entry, list) {
        BindTrigger *trigger = &bind_settings.triggers[bind_settings.trigger_count++];
        const cJSON *name = required_item(entry, "action");
        size_t known = 0;

        trigger->address = (uint32_t)required_number(entry, "address");
        trigger->visit = (int)required_number(entry, "visit");
        while (known < sizeof(actions) / sizeof(actions[0])
               && !(cJSON_IsString(name) && strcmp(name->valuestring, actions[known].name) == 0
                    && actions[known].stage_mode == bind_settings.stage_mode)) {
            known++;
        }
        if (known == sizeof(actions) / sizeof(actions[0])) {
            bind_fail("settings.json: the trigger action at 0x%x does not exist in this mode",
                      trigger->address);
        }
        trigger->action = actions[known].action;
    }
}

static void read_register_updates(const cJSON *root) {
    const cJSON *list = required_array(root, "register_updates", BIND_MAX_REGISTER_UPDATES);
    const cJSON *entry;

    cJSON_ArrayForEach(entry, list) {
        BindRegisterUpdate *update =
            &bind_settings.register_updates[bind_settings.register_update_count++];

        update->address = (uint32_t)required_number(entry, "address");
        update->reg = (int)required_number(entry, "register");
        update->value = (uint32_t)required_number(entry, "value");
    }
}

static void read_startup(const cJSON *root) {
    const cJSON *startup = required_item(root, "startup");
    const cJSON *list = required_array(startup, "steps", BIND_MAX_STARTUP_STEPS);
    const cJSON *entry;

    bind_settings.startup_stack_pointer = (uint32_t)required_number(startup, "stack_pointer");
    cJSON_ArrayForEach(entry, list) {
        BindStartupStep *step = &bind_settings.startup_steps[bind_settings.startup_step_count++];

        step->at_reset = cJSON_IsNull(required_item(entry, "address"));
        step->address = step->at_reset ? 0 : (uint32_t)required_number(entry, "address");
        step->target = (uint32_t)required_number(entry, "target");
    }
}

static int read_addresses(const cJSON *root, const char *key, uint32_t *addresses, size_t max) {
    const cJSON *list = required_array(root, key, max);
    const cJSON *entry;
    int count = 0;

    cJSON_ArrayForEach(entry, list) {
        if (!cJSON_IsNumber(entry)) {
            bind_fail("settings.json: '%s' must hold addresses", key);
        }
        addresses[count++] = (uint32_t)entry->valuedouble;
    }
    return count;
}

static void read_edges(const cJSON *root) {
    const cJSON *list = required_array(root, "edges", BIND_MAX_EDGES);
    const cJSON *entry;

    cJSON_ArrayForEach(entry, list) {
        const cJSON *source = cJSON_GetArrayItem(entry, 0);
        const cJSON *target = cJSON_GetArrayItem(entry, 1);

        if (!cJSON_IsNumber(source) || !cJSON_IsNumber(target)) {
            bind_fail("settings.json: 'edges' must hold pairs of addresses");
        }
        bind_settings.edge_sources[bind_settings.edge_count] = (uint32_t)source->valuedouble;
        bind_settings.edge_targets[bind_settings.edge_count] = (uint32_t)target->valuedouble;
        bind_settings.edge_count++;
    }
}

/* The ranges are optional, and their ends are written as text: an end may be an infinity,
 * which JSON has no number for. */
static bool read_range_ends(const cJSON *root, const char *key, const char *ends[2]) {
    const cJSON *range = cJSON_GetObjectItemCaseSensitive(root, key);

    if (!range || cJSON_IsNull(range)) {
        return false;
    }
    for (int end = 0; end < 2; end++) {
        const cJSON *item = cJSON_GetArrayItem(range, end);

        if (!cJSON_IsString(item)) {
            bind_fail("settings.json: '%s' must be a pair of numbers written as text", key);
        }
        ends[end] = item->valuestring;
    }
    return true;
}

static void read_value_ranges(const cJSON *root) {
    const char *ends[2];

    if (read_range_ends(root, "int_range", ends)) {
        bind_settings.int_range[0] = (int)strtol(ends[0], NULL, 0);
        bind_settings.int_range[1] = (int)strtol(ends[1], NULL, 0);
    }
    if (read_range_ends(root, "demote_range", ends)) {
        bind_settings.demote_range[0] = (int)strtol(ends[0], NULL, 0);
        bind_settings.demote_range[1] = (int)strtol(ends[1], NULL, 0);
    }
    if (read_range_ends(root, "float_range", ends)) {
        bind_settings.float_range[0] = strtof(ends[0], NULL);
        bind_settings.float_range[1] = strtof(ends[1], NULL);
    }
}

static void read_sampling_options(const cJSON *root) {
    const cJSON *special_pass = cJSON_GetObjectItemCaseSensitive(root, "special_pass");
    const cJSON *seed = cJSON_GetObjectItemCaseSensitive(root, "seed");

    bind_settings.special_values = required_flag(root, "special_values");
    bind_settings.memory_outputs = required_flag(root, "memory_outputs");
    if (cJSON_IsString(special_pass)) {
        char *end;

        bind_settings.special_pass_value = strtod(special_pass->valuestring, &end);
        if (end == special_pass->valuestring) {
            bind_fail("settings.json: 'special_pass' is not a number: %s",
                      special_pass->valuestring);
        }
        bind_settings.special_pass = true;
    }
    if (cJSON_IsNumber(seed)) {
        bind_settings.has_seed = true;
        bind_settings.seed = (uint64_t)seed->valuedouble;
    }
    bind_settings.iteration_budget = (unsigned long)required_number(root, "iteration_budget");
    bind_settings.time_limit_seconds = required_item(root, "time_limit_seconds")->valuedouble;
}

char *bind_read_artifact(const char *name) {
    char path[4096];
    FILE *file;
    long size;
    char *text;

    if (virtual_artifact_path(bind_context, name, path, sizeof(path)) != 0) {
        return NULL;
    }
    file = fopen(path, "rb");
    if (!file) {
        return NULL;
    }
    if (fseek(file, 0, SEEK_END) != 0 || (size = ftell(file)) < 0) {
        bind_fail("cannot read %s: %s", path, strerror(errno));
    }
    rewind(file);
    text = malloc((size_t)size + 1);
    if (!text || fread(text, 1, (size_t)size, file) != (size_t)size) {
        bind_fail("cannot read %s", path);
    }
    text[size] = '\0';
    fclose(file);
    return text;
}

bool bind_load_settings(void) {
    char *text = bind_read_artifact("settings.json");
    const cJSON *mode;
    cJSON *root;

    if (!text) {
        return false;
    }
    root = cJSON_Parse(text);
    free(text);
    if (!cJSON_IsObject(root)) {
        bind_fail("settings.json is not a JSON object");
    }

    mode = required_item(root, "mode");
    if (cJSON_IsString(mode) && strcmp(mode->valuestring, "stage") == 0) {
        bind_settings.stage_mode = true;
        bind_settings.stage_start = (uint32_t)required_number(root, "stage_start");
        bind_settings.stage_end = (uint32_t)required_number(root, "stage_end");
        bind_settings.stage_number = (unsigned)required_number(root, "stage_number");
    } else if (!cJSON_IsString(mode) || strcmp(mode->valuestring, "function") != 0) {
        bind_fail("settings.json: unknown mode");
    }
    bind_settings.function_start = (uint32_t)required_number(root, "function_start");
    bind_settings.function_end = (uint32_t)required_number(root, "function_end");
    read_triggers(root);
    read_register_updates(root);
    read_startup(root);
    bind_settings.basic_block_count = read_addresses(root, "basic_blocks",
                                                     bind_settings.basic_blocks,
                                                     BIND_MAX_BASIC_BLOCKS);
    bind_settings.callee_block_count = read_addresses(root, "callee_basic_blocks",
                                                      bind_settings.callee_blocks,
                                                      BIND_MAX_BASIC_BLOCKS);
    read_edges(root);
    read_value_ranges(root);
    read_sampling_options(root);

    cJSON_Delete(root);
    return true;
}

int bind_basic_block_index_of(uint32_t address) {
    for (int block = 0; block < bind_settings.basic_block_count; block++) {
        if (bind_settings.basic_blocks[block] == address) {
            return block;
        }
    }
    return -1;
}
