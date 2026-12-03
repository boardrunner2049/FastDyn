/* SPDX-License-Identifier: GPL-2.0-or-later */
.syntax unified
.cpu cortex-m4
.thumb
.fpu fpv4-sp-d16
.section .text,"ax"
.word 0x20002000, reset
.global reset
.thumb_func
reset:
    b init
.thumb_func
init:
    movs r0,#1
    adr r1, stdin_open
    bkpt 0xab
    ldr r1, =0x20000000    /* SYS_READ argument block */
    str r0, [r1]
    add r0, r1, #16
    str r0, [r1,#4]
    movs r0, #1
    str r0, [r1,#8]
    movs r0, #4
    adr r1, initialize
    bkpt 0xab
    ldr r1, =0x20000000
    movs r0, #6
    bkpt 0xab
    cmp r0, #0
    bne fail
    ldr r1, =0xe000ed88
    ldr r0, =0x00f00000
    str r0, [r1]
    dsb
    isb
    ldr r8, =0xa0000000
    vmsr fpscr,r8
    movs r4, #0
    movs r5, #0
    movs r6, #0
    ldr r7, =100000         /* warm the same three TBs */
    b source
.thumb_func
phase_end:
    cmp r6, #0
    bne finish
    movs r0, #4
    adr r1, ready
    bkpt 0xab
    ldr r1, =0x20000000
    movs r0, #6
    bkpt 0xab
    cmp r0, #0
    bne fail
    movs r6, #1
    movs r4, #0
    movs r5, #0
    ldr r7, =iter
    b source
.thumb_func
finish:
    ldr r0, =iter
    cmp r5,r0
    bne fail
    cmp r4,r5
    bne fail
    movs r0,#4
    adr r1,done
    bkpt 0xab
    ldr r1, =0x20000000
    movs r0, #6
    bkpt 0xab
    cmp r0, #0
    bne fail
    movs r0, #0x18
    ldr r1, =0x20026
    bkpt 0xab
.thumb_func
fail:
    movs r0,#4
    adr r1,failed
    bkpt 0xab
    movs r0, #0x18
    ldr r1, =0x20023
    bkpt 0xab
.balign 4
initialize: .asciz "TABLE-INIT\n"
.balign 4
ready: .asciz "LOOP-READY\n"
.balign 4
done: .asciz "LOOP-DONE\n"
.balign 4
failed: .asciz "LOOP-FAIL\n"
.balign 4
stdin_open: .word terminal,0,3
terminal: .asciz ":tt"
.ltorg
.balign 1024
.thumb_func
source:
    vmrs apsr_nzcv,fpscr
    mrs r1,apsr
    and r1,r1,#0xf0000000
    cmp r1,r8
    bne fail
    add.w r4,r4,#1
    add.w r5,r5,#1
    subs r7,#1
    bne source
    b phase_end
