/* SPDX-License-Identifier: GPL-2.0-or-later */
.syntax unified
.cpu cortex-m4
.thumb
.section .text,"ax"
.word 0x20002000, reset, fail, fail, memfault
.rept 10
.word fail
.endr
.word systick

.global reset
.thumb_func
reset:
    b witness

.thumb_func
start:
    movs r4, #128
    movs r5, #0
    movs r7, #0
    mov r8, r7
    mov r9, r7
    mov r10, r7
    ldr r6, =0x20005000
    ldr r0, =0xe000e010
    movs r1, #127
    str r1, [r0, #4]
    str r1, [r0, #8]
    movs r1, #7
    str r1, [r0]
    b source

.thumb_func
systick:
    add r8, #1
    ldr r0, [sp, #24]
    ror r9, r9, #5
    eor r9, r9, r0
    bx lr
.ltorg

.balign 1024
.thumb_func
source:
    ldr r2, [r6]
    add.w r7, r7, #1
    add.w r2, r2, #7
    bl target
returned:
    cmp r10, #1
    beq fresh_rom
    cmp r10, #2
    beq read_cpuid
    cmp r10, #3
    beq revoke
    cmp r2, #7
    bne fail
    subs r4, #1
    bne source
    cmp r5, #128
    bne fail
    cmp r7, r5
    bne fail
    cmp r8, #2
    blo fail
    ldr r0, =0xe000e010
    movs r1, #0
    str r1, [r0]

    /* The debugger resumes the same cached source with a data watchpoint. */
    ldr r3, =0x20000000
    ldr r0, [r3]
    cbz r0, after_debug
    adr r1, ready_msg
    movs r0, #4
    bkpt 0xab
wait_debugger:
    ldr r0, [r3]
    cbnz r0, wait_again
    b after_debug
wait_again:
    b wait_debugger

after_debug:
    movs r0, #1
    mov r10, r0
    b source

fresh_rom:
    cmp r2, #7
    bne fail
    /* First data translation of this ROM page, after the link is hot. */
    ldr r6, =rom_word
    movs r0, #2
    mov r10, r0
    b source
read_cpuid:
    ldr r0, =0x3579246f         /* ROM word plus the source's seven. */
    cmp r0, r2
    bne fail
    ldr r6, =0xe000ed00         /* CPUID is a real MMIO read. */
    movs r0, #3
    mov r10, r0
    b source
revoke:
    subs r2, #7
    ubfx r2, r2, #4, #12
    movw r0, #0xc24             /* Cortex-M4 CPUID.PARTNO */
    cmp r2, r0
    bne fail
    ldr r0, =0xe000ed24
    ldr r1, =0x00010000         /* Enable MemManage faults. */
    str r1, [r0]
    ldr r0, =0xe000ed98
    movs r1, #0
    str r1, [r0]
    ldr r6, =0x20005000
    str r6, [r0, #4]
    movs r1, #0x13              /* MPU region enabled, 1 KiB, no access. */
    str r1, [r0, #8]
    movs r1, #5
    str r1, [r0, #-4]
    dsb
    isb
    b source

.thumb_func
memfault:
    cmp r5, #131                /* Neither prefix nor callee ran on denial. */
    bne fail
    cmp r7, r5
    bne fail
    ldr r0, [sp, #24]
    ldr r1, =source
    bic r1, r1, #1
    cmp r0, r1
    bne fail
    ldr r0, [sp, #20]
    ldr r1, =returned+1
    cmp r0, r1
    bne fail
    ldr r0, =0xe000ed28
    ldr r1, [r0]
    and r1, r1, #0x82           /* MMARVALID and DACCVIOL */
    cmp r1, #0x82
    bne fail
    ldr r1, [r0, #12]           /* MMFAR */
    cmp r1, r6
    bne fail
    adr r1, pass_msg
    b report
.thumb_func
fail:
    adr r1, fail_msg
report:
    movs r0, #4
    bkpt 0xab
    movs r0, #0x18
    ldr r1, =0x20026
    bkpt 0xab
.balign 4
pass_msg: .asciz "scopt-multi-bl-pass\n"
.balign 4
fail_msg: .asciz "scopt-multi-bl-fail\n"
.balign 4
ready_msg: .asciz "scopt-multi-bl-debug-ready\n"
.ltorg

.balign 1024
.thumb_func
target:
    adds r5, #1
    bx lr

.balign 1024
.thumb_func
witness:
    bl target
    b start

.balign 1024
rom_word: .word 0x35792468
