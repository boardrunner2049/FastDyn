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
    ldr r0, =0xe000e010         /* SysTick on the processor clock */
    movs r1, #127
    str r1, [r0, #4]
    str r1, [r0, #8]
    movs r1, #7
    str r1, [r0]
    .ifdef SCOPT_PURE_STATIC
    ldr lr, =returned+1          /* The non-linking exit must preserve the live LR. */
    .endif
    b source

.thumb_func
systick:
    add r8, #1
    ldr r0, [sp, #24]
    ror r9, r9, #5
    eor r9, r9, r0              /* Rolling checksum of interrupted PCs. */
    bx lr
.ltorg

.balign 1024
.ifndef SCOPT_PAGE_FALLTHROUGH
.thumb_func
source:
    adds r7, #1
    mov r2, r7
    nop
call:
    .ifdef SCOPT_PURE_STATIC
    b.w target
    .else
    bl target
    .endif
.endif
returned:
    subs r4, #1
    bne source
    cmp r5, #128
    bne fail
    cmp r2, r5
    bne fail
    cmp r8, #2                  /* Multiple icount deadlines expired. */
    blo fail
    ldr r0, =0xe000e010
    movs r1, #0
    str r1, [r0]

    /* The debugger sets this RAM word at reset and clears it after
     * installing a breakpoint. The ordinary capture passes through. */
    ldr r3, =0x20000000
    ldr r0, [r3]
    cbz r0, revoke
    adr r1, ready_msg
    movs r0, #4
    bkpt 0xab
wait_debugger:
    ldr r0, [r3]
    cmp r0, #1
    beq wait_debugger
    /* Re-enter the warm edge one last time under the debugger. */
    subs r5, #1
    subs r7, #1
    movs r4, #1
    b source

revoke:
    ldr r0, =0xe000ed24         /* SHCSR.MEMFAULTENA */
    ldr r1, =0x00010000
    str r1, [r0]
    ldr r0, =0xe000ed98         /* MPU region 0 covers target's 1 KiB. */
    movs r1, #0
    str r1, [r0]
    ldr r1, =target
    bic r1, r1, #1
    str r1, [r0, #4]
    ldr r1, =0x13000013         /* XN, full data access, enabled */
    str r1, [r0, #8]
    movs r1, #5
    str r1, [r0, #-4]
    dsb
    isb
    b source

.thumb_func
memfault:
    cmp r5, #128                /* Callee never ran after XN. */
    bne fail
    cmp r7, #129                /* Prefix ran, including on the faulting call. */
    bne fail
    ldr r0, [sp, #24]
    ldr r1, =target
    bic r1, r1, #1
    cmp r0, r1
    bne fail
    ldr r0, [sp, #20]           /* Stacked LR is the Thumb continuation. */
    ldr r1, =returned+1
    cmp r0, r1
    bne fail
    ldr r0, =0xe000ed28
    ldr r0, [r0]
    tst r0, #1                  /* CFSR.IACCVIOL */
    beq fail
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
.ifdef SCOPT_PAGE_FALLTHROUGH
    .space 1016
.thumb_func
source:
    adds r7, #1
    mov r2, r7
    nop
    nop                         /* The next instruction lies on the target page. */
.endif
.thumb_func
target:
    adds r5, #1
    bx lr

.balign 1024
.thumb_func
witness:
    bl target
    b start
