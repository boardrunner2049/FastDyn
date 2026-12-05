/* SPDX-License-Identifier: GPL-2.0-or-later */
.syntax unified
.cpu cortex-m4
.ifdef FP_CALL
.fpu fpv4-sp-d16
.endif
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
.ifdef FP_CALL
    ldr r0, =0xe000ed88          /* Full CP10/CP11 access. */
    ldr r1, =0x00f00000
    str r1, [r0]
    dsb
    isb
    movs r0, #0
    vmsr fpscr, r0
.ifdef FP_CONVERT
    mvn r0, #6
    vmov s0, r0
    ldr r0, =0x81000001
    vmov s1, r0
.else
    vmov.f32 s0, #1.0
    vmov.f32 s1, #3.0
.endif
.endif
    movs r4, #128
    movs r5, #0
    movs r7, #0
    mov r8, r7
    mov r9, r7
    mov r10, r7
    /* Translate a RAM function so that writing it later must invalidate it. */
    ldr r6, =0x20010000
    ldr r2, =0x47702001          /* MOVS r0,#1 ; BX LR */
    str r2, [r6]
    adds r0, r6, #1
    blx r0
.ifdef DIRECT_BRANCH
    mov r12, lr
.endif
    cmp r0, #1
    bne fail
    ldr r11, =0x20006000
    ldr r6, =0x20005000
    movs r2, #42
    ldr r0, =0xe000e010
.ifdef PRESERVE_MEMORY_LAYOUT
    movs r1, #131              /* Sample full public execution on the dirty-write iteration. */
.else
    movs r1, #127
.endif
 .ifdef NO_ICOUNT
    ldr r1, =1000000          /* Wall-clock run: avoid a timer interrupt storm. */
 .endif
    str r1, [r0, #4]
    str r1, [r0, #8]
    movs r1, #7
    str r1, [r0]
    b .Lmemory_entry

.thumb_func
systick:
    add r8, #1
    ldr r0, [sp, #24]
    ror r9, r9, #5
    eor r9, r9, r0
    bx lr
.ltorg

.balign 1024
.ifdef PAGE_FALLTHROUGH
    .space 1024 - 12            /* Four instructions end exactly at the next guest page. */
.endif
.ifdef PRIVATE_FRONTIER
.thumb_func
frontier_leaf:
    bx lr
.thumb_func
frontier_gate:
.Lmemory_entry:
    bl frontier_leaf
.else
.Lmemory_entry:
.endif
.thumb_func
source:
    ldr.w r1, [r11]
access:
    str r2, [r6]
    add.w r7, r7, #1
.ifdef FP_CALL
.ifdef FP_CONVERT
    vcvt.f32.s32 s4, s0
    vcvt.f32.u32 s5, s1
    vcvt.s32.f32 s2, s4
    vcvt.u32.f32 s3, s5
.else
.ifdef FP_SPECIALIZED
    vmov.f32 s0, #1.0           /* TCG sees a constant first operand within this TB. */
.endif
    vdiv.f32 s2, s0, s1
    vadd.f32 s2, s2, s1
    vsub.f32 s2, s2, s1
    vmul.f32 s2, s2, s1
.ifdef FP_SPILLS
    /* Keep the VFP result live across the guest store, as in ArduCopter. */
    vstr s2, [sp, #12]
    vmov.f32 s15, s2
.endif
.endif
.endif
.ifdef PRESERVE_MEMORY_LAYOUT
    /* Seven guest search rows fill the natural interval before the next TB. */
    .rept 7
    nop
    .endr
.endif
.ifdef PAGE_FALLTHROUGH
    nop
.thumb_func
target:
    adds r5, #1
    b.w returned
.else
.ifdef DIRECT_BRANCH
.ifdef CONDITIONAL_BRANCH
    tst.w r7, #1
    beq.w target
alternate:
    ldr r0, =0x20003000
    ldr r3, [r0]
    adds r3, #1
    str r3, [r0]
.endif
    b.w target
.else
    bl target
.endif
.endif
returned:
.ifdef FP_CALL
.ifdef FP_SPILLS
    vmov r3, s15
    vmov r0, s2
    cmp r0, r3
    bne fail
    ldr r3, [sp, #12]
    cmp r0, r3
    bne fail
.endif
    vmrs r0, fpscr               /* Observe the thread's flags before exception entry. */
    and r0, r0, #0x1f
    cmp r0, #0x10
    bne fail
.endif
.ifdef DIRECT_BRANCH
    cmp lr, r12                 /* The branch must preserve the live return address. */
    bne fail
.endif
    cmp r10, #1
    beq dual_cold
    cmp r10, #2
    beq write_device
    cmp r10, #3
    beq revoke
    cmp r1, #0
    bne fail
    ldr r0, [r6]
    cmp r0, #42
    bne fail
    subs r4, #1
    bne .Lmemory_entry
    cmp r5, #128
    bne fail
    cmp r7, r5
    bne fail
 .ifndef NO_ICOUNT
    cmp r8, #2
    blo fail
 .endif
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
    b .Lmemory_entry

dual_cold:
    /* The same hot caller must return from two soft-MMU helpers this time. */
    ldr r11, =rom_word
    ldr r6, =0x20010000
    ldr r2, =0x47702002
    movs r0, #2
    mov r10, r0
.ifdef FP_CALL
    /* Cross the pending icount deadline before entering the full eight-instruction caller. */
    .rept 10
    nop
    .endr
.endif
    b .Lmemory_entry
write_device:
    ldr r0, =0x35792468
    cmp r1, r0
    bne fail
    adds r0, r6, #1
    blx r0
.ifdef DIRECT_BRANCH
    mov r12, lr                 /* Deliberately change the incoming LR on the same TB. */
.endif
    cmp r0, #2                  /* SMC forced fresh translation of RAM code. */
    bne fail
    ldr r6, =0xe000e014
    ldr r2, =0xabcde
    movs r0, #3
    mov r10, r0
    b .Lmemory_entry
revoke:
.ifdef MEMORY_SPECIALIZED
    /* Replay can request MPU activation after the same chain has warmed. */
    ldr r0, =0x20000004
    ldr r0, [r0]
    cmp r0, #2
    bne check_activation
    ldr r0, =0xe000ed94
    movs r1, #5                /* Enable privileged background mapping, then disable. */
    str r1, [r0]
    movs r1, #0
    str r1, [r0]
    movs r0, #0
check_activation:
    cbnz r0, activate_mpu
    adr r1, pass_msg
    b report
activate_mpu:
.endif
    ldr r0, [r6]                /* SysTick reload register readback. */
    cmp r0, r2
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
    b .Lmemory_entry

.thumb_func
memfault:
.ifdef CONDITIONAL_BRANCH
    ldr r0, =0x20003000
    ldr r1, [r0]
    cmp r1, #66                 /* The original same-page exit handled the odd iterations. */
    bne fail
.endif
    cmp r5, #131                /* Increment and call follow the faulting store. */
    bne fail
    cmp r7, r5
    bne fail
    ldr r0, [sp, #24]
    ldr r1, =access
    bic r1, r1, #1
    cmp r0, r1
    bne fail
    ldr r0, [sp, #4]            /* The preceding load committed before the fault. */
    ldr r1, =0x35792468
    cmp r0, r1
    bne fail
    ldr r0, [sp, #20]
.ifdef DIRECT_BRANCH
    mov r1, r12
.else
    ldr r1, =returned+1
.endif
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
.ifdef FP_CALL
    vmov r0, s2
.ifdef FP_CONVERT
    cmn r0, #7
    bne fail
    vmov r0, s3
    ldr r1, =0x81000000
.else
    ldr r1, =0x3f7ffffc
.endif
    cmp r0, r1
    bne fail
.endif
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
.ifndef PAGE_FALLTHROUGH
.thumb_func
target:
    adds r5, #1
.ifdef DIRECT_BRANCH
    b.w returned
.endif
.endif
witness_target:
    bx lr

.balign 1024
.thumb_func
witness:
.ifdef DIRECT_BRANCH
    bl witness_target
.else
    bl target
.endif
    b start

.balign 1024
rom_word: .word 0x35792468
