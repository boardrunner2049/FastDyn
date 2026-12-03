.syntax unified
.thumb
.cpu cortex-m4
.section .text,"ax"

.word 0x20010000, reset
.rept 14
.word failed
.endr

.global reset
.thumb_func
reset:
    ldr r4, =0x2040ec00
    ldr r5, =0xe000ed00
    movs r0, #5
    str r0, [r4]
    ldr r7, [r5]
    movs r0, #4
    adr r1, begin
    bkpt 0xab
    movw r6, #4096
again:
    ldr r0, [r4]
    cmp r0, #5
    bne failed
    ldr r0, [r5]
    cmp r0, r7
    bne failed
    subs r6, #1
    bne again
    movs r0, #4
    adr r1, passed
    bkpt 0xab
    movs r0, #0x18
    ldr r1, =0x20026
    bkpt 0xab
.thumb_func
failed:
    movs r0, #0x18
    ldr r1, =0x20023
    bkpt 0xab
.balign 4
begin: .asciz "TLB-GUEST-BEGIN\n"
.balign 4
passed: .asciz "TLB-GUEST-PASS\n"
