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
    b witness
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
    ldr r0, =0xe000ed88
    ldr r1, =0x00f00000
    str r1, [r0]
    dsb
    isb
    vmov.f32 s12,#4.0
    vmov.f32 s13,#1.25
    vstr s12,[sp,#0x24]
    vstr s13,[sp,#0x1c]
    movs r4, #0
    movs r5, #0
    movs r6, #0
    ldr r7, =16         /* Warm the call, target and loop continuation. */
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
    vmov r0, s0
    ldr r1, =0x40300000
    cmp r0,r1
    bne fail
    ldr r0,[sp,#0x2c]
    cmp r0,r1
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
    /* Six guest instructions from the ArduCopter TB at 0x084315da. */
    vldr s14,[sp,#0x24]
    vldr s15,[sp,#0x1c]
    vsub.f32 s15,s14,s15
    vstr s15,[sp,#0x2c]
    vmov.f32 s0,s15
    bl target
returned:
    subs r7, #1
    bne source
    b phase_end
.balign 1024
.thumb_func
target:
    adds r5, #1
    bx lr
.balign 1024
.thumb_func
witness:
    bl target
    b init
