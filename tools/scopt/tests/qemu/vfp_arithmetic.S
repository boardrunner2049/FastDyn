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
.macro operation op, second, prime
    vmsr fpscr,r7
    .if \prime
        vmov.f32 s3,#1.0
        vmov.f32 s4,#3.0
        vdiv.f32 s5,s3,s4
    .endif
    .ifdef TEST_FMA
        vldr s0,[r2]
        vldr s1,[r2,#4]
        vldr s2,[r2,#8]
    .else
        vldr s1,[r2]
        vldr s2,[r2,#4]
    .endif
    \op s0,s1,\second
    vmov r0,s0
    vmrs r1,fpscr
    stmia r4!,{r0,r1}
.endm
next:
    .ifdef TEST_FMA
        operation vfma.f32,s2,0
        operation vfms.f32,s2,0
        operation vfnma.f32,s2,0
        operation vfnms.f32,s2,0
        operation vfma.f32,s2,1
        operation vfms.f32,s2,1
        operation vfnma.f32,s2,1
        operation vfnms.f32,s2,1
        adds r2,#12
    .else
    operation vmul.f32,s1,0
    operation vmul.f32,s2,0
    operation vnmul.f32,s2,0
    operation vmul.f32,s1,1
    operation vmul.f32,s2,1
    operation vnmul.f32,s2,1
    adds r2,#8
    .endif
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
