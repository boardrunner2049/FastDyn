/* SPDX-License-Identifier: GPL-2.0-or-later */
/* A low IRQ preempts a disabled, active high IRQ. HIGH is an external line. */
.syntax unified
.cpu cortex-m4
.thumb
.section .text,"ax"
.word 0x20008000, reset
.rept 14
.word fail
.endr
.word low
.rept HIGH-1
.word fail
.endr
.word high
.equ ICSR, 0xe000ed04
.equ ISER, 0xe000e100
.equ ICER, 0xe000e180
.equ ISPR, 0xe000e200
.equ ICPR, 0xe000e280
.equ IABR, 0xe000e300
.equ IPR, 0xe000e400
.equ STIR, 0xe000ef00
.equ FLAG, 0x20000004
.equ GATE, 0x20000000
.equ HIBIT, 1 << (HIGH % 8)
.equ BYTE, HIGH / 8

.macro addr address
    ldr r1, =\address
.endm
.macro verify_pending id
    addr ICSR
    ldr r3, [r1]
    ubfx r2, r3, #12, #9
    ldr r0, =\id
    cmp r0, r2
    bne fail
.endm
.macro mark text
    movs r0, #4
    ldr r1, =\text
    bkpt 0xab
.endm
.global reset
.thumb_func
reset:
    cpsid i
    movs r0, #0
    addr GATE
    str r0, [r1]
    addr FLAG
    str r0, [r1]
    /* Disabled line 0 must still be observable in ICSR.ISRPENDING. */
    movs r0, #1
    addr ISPR
    str r0, [r1]
    verify_pending 0
    tst.w r3, #(1 << 22)
    beq fail
    addr ISER
    movs r0, #1
    strb r0, [r1]
    verify_pending 16
    movs r0, #1
    addr ICPR
    strb r0, [r1]
    verify_pending 0
    /* Software-trigger a disabled high line, then enable it with a byte write. */
    addr STIR
    ldr r0, =HIGH
    str r0, [r1]
    verify_pending 0
    tst.w r3, #(1 << 22)
    beq fail
    addr (IPR + HIGH)
    movs r0, #0x80
    strb r0, [r1]
    addr (ISER + BYTE)
    movs r0, #HIBIT
    strb r0, [r1]
    verify_pending (16 + HIGH)
    cpsie i
    dsb
    isb
    addr FLAG
    ldr r0, [r1]
    cmp r0, #2
    bne fail
    verify_pending 0
    tst.w r3, #(1 << 11)
    beq fail
    addr (IABR + BYTE)
    ldrb r0, [r1]
    tst r0, #HIBIT
    bne fail
    mark passed
    movs r0, #0x18
    ldr r1, =0x20026
    bkpt 0xab

.thumb_func
high:
    /* Disabling this IRQ in its handler must preserve the active bit. */
    addr ICSR
    ldr r3, [r1]
    ubfx r2, r3, #0, #9
    ldr r0, =(16 + HIGH)
    cmp r0, r2
    bne fail
    tst.w r3, #(1 << 11)
    beq fail
    addr (ICER + BYTE)
    movs r0, #HIBIT
    strb r0, [r1]
    addr (ISER + BYTE)
    ldrb r0, [r1]
    tst r0, #HIBIT
    bne fail
    addr (IABR + BYTE)
    ldrb r0, [r1]
    tst r0, #HIBIT
    beq fail
.ifdef MIGRATE
    /* The host migrates this state and then releases the destination. */
    mark ready
    addr GATE
1: ldr r0, [r1]
    cmp r0, #1
    bne 1b
.endif
    movs r0, #1
    addr ISPR
    str r0, [r1]
    dsb
    isb
    addr FLAG
    ldr r0, [r1]
    cmp r0, #1
    bne fail
    movs r0, #2
    str r0, [r1]
    bx lr

.thumb_func
low:
    /* Both handlers are active although the interrupted line is disabled. */
    addr ICSR
    ldr r3, [r1]
    ubfx r2, r3, #0, #9
    cmp r2, #16
    bne fail
    tst.w r3, #(1 << 11)
    bne fail
    addr (IABR + BYTE)
    ldrb r0, [r1]
    tst r0, #HIBIT
    beq fail
    addr FLAG
    movs r0, #1
    str r0, [r1]
    bx lr

.thumb_func
fail:
    mark failed
    movs r0, #0x18
    ldr r1, =0x20023
    bkpt 0xab
    b fail
passed: .asciz "NVIC-PASS\n"
failed: .asciz "NVIC-FAIL\n"
ready: .asciz "NVIC-MIGRATE\n"
