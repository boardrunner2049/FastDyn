/*
 * BIND collection module: the guest memory behind the function's pointers.
 *
 * For every pointer input, and every pointer field of an object, the module invents the
 * object it points to: a block of guest memory whose start is the pointer's value. A
 * field the function reads through the pointer lives at its offset inside that block.
 */
#include "bind.h"

#include <stdio.h>

/* Size of one block. The settings a caller's analysis writes lay their objects out in
 * blocks of this size from OBJECT_ARENA_BASE on, so both sides must agree on the two. */
#define OBJECT_BLOCK_SIZE 4096
#define OBJECT_ARENA_BASE 0x30000020UL
#define MAX_OBJECT_BLOCKS 1000

/* How far from the entry stack pointer an address still counts as the function's stack. */
#define STACK_REACH 1024
#define MAX_STACK_WRITES BIND_MAX_ARGS

/* Where the firmware's code and constants are. */
#define FLASH_BASE 0x08000000UL
#define FLASH_SIZE (2 * 1024 * 1024)

typedef struct {
    uint32_t base;
    size_t pointer_size; /* size of the pointer that points to the block */
    bool is_confirmed_pointer;
} ObjectBlock;

typedef struct {
    uint64_t address;
    size_t size;
} StackWrite;

static ObjectBlock object_blocks[MAX_OBJECT_BLOCKS];
static size_t object_block_count;
static uint32_t next_object_block = OBJECT_ARENA_BASE;

static StackWrite stack_writes[MAX_STACK_WRITES]; /* of the running call */
static size_t stack_write_count;

void bind_add_object_block(uint32_t base, size_t pointer_size, bool is_confirmed_pointer) {
    if (object_block_count >= MAX_OBJECT_BLOCKS) {
        bind_fail("more than %d object blocks", MAX_OBJECT_BLOCKS);
    }
    object_blocks[object_block_count++] = (ObjectBlock) {
        .base = base,
        .pointer_size = pointer_size,
        .is_confirmed_pointer = is_confirmed_pointer,
    };
}

uint32_t bind_allocate_object_block(size_t pointer_size, bool is_confirmed_pointer) {
    uint32_t base = next_object_block;

    bind_add_object_block(base, pointer_size, is_confirmed_pointer);
    next_object_block += OBJECT_BLOCK_SIZE;
    return base;
}

int bind_find_object_block_of(uint32_t address, size_t size) {
    int found = -1;

    /* Blocks can overlap when a pointer's value was not allocated here (a constant read
     * from flash): the block that starts closest below the address is the one. */
    for (size_t block = 0; block < object_block_count; block++) {
        uint32_t base = object_blocks[block].base;

        if (address >= base && address + size <= base + OBJECT_BLOCK_SIZE
            && (found < 0 || base > object_blocks[found].base)) {
            found = (int)block;
        }
    }
    return found;
}

uint32_t bind_object_block_base(int block) {
    return object_blocks[block].base;
}

size_t bind_object_block_pointer_size(int block) {
    return object_blocks[block].pointer_size;
}

void bind_confirm_object_block(int block) {
    object_blocks[block].is_confirmed_pointer = true;
}

static bool has_object_block_at(uint32_t base) {
    for (size_t block = 0; block < object_block_count; block++) {
        if (object_blocks[block].base == base) {
            return true;
        }
    }
    return false;
}

static bool is_arena_block_base(unsigned long address) {
    return address >= OBJECT_ARENA_BASE && (address - OBJECT_ARENA_BASE) % OBJECT_BLOCK_SIZE == 0;
}

/* Input settings can come with objects already laid out: pointer inputs with a block's
 * address as their value, and memory inputs inside those blocks. That happens for a
 * function that passes an object on to a callee whose fields are known from the callee's
 * own analysis. */
void bind_add_object_blocks_of_preset_inputs(void) {
    /* Blocks found at run time must not overlap a block the settings use. */
    for (size_t index = 0; index < bind_arg_count; index++) {
        const BindArgSetting *setting = &bind_arg_settings[index];

        if (setting->location_type == BIND_LOCATION_MEMORY && setting->addr >= OBJECT_ARENA_BASE) {
            unsigned long block_end = OBJECT_ARENA_BASE + OBJECT_BLOCK_SIZE
                + (setting->addr - OBJECT_ARENA_BASE) / OBJECT_BLOCK_SIZE * OBJECT_BLOCK_SIZE;

            if (block_end > next_object_block) {
                next_object_block = (uint32_t)block_end;
            }
        }
    }

    for (size_t index = 0; index < bind_arg_count; index++) {
        const BindArgSetting *pointer = &bind_arg_settings[index];
        unsigned long base;

        if (pointer->vtype != BIND_TYPE_UINT32 || pointer->is_pointer != BIND_POINTER_TRUE
            || pointer->value_count != 1 || !is_arena_block_base(pointer->value_range[0].u32)) {
            continue;
        }
        base = pointer->value_range[0].u32;
        /* Without its block, the function's own access to another field of the object
         * would count as an access outside every object. */
        if (!has_object_block_at((uint32_t)base) && object_block_count < MAX_OBJECT_BLOCKS) {
            bind_add_object_block((uint32_t)base, pointer->sz ? pointer->sz : 4, true);
        }
        if (base + OBJECT_BLOCK_SIZE > next_object_block) {
            next_object_block = (uint32_t)(base + OBJECT_BLOCK_SIZE);
        }

        /* The settings do not say which object a preset field belongs to, and the calling
         * interface needs it. */
        for (size_t field_index = 0; field_index < bind_arg_count; field_index++) {
            BindArgSetting *field = &bind_arg_settings[field_index];
            size_t field_size = field->sz ? field->sz : 4;

            if (field->location_type == BIND_LOCATION_MEMORY && field->base_ptr_var_name[0] == '\0'
                && field->addr >= base && field->addr + field_size <= base + OBJECT_BLOCK_SIZE) {
                snprintf(field->base_ptr_var_name, sizeof(field->base_ptr_var_name), "%s",
                         pointer->name);
                field->base_ptr_offset = (int)(field->addr - base);
            }
        }
    }
}

void bind_forget_stack_writes(void) {
    stack_write_count = 0;
}

void bind_record_stack_write(uint64_t address, size_t size) {
    /* A loop that stores to the same slots must not fill the list. */
    if (bind_stack_write_covers(address, size)) {
        return;
    }
    if (stack_write_count >= MAX_STACK_WRITES) {
        bind_fail("more than %d stack writes in one call", MAX_STACK_WRITES);
    }
    stack_writes[stack_write_count++] = (StackWrite) {.address = address, .size = size};
}

/* Did an earlier write of the running call cover this read? A write counts when it holds
 * the bytes read, not only when it has the same address and size: half of an 8-byte write
 * is just as defined. */
bool bind_stack_write_covers(uint64_t address, size_t size) {
    for (size_t index = 0; index < stack_write_count; index++) {
        const StackWrite *write = &stack_writes[index];

        if (write->address <= address && address + size <= write->address + write->size) {
            return true;
        }
    }
    return false;
}

bool bind_is_stack_address(uint64_t address, size_t size) {
    return address + size >= BIND_STACK_POINTER - STACK_REACH
        && address <= BIND_STACK_POINTER + STACK_REACH;
}

bool bind_is_flash_address(uint64_t address, size_t size) {
    return address + size >= FLASH_BASE && address <= FLASH_BASE + FLASH_SIZE;
}
