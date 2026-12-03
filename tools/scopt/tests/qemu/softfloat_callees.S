/* SPDX-License-Identifier: GPL-2.0-or-later */
.syntax unified
.cpu cortex-m4
.fpu fpv4-sp-d16
.thumb
.section .text,"ax"
.word 0x20002000,reset
.global reset
.thumb_func
reset:
    ldr r0,=0xe000ed88
    ldr r1,[r0]
    orr r1,r1,#0x00f00000
    str r1,[r0]
    dsb
    isb
    movs r0,#1
    adr r1,open_args
    bkpt 0xab
    mov r9,r0
    ldr r6,=modes
    ldr r5,=mode_end
mode_loop:
    ldr r7,[r6],#4
    ldr r4,=0x20010000
    ldr r2,=inputs
    ldr r3,=inputs_end
.macro load_case
    vmsr fpscr,r7
    vldr s2,[r2]
    vmov s0,s2
.endm
.macro record_result
    vmov r0,s0
    vmrs r1,fpscr
    stmia r4!,{r0,r1}
.endm
next:
    load_case
    vmov.f32 s1,#1.0
    vdiv.f32 s0,s1,s2
    record_result
    load_case
    vmov.f32 s1,#1.0
    vsub.f32 s0,s1,s2
    record_result
    load_case
    vmov.f32 s1,#0.5
    vmul.f32 s0,s2,s1
    record_result
    load_case
    vcmpe.f32 s2,#0.0
    record_result
    load_case
    vmov.f32 s1,#1.0
    vcmpe.f32 s2,s1
    record_result
    load_case
    vcmp.f32 s2,#0.0
    record_result

    adds r2,#4
    cmp r2,r3
    bne next
    ldr r1,=0x20000000
    str r9,[r1]
    ldr r0,=0x20010000
    str r0,[r1,#4]
    subs r4,r4,r0
    str r4,[r1,#8]
    movs r0,#5
    bkpt 0xab
    cmp r0,#0
    bne fail
    cmp r6,r5
    bne mode_loop
    movs r0,#4
    adr r1,done
    bkpt 0xab
    movs r0,#0x18
    ldr r1,=0x20026
    bkpt 0xab
fail:
    movs r0,#0x18
    ldr r1,=0x20023
    bkpt 0xab
.balign 4
open_args: .word terminal,5,3
terminal: .asciz ":tt"
.balign 4
done: .asciz "FPA-END\n"
.ltorg
.balign 4
modes: .incbin "modes.bin"
mode_end:
inputs: .incbin "inputs.bin"
inputs_end:
