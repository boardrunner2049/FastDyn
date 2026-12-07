/*
 * BIND collection module: declarations shared by its runtime sources.
 *
 * The module runs one function of the firmware again and again with sampled inputs. It
 * finds out at run time which memory the function reads, groups the runs by the path they
 * execute, and writes the inputs and outputs of every path, for formula recovery
 * (function mode). In stage mode it replays one known path and samples one stretch of it,
 * a stage, in the same way.
 *
 * One section per source file.
 */
#ifndef FASTDYN_VIRTUALS_BIND_H
#define FASTDYN_VIRTUALS_BIND_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#include <fastdyn_runtime.h>

/* ------------------------------------------------------------------------- bind_plugin.c */

extern const VirtualContext *bind_context;

#define BIND_LOG_DEBUG(...) virtual_log(bind_context, VIRTUAL_LOG_DEBUG, __VA_ARGS__)
#define BIND_LOG_INFO(...) virtual_log(bind_context, VIRTUAL_LOG_INFO, __VA_ARGS__)
#define BIND_LOG_WARN(...) virtual_log(bind_context, VIRTUAL_LOG_WARN, __VA_ARGS__)

/* Report an error and end QEMU with a failure status. */
void bind_fail(const char *format, ...) __attribute__((noreturn, format(printf, 1, 2)));
/* End QEMU after the results are written. */
void bind_end_collection(void) __attribute__((noreturn));
/* Abandon the running call and run the function again from its entry. */
void bind_restart_function_from_entry(void) __attribute__((noreturn));
uint64_t bind_now_ms(void);

/* ----------------------------------------------------------------------- bind_settings.c */

#define BIND_MAX_TRIGGERS 256
#define BIND_MAX_REGISTER_UPDATES 256
#define BIND_MAX_STARTUP_STEPS 64
#define BIND_MAX_BASIC_BLOCKS 1024
#define BIND_MAX_EDGES 4096

/* What the module does when the function reaches a trigger address. */
typedef enum {
    /* function mode */
    BIND_ACTION_START_FUNCTION_RUN, /* "randargs": at the function's entry */
    BIND_ACTION_CAPTURE_OUTPUTS,    /* "logrets": at a return of the function */
    /* stage mode */
    BIND_ACTION_REPLAY_PATH_INPUTS, /* "setargs": at the function's entry */
    BIND_ACTION_START_STAGE_RUN,    /* "randargs_sub_semantics": at the stage's start */
    BIND_ACTION_END_STAGE_RUN,      /* "logrets_sub_semantics": at an end of the stage */
} BindAction;

typedef struct {
    uint32_t address;
    BindAction action;
    /* Stage triggers: act only the visit-th time the address is reached within one call
     * (a stage inside a loop is one iteration of it); 0 means every time. */
    int visit;
} BindTrigger;

/* A register that gets a fixed value whenever an address is reached. */
typedef struct {
    uint32_t address;
    int reg;
    uint32_t value;
} BindRegisterUpdate;

/* One jump of the firmware's startup phase: from `address` to `target`, taken once. */
typedef struct {
    bool at_reset; /* taken at the firmware's first instruction; `address` is unused */
    uint32_t address;
    uint32_t target;
} BindStartupStep;

typedef struct {
    bool stage_mode;
    uint32_t function_start;
    uint32_t function_end; /* the function's last address; nothing after it is instrumented */
    /* stage mode: the stage's instructions are those in [stage_start, stage_end), and only
     * their memory accesses are looked at. stage_number is the stage's number on its path;
     * it names the inputs and outputs found in memory. */
    uint32_t stage_start;
    uint32_t stage_end;
    unsigned stage_number;

    BindTrigger triggers[BIND_MAX_TRIGGERS]; /* in the order they run at a shared address */
    size_t trigger_count;
    BindRegisterUpdate register_updates[BIND_MAX_REGISTER_UPDATES];
    size_t register_update_count;

    uint32_t startup_stack_pointer;
    BindStartupStep startup_steps[BIND_MAX_STARTUP_STEPS];
    size_t startup_step_count;

    uint32_t basic_blocks[BIND_MAX_BASIC_BLOCKS]; /* block starts of the function */
    int basic_block_count;
    uint32_t edge_sources[BIND_MAX_EDGES]; /* the function's control-flow edges, by block start */
    uint32_t edge_targets[BIND_MAX_EDGES];
    int edge_count;
    uint32_t callee_blocks[BIND_MAX_BASIC_BLOCKS]; /* callee block starts that count in a path */
    int callee_block_count;

    /* value ranges of inputs found at run time */
    int int_range[2];
    int demote_range[2]; /* of a pointer candidate that turns out to be an integer */
    float float_range[2];
    double double_range[2];

    bool special_values;       /* now and then sample a special float value (0, NaN, ...) */
    bool special_pass;         /* set one float input per run to special_pass_value */
    double special_pass_value;
    bool memory_outputs;       /* float fields of object arguments are outputs too */

    bool has_seed;
    uint64_t seed;
    unsigned long iteration_budget; /* 0: the time budget decides when to stop */
    double time_limit_seconds;      /* 0: no limit */
} BindSettings;

extern BindSettings bind_settings;

/* The text of a file of the module's artifact folder, or NULL when there is no such file. */
char *bind_read_artifact(const char *name);
/* Read settings.json from the module's artifact folder. Returns false when there is none:
 * the module is not enabled for this run. */
bool bind_load_settings(void);
/* Index of the function's block that starts at `address`, or -1. */
int bind_basic_block_index_of(uint32_t address);

/* ------------------------------------------------------------------------- bind_random.c */

void bind_seed_random(bool has_seed, uint64_t seed);
uint32_t bind_random_word(void);
float bind_random_float(float min, float max);
double bind_random_double(double min, double max);

/* ---------------------------------------------------------------------- bind_registers.c */

/* Single-precision register sN, as virtual_read_register() and this module number it. */
#define BIND_REGISTER_S0 26

/* Number of the register called `name` (r0-r15, sp, lr, pc, s0-s31, d0-d15). A double
 * register dN has the number of sN: the type of the value tells the two apart. */
int bind_register_number_of(const char *name);
uint32_t bind_read_register_32(int reg);
uint64_t bind_read_double_register(int reg);
/* Write a core register or sN. For sN the other half of its double register is kept. */
void bind_write_register_32(int reg, uint32_t value);
void bind_write_double_register(int reg, uint64_t value);

/* ---------------------------------------------------------------------- bind_variables.c */

#define BIND_MAX_NAME 32
#define BIND_MAX_REGISTER_NAME 8
#define BIND_MAX_ARGS 1000

typedef enum {
    BIND_LOCATION_REGISTER,
    BIND_LOCATION_MEMORY,
} BindLocation;

typedef enum {
    BIND_TYPE_UNKNOWN,
    BIND_TYPE_FLOAT,
    BIND_TYPE_DOUBLE,
    BIND_TYPE_UINT32,
    BIND_TYPE_UINT16,
    BIND_TYPE_UINT8,
} BindValueType;

typedef enum {
    BIND_POINTER_TRUE,
    BIND_POINTER_FALSE,
    BIND_POINTER_UNKNOWN,
} BindPointerKind;

typedef union {
    float f;
    double d;
    uint32_t u32; /* also holds the 8- and 16-bit integers */
    uint64_t u64;
} BindValue;

/* One input of the function: where it lives, its type, and how its values are sampled. */
typedef struct {
    char name[BIND_MAX_NAME];

    BindLocation location_type;
    char reg[BIND_MAX_REGISTER_NAME];
    unsigned long addr;
    size_t sz; /* bytes */

    BindPointerKind is_pointer;
    BindValueType vtype;
    BindValue value_range[2]; /* one value, or the two ends of a range */
    size_t value_count;

    int non_ptr_iters; /* runs in which a pointer candidate was not used as a pointer */
    BindValue concrete_value; /* the value of the current run */

    /* of a memory input: the pointer input whose object holds it ("sp" for the stack) */
    char base_ptr_var_name[BIND_MAX_NAME];
    int base_ptr_offset;

    int read_iter; /* the last run that read this memory input */

    /* stage mode */
    int defined_stage; /* of a definition: the stage that made it; -1 for a function input */
    int is_redefined;  /* of a definition: a later store replaced it */
    int numeric;       /* an integer the code converts to float: data, sampled like a float */
} BindArgSetting;

/* One output of the function. */
typedef struct {
    char name[BIND_MAX_NAME];

    BindLocation location_type;
    char reg[BIND_MAX_REGISTER_NAME];
    unsigned long addr;
    size_t sz;

    BindValueType vtype;
    BindValue concrete_value;

    /* A memory output re-reads the input field arg_settings[mirror_idx] at return. */
    bool is_mirror;
    size_t mirror_idx;

    /* stage mode */
    unsigned long written_time; /* order of the last store to the output within the stage */
    int defined_stage;          /* the stage that found the output; -1 when it was declared */
} BindRetSetting;

extern BindArgSetting bind_arg_settings[BIND_MAX_ARGS];
extern size_t bind_arg_count;
extern BindRetSetting bind_ret_settings[BIND_MAX_ARGS];
extern size_t bind_ret_count;

const char *bind_value_type_name(BindValueType type);
void bind_init_arg_setting(BindArgSetting *setting);
void bind_init_ret_setting(BindRetSetting *setting);

/* Read input or output settings from a JSON file of the module's artifact folder. */
void bind_load_arg_settings(const char *artifact, BindArgSetting *settings, size_t *count);
void bind_load_ret_settings(const char *artifact, BindRetSetting *settings, size_t *count);
/* Write the settings `include` accepts (all of them when it is NULL). `with_values` adds
 * each input's value range and current value. */
typedef bool (*BindArgFilter)(const BindArgSetting *setting);
typedef bool (*BindRetFilter)(const BindRetSetting *setting);
void bind_write_arg_settings(const char *path, const BindArgSetting *settings, size_t count,
                             bool with_values, BindArgFilter include);
void bind_write_ret_settings(const char *path, const BindRetSetting *settings, size_t count,
                             BindRetFilter include);
void bind_log_arg_settings(void);
/* Copy everything but the name. */
void bind_copy_arg_setting(BindArgSetting *to, const BindArgSetting *from);

bool bind_is_integer_type(BindValueType type);
/* The value of an integer output, cut to its size: an output in memory is read as 4 bytes. */
uint32_t bind_integer_output_value(const BindRetSetting *setting, BindValue value);
/* Is `setting` the memory input at exactly this address and size? */
bool bind_is_memory_input_at(const BindArgSetting *setting, uint64_t address, size_t size);
/* Index of the pointer input whose value is `block_base`, or -1. */
int bind_find_pointer_input_of_block(unsigned long block_base, size_t pointer_size);

/* Put `value` where the input lives; read an output from where it lives. */
void bind_write_input_value(const BindArgSetting *setting, BindValue value);
BindValue bind_read_output_value(const BindRetSetting *setting);

/* ------------------------------------------------------------------------ bind_objects.c */

/* The stack pointer every run of the function starts with. */
#define BIND_STACK_POINTER 0x21000600UL
/* An access below this address went through a NULL pointer. */
#define BIND_NULL_PAGE_LIMIT 0x1000

/* Reserve the next block of guest memory for the object a pointer input points to. */
uint32_t bind_allocate_object_block(size_t pointer_size, bool is_confirmed_pointer);
/* Treat the memory at `base` as the object of a pointer input, without reserving it. */
void bind_add_object_block(uint32_t base, size_t pointer_size, bool is_confirmed_pointer);
/* Index of the block that holds [address, address + size), or -1. */
int bind_find_object_block_of(uint32_t address, size_t size);
uint32_t bind_object_block_base(int block);
size_t bind_object_block_pointer_size(int block);
void bind_confirm_object_block(int block);
/* Make blocks of the objects the input settings already lay out. */
void bind_add_object_blocks_of_preset_inputs(void);

void bind_forget_stack_writes(void);
void bind_record_stack_write(uint64_t address, size_t size);
bool bind_stack_write_covers(uint64_t address, size_t size);
bool bind_is_stack_address(uint64_t address, size_t size);
bool bind_is_flash_address(uint64_t address, size_t size);

/* ----------------------------------------------------------------------- bind_path_log.c */

#define BIND_MAX_PATH_LENGTH 1024
#define BIND_MAX_SAMPLES_PER_PATH 100

/* The path of a result file, given relative to the module's artifact folder, and the file
 * opened for writing. Both end QEMU with an error when they fail. */
void bind_output_path(char *path, size_t size, const char *format, ...)
    __attribute__((format(printf, 3, 4)));
FILE *bind_open_output_file(const char *path);

void bind_forget_all_paths(void);
size_t bind_path_count(void);
/* Add the current run's inputs and outputs to the samples of the path it executed. */
void bind_record_sample(const uint64_t *path, size_t length, uint64_t read_signature);
/* Does every path have all its samples? */
bool bind_every_path_is_full(void);
/* Write the paths that have at least `min_samples` samples, and the calling interface. */
void bind_write_paths(size_t min_samples);

void bind_coverage_begin_run(void);
void bind_coverage_mark_block_entry(int block);
void bind_coverage_mark_recorded_path(const uint64_t *path, size_t length);
void bind_write_coverage(void);

/* ------------------------------------------------------------- bind_instruction_class.c */

typedef enum {
    BIND_NO_MEMORY_ACCESS,
    BIND_INTEGER_MEMORY_ACCESS,
    BIND_FLOAT_MEMORY_ACCESS,
    /* stage mode only: a load of an integer that the code then converts to float */
    BIND_CONVERTED_INTEGER_MEMORY_ACCESS,
} BindMemoryAccess;

void bind_open_disassembler(void);
/* How instruction `index` of the block under translation accesses memory. */
BindMemoryAccess bind_memory_access_of_instruction(struct qemu_plugin_tb *tb, size_t index);

/* ------------------------------------------------------------------ bind_function_mode.c */

void bind_function_mode_add_memory_outputs(void);
void bind_function_mode_start_run(unsigned int cpu_index, void *userdata);
void bind_function_mode_capture_outputs(unsigned int cpu_index, void *userdata);
void bind_function_mode_count_instruction(unsigned int cpu_index, void *userdata);
void bind_function_mode_record_block_entry(unsigned int cpu_index, void *userdata);
void bind_function_mode_record_callee_block_entry(unsigned int cpu_index, void *userdata);
void bind_function_mode_handle_integer_access(unsigned int cpu_index, qemu_plugin_meminfo_t info,
                                              uint64_t address, void *userdata);
void bind_function_mode_handle_float_access(unsigned int cpu_index, qemu_plugin_meminfo_t info,
                                            uint64_t address, void *userdata);

/* --------------------------------------------------------------------- bind_stage_mode.c */

void bind_stage_mode_load_inputs(void);
void bind_stage_mode_replay_path_inputs(unsigned int cpu_index, void *userdata);
/* `userdata` of the next two is the trigger's visit number. */
void bind_stage_mode_start_run(unsigned int cpu_index, void *userdata);
void bind_stage_mode_end_run(unsigned int cpu_index, void *userdata);
void bind_stage_mode_handle_integer_access(unsigned int cpu_index, qemu_plugin_meminfo_t info,
                                           uint64_t address, void *userdata);
void bind_stage_mode_handle_float_access(unsigned int cpu_index, qemu_plugin_meminfo_t info,
                                         uint64_t address, void *userdata);
void bind_stage_mode_handle_converted_integer_access(unsigned int cpu_index,
                                                     qemu_plugin_meminfo_t info,
                                                     uint64_t address, void *userdata);

#endif
