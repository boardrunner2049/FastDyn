/* SPDX-License-Identifier: GPL-2.0-or-later */
.syntax unified
.cpu cortex-m4
.fpu fpv4-sp-d16
.thumb
.section .text,"ax"
.word 0x20002000, reset, nmi, hard
.rept 11
.word fail
.endr
.word tick
.global reset
.thumb_func
reset:
    ldr r0, =0xe000ed88
    ldr r1, =0x00f00000
    str r1, [r0]
    dsb
    isb
    movs r4, #0
    movs r6, #0
again:
    mov r0,r4
    bl compare_nzcv
    adds r4,#1
    cmp.w r4,#512
    bne again
    cpsid f
    movs r0,#11
    bl compare_nzcv
    cpsie f
    ldr r0, =0xe000ed04
    ldr r1, =0x04000000
    str r1,[r0]
    dsb
    isb
    ldr r1, =0x80000000
    str r1,[r0]
    dsb
    isb
    udf #0                     /* UsageFault is disabled, so NVIC enters HardFault. */
after_udf:
    cmp r6,#7
    bne fail
    movs r0,#4
    adr r1,pass_msg
    bkpt 0xab
    ldr r1,=0x20026
    b done
.thumb_func
fail:
    ldr r1,=0x20023
done:
    movs r0,#0x18
    bkpt 0xab
.thumb_func
nmi:
    orr r6,#2
    movs r0,#7
    b in_handler
.thumb_func
hard:
    ldr r0,=0xe000ed28
    ldr r1,[r0]
    tst r1,#0x10000
    beq fail
    adr r2, after_udf
    str r2,[sp,#24]
    orr r6,#4
    movs r0,#3
    b in_handler
.thumb_func
tick:
    orr r6,#1
    movs r0,#13
in_handler:
    push {r4,lr}
    bl compare_nzcv
    pop {r4,pc}
.thumb_func
compare_nzcv:
    lsl.w r0,r0,#28
    vmsr fpscr,r0
    vmrs apsr_nzcv,fpscr
    mrs r1,apsr
    and r1,#0xf0000000
    cmp r0,r1
    bne fail
    bx lr
.balign 4
pass_msg: .asciz "NZCV-EXCEPTION-PASS\n"
