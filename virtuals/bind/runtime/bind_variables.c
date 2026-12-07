/* BIND collection module: the function's inputs and outputs, and their JSON files. */
#include "bind.h"

#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cjson/cJSON.h>

BindArgSetting bind_arg_settings[BIND_MAX_ARGS];
size_t bind_arg_count;
BindRetSetting bind_ret_settings[BIND_MAX_ARGS];
size_t bind_ret_count;

const char *bind_value_type_name(BindValueType type) {
    switch (type) {
    case BIND_TYPE_FLOAT:
        return "float";
    case BIND_TYPE_DOUBLE:
        return "double";
    case BIND_TYPE_UINT32:
        return "uint32";
    case BIND_TYPE_UINT16:
        return "uint16";
    case BIND_TYPE_UINT8:
        return "uint8";
    case BIND_TYPE_UNKNOWN:
        break;
    }
    return "unknown";
}

static const char *pointer_kind_name(BindPointerKind kind) {
    switch (kind) {
    case BIND_POINTER_TRUE:
        return "true";
    case BIND_POINTER_FALSE:
        return "false";
    case BIND_POINTER_UNKNOWN:
        break;
    }
    return "unknown";
}

bool bind_is_integer_type(BindValueType type) {
    return type == BIND_TYPE_UINT32 || type == BIND_TYPE_UINT16 || type == BIND_TYPE_UINT8;
}

void bind_init_arg_setting(BindArgSetting *setting) {
    memset(setting, 0, sizeof(*setting));
    setting->location_type = BIND_LOCATION_REGISTER;
    setting->is_pointer = BIND_POINTER_UNKNOWN;
    setting->vtype = BIND_TYPE_UNKNOWN;
    setting->read_iter = -1;
    setting->defined_stage = -1;
}

void bind_init_ret_setting(BindRetSetting *setting) {
    memset(setting, 0, sizeof(*setting));
    setting->location_type = BIND_LOCATION_REGISTER;
    setting->vtype = BIND_TYPE_UNKNOWN;
    setting->defined_stage = -1;
}

void bind_copy_arg_setting(BindArgSetting *to, const BindArgSetting *from) {
    char name[BIND_MAX_NAME];
    int read_iter = to->read_iter;

    memcpy(name, to->name, sizeof(name));
    *to = *from;
    memcpy(to->name, name, sizeof(name));
    to->read_iter = read_iter;
}

uint32_t bind_integer_output_value(const BindRetSetting *setting, BindValue value) {
    if (setting->sz == 1 || setting->vtype == BIND_TYPE_UINT8) {
        return value.u32 & 0xFFu;
    }
    if (setting->sz == 2 || setting->vtype == BIND_TYPE_UINT16) {
        return value.u32 & 0xFFFFu;
    }
    return value.u32;
}

bool bind_is_memory_input_at(const BindArgSetting *setting, uint64_t address, size_t size) {
    return setting->location_type == BIND_LOCATION_MEMORY && setting->sz != 0 && size != 0
        && setting->addr == address && setting->sz == size;
}

int bind_find_pointer_input_of_block(unsigned long block_base, size_t pointer_size) {
    for (size_t index = 0; index < bind_arg_count; index++) {
        const BindArgSetting *setting = &bind_arg_settings[index];

        if (setting->is_pointer != BIND_POINTER_FALSE && setting->vtype == BIND_TYPE_UINT32
            && setting->value_count == 1 && setting->value_range[0].u32 == block_base
            && setting->sz == pointer_size) {
            return (int)index;
        }
    }
    return -1;
}

/* ------------------------------------------------------------------------ reading JSON */

static cJSON *parse_artifact(const char *artifact) {
    char *text = bind_read_artifact(artifact);
    cJSON *root;

    if (!text) {
        bind_fail("cannot read %s", artifact);
    }
    root = cJSON_Parse(text);
    free(text);
    if (!cJSON_IsObject(root)) {
        bind_fail("%s is not a JSON object", artifact);
    }
    return root;
}

static BindValueType value_type_of(const cJSON *entry, const char *name) {
    static const BindValueType types[] = {
        BIND_TYPE_UNKNOWN, BIND_TYPE_FLOAT, BIND_TYPE_DOUBLE,
        BIND_TYPE_UINT32, BIND_TYPE_UINT16, BIND_TYPE_UINT8,
    };
    const cJSON *type = cJSON_GetObjectItemCaseSensitive(entry, "type");

    if (!cJSON_IsString(type)) {
        return BIND_TYPE_UNKNOWN;
    }
    for (size_t index = 0; index < sizeof(types) / sizeof(types[0]); index++) {
        if (strcmp(type->valuestring, bind_value_type_name(types[index])) == 0) {
            return types[index];
        }
    }
    bind_fail("unsupported type '%s' of '%s'", type->valuestring, name);
}

/* A value of a settings file. A float may be written as text ("nan", "inf", "-inf"),
 * since JSON has no number for those. Returns false for a value the type cannot take. */
static bool read_value(const cJSON *item, BindValueType type, BindValue *value) {
    bool is_float = type == BIND_TYPE_FLOAT || type == BIND_TYPE_DOUBLE;
    double number;

    if (cJSON_IsString(item) && is_float) {
        number = strtod(item->valuestring, NULL);
    } else if (cJSON_IsNumber(item) && is_float) {
        number = item->valuedouble;
    } else if (cJSON_IsNumber(item) && bind_is_integer_type(type)) {
        value->u32 = (uint32_t)item->valueint;
        return true;
    } else {
        return false;
    }
    if (type == BIND_TYPE_FLOAT) {
        value->f = (float)number;
    } else {
        value->d = number;
    }
    return true;
}

/* The location and the size that input and output settings have in common. */
static void read_location(const cJSON *entry, BindValueType type, BindLocation *location,
                          char *reg, unsigned long *addr, size_t *sz) {
    const cJSON *reg_item = cJSON_GetObjectItemCaseSensitive(entry, "reg");
    const cJSON *addr_item = cJSON_GetObjectItemCaseSensitive(entry, "addr");
    const cJSON *size_item = cJSON_GetObjectItemCaseSensitive(entry, "size");

    if (cJSON_IsString(reg_item)) {
        snprintf(reg, BIND_MAX_REGISTER_NAME, "%s", reg_item->valuestring);
        *location = BIND_LOCATION_REGISTER;
    }
    if (cJSON_IsNumber(addr_item)) {
        *addr = (unsigned long)addr_item->valuedouble;
        *location = BIND_LOCATION_MEMORY;
    }
    if (cJSON_IsNumber(size_item)) {
        *sz = (size_t)size_item->valueint;
    } else {
        *sz = (type == BIND_TYPE_FLOAT || type == BIND_TYPE_UINT32) ? 4 : 0; /* 0: unknown */
    }
}

static BindPointerKind pointer_kind_of(const cJSON *entry, const char *name) {
    const cJSON *is_pointer = cJSON_GetObjectItemCaseSensitive(entry, "is_pointer");

    if (!cJSON_IsString(is_pointer) || strcmp(is_pointer->valuestring, "unknown") == 0) {
        return BIND_POINTER_UNKNOWN;
    }
    if (strcmp(is_pointer->valuestring, "true") == 0) {
        return BIND_POINTER_TRUE;
    }
    if (strcmp(is_pointer->valuestring, "false") == 0) {
        return BIND_POINTER_FALSE;
    }
    bind_fail("unsupported is_pointer value '%s' of '%s'", is_pointer->valuestring, name);
}

void bind_load_arg_settings(const char *artifact, BindArgSetting *settings, size_t *count) {
    cJSON *root = parse_artifact(artifact);
    size_t index = 0;

    for (const cJSON *entry = root->child; entry && index < BIND_MAX_ARGS;
         entry = entry->next, index++) {
        BindArgSetting *setting = &settings[index];
        const cJSON *range = cJSON_GetObjectItemCaseSensitive(entry, "value_range");
        const cJSON *concrete = cJSON_GetObjectItemCaseSensitive(entry, "concrete_value");

        bind_init_arg_setting(setting);
        snprintf(setting->name, sizeof(setting->name), "%s", entry->string);
        setting->vtype = value_type_of(entry, setting->name);
        read_location(entry, setting->vtype, &setting->location_type, setting->reg,
                      &setting->addr, &setting->sz);
        setting->is_pointer = pointer_kind_of(entry, setting->name);

        if (cJSON_IsArray(range)) {
            size_t size = (size_t)cJSON_GetArraySize(range);

            setting->value_count = size > 2 ? 2 : size;
            for (size_t end = 0; end < setting->value_count; end++) {
                if (!read_value(cJSON_GetArrayItem(range, (int)end), setting->vtype,
                                &setting->value_range[end])) {
                    BIND_LOG_WARN("%s: the value range of '%s' is ignored", artifact,
                                  setting->name);
                    setting->value_count = 0;
                    break;
                }
            }
        }
        if (concrete && !read_value(concrete, setting->vtype, &setting->concrete_value)) {
            BIND_LOG_WARN("%s: the concrete value of '%s' is ignored", artifact, setting->name);
        }
    }
    cJSON_Delete(root);
    *count = index;
}

void bind_load_ret_settings(const char *artifact, BindRetSetting *settings, size_t *count) {
    cJSON *root = parse_artifact(artifact);
    size_t index = 0;

    for (const cJSON *entry = root->child; entry && index < BIND_MAX_ARGS;
         entry = entry->next, index++) {
        BindRetSetting *setting = &settings[index];

        bind_init_ret_setting(setting);
        snprintf(setting->name, sizeof(setting->name), "%s", entry->string);
        setting->vtype = value_type_of(entry, setting->name);
        read_location(entry, setting->vtype, &setting->location_type, setting->reg,
                      &setting->addr, &setting->sz);
    }
    cJSON_Delete(root);
    *count = index;
}

/* ------------------------------------------------------------------------ writing JSON */

static cJSON *value_to_json(BindValue value, BindValueType type) {
    double number;

    switch (type) {
    case BIND_TYPE_FLOAT:
        number = value.f;
        break;
    case BIND_TYPE_DOUBLE:
        number = value.d;
        break;
    case BIND_TYPE_UINT32:
    case BIND_TYPE_UINT16:
    case BIND_TYPE_UINT8:
        return cJSON_CreateNumber(value.u32);
    default:
        return cJSON_CreateNull();
    }
    if (isfinite(number)) {
        return cJSON_CreateNumber(number);
    }
    /* cJSON writes a NaN or an infinity as null, which reads back as 0. */
    return cJSON_CreateString(isnan(number) ? "nan" : (number > 0 ? "inf" : "-inf"));
}

static void add_location(cJSON *object, BindLocation location, const char *reg,
                         unsigned long addr) {
    if (location == BIND_LOCATION_REGISTER) {
        cJSON_AddStringToObject(object, "reg", reg);
    } else {
        cJSON_AddNumberToObject(object, "addr", addr);
    }
}

static cJSON *arg_setting_to_json(const BindArgSetting *setting, bool with_values) {
    cJSON *object = cJSON_CreateObject();

    add_location(object, setting->location_type, setting->reg, setting->addr);
    cJSON_AddNumberToObject(object, "size", setting->sz);
    cJSON_AddStringToObject(object, "is_pointer", pointer_kind_name(setting->is_pointer));
    cJSON_AddStringToObject(object, "type", bind_value_type_name(setting->vtype));
    if (with_values) {
        cJSON *range = cJSON_AddArrayToObject(object, "value_range");

        for (size_t end = 0; end < setting->value_count; end++) {
            cJSON_AddItemToArray(range, value_to_json(setting->value_range[end], setting->vtype));
        }
        cJSON_AddItemToObject(object, "concrete_value",
                              value_to_json(setting->concrete_value, setting->vtype));
    }
    if (setting->location_type == BIND_LOCATION_MEMORY && setting->base_ptr_var_name[0] != '\0') {
        cJSON_AddStringToObject(object, "base_ptr_var_name", setting->base_ptr_var_name);
        cJSON_AddNumberToObject(object, "base_ptr_offset", setting->base_ptr_offset);
    }
    return object;
}

static void write_json_file(const char *path, cJSON *root) {
    char *text = cJSON_Print(root);
    FILE *file = text ? fopen(path, "w") : NULL;

    if (!file) {
        bind_fail("cannot write %s: %s", path, text ? strerror(errno) : "out of memory");
    }
    fprintf(file, "%s\n", text);
    fclose(file);
    cJSON_free(text);
    cJSON_Delete(root);
}

void bind_write_arg_settings(const char *path, const BindArgSetting *settings, size_t count,
                             bool with_values, BindArgFilter include) {
    cJSON *root = cJSON_CreateObject();

    for (size_t index = 0; index < count; index++) {
        if (!include || include(&settings[index])) {
            cJSON_AddItemToObject(root, settings[index].name,
                                  arg_setting_to_json(&settings[index], with_values));
        }
    }
    write_json_file(path, root);
}

void bind_write_ret_settings(const char *path, const BindRetSetting *settings, size_t count,
                             BindRetFilter include) {
    cJSON *root = cJSON_CreateObject();

    for (size_t index = 0; index < count; index++) {
        const BindRetSetting *setting = &settings[index];
        cJSON *object;

        if (include && !include(setting)) {
            continue;
        }
        object = cJSON_CreateObject();
        add_location(object, setting->location_type, setting->reg, setting->addr);
        cJSON_AddStringToObject(object, "type", bind_value_type_name(setting->vtype));
        cJSON_AddNumberToObject(object, "size", setting->sz);
        cJSON_AddItemToObject(root, setting->name, object);
    }
    write_json_file(path, root);
}

void bind_log_arg_settings(void) {
    for (size_t index = 0; index < bind_arg_count; index++) {
        const BindArgSetting *setting = &bind_arg_settings[index];

        if (setting->location_type == BIND_LOCATION_REGISTER) {
            BIND_LOG_DEBUG("input %zu '%s': %s in %s, size %zu, is_pointer %s", index,
                           setting->name, bind_value_type_name(setting->vtype), setting->reg,
                           setting->sz, pointer_kind_name(setting->is_pointer));
        } else {
            BIND_LOG_DEBUG("input %zu '%s': %s at 0x%lx, size %zu, is_pointer %s", index,
                           setting->name, bind_value_type_name(setting->vtype), setting->addr,
                           setting->sz, pointer_kind_name(setting->is_pointer));
        }
    }
}

/* ------------------------------------------------------------------- values in the guest */

void bind_write_input_value(const BindArgSetting *setting, BindValue value) {
    size_t size;

    if (setting->location_type == BIND_LOCATION_REGISTER) {
        int reg = bind_register_number_of(setting->reg);

        if (setting->vtype == BIND_TYPE_FLOAT) {
            bind_write_register_32(reg, value.u32);
        } else if (setting->vtype == BIND_TYPE_DOUBLE) {
            bind_write_double_register(reg, value.u64);
        } else if (setting->vtype == BIND_TYPE_UINT32) {
            bind_write_register_32(reg, value.u32);
        } else {
            bind_fail("input '%s': a register cannot hold type %s", setting->name,
                      bind_value_type_name(setting->vtype));
        }
        return;
    }

    switch (setting->vtype) {
    case BIND_TYPE_FLOAT:
    case BIND_TYPE_UINT32:
        size = 4;
        break;
    case BIND_TYPE_DOUBLE:
        size = 8;
        break;
    case BIND_TYPE_UINT16:
        size = 2;
        break;
    case BIND_TYPE_UINT8:
        size = 1;
        break;
    default:
        bind_fail("input '%s': memory cannot hold type %s", setting->name,
                  bind_value_type_name(setting->vtype));
    }
    virtual_write_memory(bind_context, setting->addr, size, &value);
}

BindValue bind_read_output_value(const BindRetSetting *setting) {
    BindValue value = {.u64 = 0};

    if (setting->location_type == BIND_LOCATION_MEMORY) {
        virtual_read_memory(bind_context, setting->addr, 4, &value);
        return value;
    }
    if (setting->vtype == BIND_TYPE_FLOAT || setting->vtype == BIND_TYPE_UINT32) {
        value.u32 = bind_read_register_32(bind_register_number_of(setting->reg));
    } else if (setting->vtype == BIND_TYPE_DOUBLE) {
        value.u64 = bind_read_double_register(bind_register_number_of(setting->reg));
    } else {
        bind_fail("output '%s': a register cannot hold type %s", setting->name,
                  bind_value_type_name(setting->vtype));
    }
    return value;
}
