/* SPDX-License-Identifier: GPL-2.0-or-later */
.syntax unified
.cpu cortex-m4
.fpu fpv4-sp-d16
.thumb
.section .text,"ax"
.word 0x20002000, reset
.rept 13
.word failed
.endr
.word systick

/* Two 128-byte result records in ordinary SRAM, below the guest stack. */
.equ RESULTS, 0x20000000
.equ FPCCR, 0xe000ef34

.global reset
.thumb_func
reset:
    ldr r0, =0xe000ed88
    ldr r1, =0x00f00000
    str r1, [r0]                /* Enable CP10 and CP11. */
    dsb
    isb
    ldr r5, =RESULTS
    bl trigger
after_cold:
    str sp, [r5, #84]
    adds r5, #128
    /* Make subsequent lazy writes observable before the second exception. */
    sub.w r0, sp, #0x48
    ldr r1, =0xdeadbeef
    mov r3, sp
fill:
    str r1, [r0], #4
    cmp r0, r3
    bne fill
    vmov.f32 s0, #1.25
    vmov.f32 s1, #-2.5
    ldr r0, =0x00400010
    vmsr fpscr, r0
    bl trigger
after_lazy:
    str sp, [r5, #84]
    vmov r0, s0
    str r0, [r5, #88]
    vmov r0, s1
    str r0, [r5, #92]
    vmrs r0, fpscr
    str r0, [r5, #96]

    /* Write a two-record receipt with the standard semihosting file interface. */
    movs r0, #1                 /* SYS_OPEN */
    adr r1, open_args
    bkpt 0xab
    cmp r0, #0
    blt failed
    ldr r1, =0x20000200
    str r0, [r1]
    ldr r2, =RESULTS
    str r2, [r1, #4]
    movw r2, #256
    str r2, [r1, #8]
    movs r0, #5                 /* SYS_WRITE */
    bkpt 0xab
    cmp r0, #0
    bne failed
    ldr r1, =0x20000200
    movs r0, #2                 /* SYS_CLOSE */
    bkpt 0xab
    cmp r0, #0
    bne failed
    ldr r1, =0x20026
    b finish
.thumb_func
failed:
    ldr r1, =0x20023
finish:
    movs r0, #0x18
    bkpt 0xab
.balign 4
open_args: .word filename, 5, filename_end - filename
filename: .ascii "lazy-frames.bin"
filename_end:
.balign 4

.thumb_func
trigger:
    str sp, [r5, #4]
    mrs r0, control
    str r0, [r5, #100]
    cpsid i
    ldr r0, =0xe000ed04
    ldr r1, =0x04000000          /* ICSR.PENDSTSET, a normal SysTick exception. */
    str r1, [r0]
    dsb
    cpsie i
thread_resume:
    isb
    bx lr

.thumb_func
systick:
    mov r12, lr                  /* Keep the architectural exception return. */
    str sp, [r5, #8]
    str lr, [r5, #12]
    ldr r0, =FPCCR
    ldr r1, [r0]
    str r1, [r5, #16]
    ldr r2, [r0, #4]             /* FPCAR. No guest instruction writes it. */
    str r2, [r5, #20]
    ldr r1, [sp, #24]
    str r1, [r5, #24]
    ldr r1, [sp, #28]
    str r1, [r5, #28]
    ldr r1, [sp, #20]
    str r1, [r5, #32]
    tst lr, #16
    bne call_scalar
    ldr r1, [r2]
    str r1, [r5, #36]
    ldr r1, [r2, #0x40]
    str r1, [r5, #40]
call_scalar:
    bl scalar_before_spill
after_scalar:
    str r0, [r5, #108]
    ldr r0, =FPCCR
    ldr r1, [r0]
    str r1, [r5, #44]
    str sp, [r5, #48]
    str lr, [r5, #52]
    vmov r1, s1
    str r1, [r5, #56]
    vmrs r1, fpscr
    str r1, [r5, #60]
    tst r12, #16
    bne end_handler
    ldr r1, [r2]
    str r1, [r5, #64]
    ldr r1, [r2, #4]
    str r1, [r5, #68]
    ldr r1, [r2, #0x40]
    str r1, [r5, #72]
end_handler:
    ldr r1, [sp, #24]
    str r1, [r5, #76]
    ldr r1, [sp, #20]
    str r1, [r5, #80]
    mrs r1, ipsr
    str r1, [r5, #104]
    movs r1, #1
    str r1, [r5]
    bx r12

/* Test exactly these linked instructions in the offline return verifier. */
.thumb_func
scalar_before_spill:
    vmov.f32 s0, #3.0
    ldr r0, =FPCCR
    ldr r0, [r0]                /* Observe the first FP access before the next one. */
    push {r4, lr}
    vpush {d2-d3}
    vmul.f32 s1, s0, s0
    vpop {d2-d3}
    pop {r4, pc}
.size scalar_before_spill, . - scalar_before_spill
.ltorg
