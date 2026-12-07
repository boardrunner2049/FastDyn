/*
 * BIND collection module: its start, and the instrumentation of the firmware.
 *
 * The host side (host/preprocessor.py) turns one collection's input folder into files of
 * the module's artifact folder. This side reads them, lets the firmware's startup code
 * run, enters the function, and installs the callbacks that sample it.
 */
#include "bind.h"

#include <errno.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <fastdyn/arch/arm_v7m.h>

/* QEMU's call to leave the running translation block at once. Declared here, and weak, so
 * that libfastdyn.so still loads into a QEMU without it; the module then refuses to start. */
extern void qemu_plugin_vcpu_exit_tb_now(void) __attribute__((weak));

const VirtualContext *bind_context;

static bool startup_has_begun; /* the firmware's first instruction has run */
static size_t next_startup_step;

void bind_fail(const char *format, ...) {
    char message[1024];
    va_list arguments;

    va_start(arguments, format);
    vsnprintf(message, sizeof(message), format, arguments);
    va_end(arguments);
    virtual_log(bind_context, VIRTUAL_LOG_ERROR, "%s", message);
    exit(EXIT_FAILURE);
}

void bind_end_collection(void) {
    exit(EXIT_SUCCESS);
}

uint64_t bind_now_ms(void) {
    struct timespec now;

    clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint64_t)now.tv_sec * 1000 + (uint64_t)now.tv_nsec / 1000000;
}

/* Continue at `address` instead of after the running instruction. */
static void jump_to(uint32_t address) __attribute__((noreturn));

static void jump_to(uint32_t address) {
    virtual_write_register(bind_context, VIRTUAL_ARM_V7M_PC, address);
    /* A write of the program counter alone has no effect on the block that is running. */
    qemu_plugin_vcpu_exit_tb_now();
    abort(); /* not reached */
}

void bind_restart_function_from_entry(void) {
    jump_to(bind_settings.function_start);
}

/* ---------------------------------------------------------------------------- startup */

/*
 * The firmware starts at its reset handler, so that its startup code sets memory up
 * (initialised data, constructors) before the function runs. The startup steps then lead
 * to the function: each is one jump, taken the first time its address is reached, and
 * only after the step before it. A step may skip startup code that cannot run in the
 * emulated machine; the last one enters the function.
 */
static void begin_startup(unsigned int cpu_index, void *userdata) {
    const BindStartupStep *first = bind_settings.startup_steps;

    (void)cpu_index;
    (void)userdata;
    if (startup_has_begun) {
        return;
    }
    startup_has_begun = true;
    virtual_write_register(bind_context, VIRTUAL_ARM_V7M_SP, bind_settings.startup_stack_pointer);
    if (bind_settings.startup_step_count > 0 && first->at_reset) {
        next_startup_step = 1;
        jump_to(first->target);
    }
}

static void take_startup_step(unsigned int cpu_index, void *userdata) {
    size_t step = (size_t)(uintptr_t)userdata;

    (void)cpu_index;
    if (step == next_startup_step) {
        next_startup_step++;
        jump_to(bind_settings.startup_steps[step].target);
    }
}

/* ------------------------------------------------------------------- instrumentation */

/* Run `callback` each time before the instruction executes. All of the module's callbacks
 * may write registers, the program counter included. */
static void call_before_instruction(struct qemu_plugin_insn *insn,
                                    qemu_plugin_vcpu_udata_cb_t callback, uintptr_t data) {
    qemu_plugin_register_vcpu_insn_exec_cb(insn, callback, QEMU_PLUGIN_CB_RW_REGS, (void *)data);
}

/* Run `callback` after each memory access of the instruction. */
static void call_after_memory_access(struct qemu_plugin_insn *insn,
                                     qemu_plugin_vcpu_mem_cb_t callback, uintptr_t data) {
    qemu_plugin_register_vcpu_mem_cb(insn, callback, QEMU_PLUGIN_CB_RW_REGS, QEMU_PLUGIN_MEM_RW,
                                     (void *)data);
}

static qemu_plugin_vcpu_udata_cb_t callback_of_action(BindAction action) {
    switch (action) {
    case BIND_ACTION_START_FUNCTION_RUN:
        return bind_function_mode_start_run;
    case BIND_ACTION_CAPTURE_OUTPUTS:
        return bind_function_mode_capture_outputs;
    case BIND_ACTION_REPLAY_PATH_INPUTS:
        return bind_stage_mode_replay_path_inputs;
    case BIND_ACTION_START_STAGE_RUN:
        return bind_stage_mode_start_run;
    case BIND_ACTION_END_STAGE_RUN:
        return bind_stage_mode_end_run;
    }
    bind_fail("unknown trigger action %d", action);
}

/* The type of a memory input or output comes from the instruction that accesses it. */
static void install_memory_callback(struct qemu_plugin_tb *tb, size_t index,
                                    struct qemu_plugin_insn *insn, uint64_t address) {
    bool stage_mode = bind_settings.stage_mode;

    switch (bind_memory_access_of_instruction(tb, index)) {
    case BIND_INTEGER_MEMORY_ACCESS:
        call_after_memory_access(insn, stage_mode ? bind_stage_mode_handle_integer_access
                                                  : bind_function_mode_handle_integer_access,
                                 address);
        break;
    case BIND_FLOAT_MEMORY_ACCESS:
        call_after_memory_access(insn, stage_mode ? bind_stage_mode_handle_float_access
                                                  : bind_function_mode_handle_float_access,
                                 address);
        break;
    case BIND_CONVERTED_INTEGER_MEMORY_ACCESS:
        call_after_memory_access(insn, bind_stage_mode_handle_converted_integer_access, address);
        break;
    case BIND_NO_MEMORY_ACCESS:
        break;
    }
}

/* Called for every block of the firmware QEMU translates. The callbacks of one
 * instruction run in the order they are registered here, and before FastDyn's own, which
 * include the register updates (the jump from a return back to the function's entry). */
static void instrument_translated_block(qemu_plugin_id_t id, struct qemu_plugin_tb *tb) {
    const BindSettings *s = &bind_settings;
    size_t count = qemu_plugin_tb_n_insns(tb);

    (void)id;
    if (!startup_has_begun && count > 0) {
        call_before_instruction(qemu_plugin_tb_get_insn(tb, 0), begin_startup, 0);
    }

    for (size_t index = 0; index < count; index++) {
        struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, index);
        uint64_t address = qemu_plugin_insn_vaddr(insn);

        for (size_t step = 0; step < s->startup_step_count; step++) {
            if (!s->startup_steps[step].at_reset && s->startup_steps[step].address == address) {
                call_before_instruction(insn, take_startup_step, step);
            }
        }

        if (!s->stage_mode) {
            /* On every instruction of the firmware, not only the function's: a call that
             * never comes back runs outside it. */
            call_before_instruction(insn, bind_function_mode_count_instruction, 0);
            for (int block = 0; block < s->callee_block_count; block++) {
                if (s->callee_blocks[block] == address) {
                    call_before_instruction(insn, bind_function_mode_record_callee_block_entry,
                                            block);
                }
            }
        }

        if (address < s->function_start || address > s->function_end) {
            continue;
        }
        for (size_t number = 0; number < s->trigger_count; number++) {
            const BindTrigger *trigger = &s->triggers[number];

            if (trigger->address == address) {
                call_before_instruction(insn, callback_of_action(trigger->action), trigger->visit);
            }
        }
        if (s->stage_mode) {
            /* Only the stage's own instructions say what the stage reads and writes. */
            if (address >= s->stage_start && address < s->stage_end) {
                install_memory_callback(tb, index, insn, address);
            }
            continue;
        }
        for (int block = 0; block < s->basic_block_count; block++) {
            if (s->basic_blocks[block] == address) {
                call_before_instruction(insn, bind_function_mode_record_block_entry, block);
            }
        }
        install_memory_callback(tb, index, insn, address);
    }
}

/* ------------------------------------------------------------------------- time limit */

/* A collection that has no result by the time limit has none to wait for: the function
 * is never reached, or no run of it gives a sample. QEMU is asked to shut down, as by a
 * `timeout` around it. */
static void *stop_qemu_at_time_limit(void *unused) {
    struct timespec remaining = {
        .tv_sec = (time_t)bind_settings.time_limit_seconds,
        .tv_nsec = (long)((bind_settings.time_limit_seconds
                           - (double)(time_t)bind_settings.time_limit_seconds) * 1e9),
    };

    (void)unused;
    while (nanosleep(&remaining, &remaining) != 0 && errno == EINTR) {
    }
    BIND_LOG_WARN("no result after %g s: stopping QEMU", bind_settings.time_limit_seconds);
    kill(getpid(), SIGTERM);
    return NULL;
}

static void start_time_limit(void) {
    pthread_t thread;

    if (bind_settings.time_limit_seconds <= 0) {
        return;
    }
    if (pthread_create(&thread, NULL, stop_qemu_at_time_limit, NULL) != 0) {
        bind_fail("cannot start the time-limit thread");
    }
    pthread_detach(thread);
}

/* ------------------------------------------------------------------------------ start */

static int bind_initialize(const VirtualContext *ctx) {
    bind_context = ctx;
    if (!bind_load_settings()) {
        return 0; /* not enabled for this run */
    }
    if (!qemu_plugin_vcpu_exit_tb_now) {
        bind_fail("this QEMU has no qemu_plugin_vcpu_exit_tb_now(), which the module needs to "
                  "run a function again from a callback");
    }

    bind_load_arg_settings("rand_setting.json", bind_arg_settings, &bind_arg_count);
    bind_load_ret_settings("out_setting.json", bind_ret_settings, &bind_ret_count);
    bind_add_object_blocks_of_preset_inputs();
    if (bind_settings.stage_mode) {
        bind_stage_mode_load_inputs();
    } else {
        bind_function_mode_add_memory_outputs();
    }
    bind_log_arg_settings();

    bind_open_disassembler();
    bind_seed_random(bind_settings.has_seed, bind_settings.seed);
    for (size_t index = 0; index < bind_settings.register_update_count; index++) {
        const BindRegisterUpdate *update = &bind_settings.register_updates[index];

        if (!virtual_register_update(ctx, update->address, update->reg, update->value)) {
            bind_fail("cannot register the update of register %d at 0x%x", update->reg,
                      update->address);
        }
    }
    virtual_register_tb_translation_hook(ctx, instrument_translated_block);
    start_time_limit();

    if (bind_settings.stage_mode) {
        BIND_LOG_INFO("stage %u (0x%x-0x%x) of function 0x%x: %zu declared inputs, %zu declared "
                      "outputs", bind_settings.stage_number, bind_settings.stage_start,
                      bind_settings.stage_end, bind_settings.function_start, bind_arg_count,
                      bind_ret_count);
    } else {
        BIND_LOG_INFO("function 0x%x-0x%x: %zu inputs, %zu outputs, %d blocks, %d edges, %d "
                      "callee blocks", bind_settings.function_start, bind_settings.function_end,
                      bind_arg_count, bind_ret_count, bind_settings.basic_block_count,
                      bind_settings.edge_count, bind_settings.callee_block_count);
    }
    return 0;
}

VIRTUAL_PLUGIN("bind", bind_initialize);
