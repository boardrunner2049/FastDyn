/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Feed one byte at each marker. Only the middle loop is timed. */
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
    ldr r1, [r0]
    orr r1,r1,#0x00f00000
    str r1,[r0]
    dsb
    isb
    movs r0,#1
    adr r1,open_args
    bkpt 0xab
    ldr r1,=0x20000000
    str r0,[r1]
    add r0,r1,#16
    str r0,[r1,#4]
    movs r0,#1
    str r0,[r1,#8]
    movs r0,#4
    adr r1,init
    bkpt 0xab
    bl wait_input
    ldr r6,=0x0
    ldr r5,=0x40800000
    movs r7,#64
    bl loop
    movs r0,#4
    adr r1,ready
    bkpt 0xab
    bl wait_input
    ldr r7,=300000
    bl loop
    movs r0,#4
    adr r1,done
    bkpt 0xab
    bl wait_input
    movs r0,#0x18
    ldr r1,=0x20026
    bkpt 0xab
.thumb_func
loop:
    vmsr fpscr,r6
    vmov.f32 s3,#1.0
    vmov.f32 s4,#3.0
    vdiv.f32 s5,s3,s4
    vmov s2,r5
again:
    .ifdef MIXED_HELPERS
    mrs r0, psp
    .endif
    .rept 32
    vmov.f32 s1,#0.5
    vmul.f32 s0,s2,s1
    .endr
    subs r7,#1
    bne again
    vmrs r0,fpscr
    ldr r1,=0x10
    cmp r0,r1
    bne fail
    vmov r0,s0
    ldr r1,=0x40000000
    cmp r0,r1
    bne fail
    bx lr
.thumb_func
wait_input:
    ldr r1,=0x20000000
    movs r0,#6
    bkpt 0xab
    cbnz r0,fail
    bx lr
fail:
    movs r0,#4
    adr r1,failed
    bkpt 0xab
    movs r0,#0x18
    ldr r1,=0x20023
    bkpt 0xab
.balign 4
init: .asciz "TABLE-INIT\n"
.balign 4
ready: .asciz "LOOP-READY\n"
.balign 4
done: .asciz "LOOP-DONE\n"
.balign 4
failed: .asciz "LOOP-FAIL\n"
.balign 4
open_args: .word terminal,0,3
terminal: .asciz ":tt"
.ltorg
