/* SPDX-License-Identifier: GPL-2.0-or-later */
.syntax unified
.cpu cortex-m4
.fpu fpv4-sp-d16
.thumb
.section .text,"ax"
.word 0x20002000, reset

.global reset
.thumb_func
reset:
    ldr r0, =0xe000ed88
    ldr r1, =0x00f00000
    str r1, [r0]
    dsb
    isb
    movs r2, #0
check:
    lsl.w r0, r2, #28
    vmsr fpscr, r0
    vmrs apsr_nzcv, fpscr
    mrs r1, apsr
    and r1, r1, #0xf0000000
    cmp r0, r1
    bne fail
    adds r2, #1
    cmp r2, #16
    bne check
    movs r0, #4
    adr r1, pass_msg
    bkpt 0xab
    ldr r1, =0x20026
    b exit_guest
fail:
    ldr r1, =0x20023
exit_guest:
    movs r0, #0x18
    bkpt 0xab
.balign 4
pass_msg: .asciz "helper-model-pass\n"
