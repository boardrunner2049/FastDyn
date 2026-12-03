/* SPDX-License-Identifier: GPL-2.0-or-later */
.syntax unified
.cpu cortex-m4
.thumb
.ifdef SUBPAGE
.set FRAME, 0x20005214
.set DENIED_REGION, 0x09     /* 32-byte MPU region within one 1 KiB TLB page */
.else
.set FRAME, 0x200053f4
.set DENIED_REGION, 0x13     /* fourth word begins the next 1 KiB TLB page */
.endif
.section .text,"ax"
.word 0x20002000, reset, fail, fail, memfault, fail, usagefault
.rept 8
.word fail
.endr
.word systick

.global reset
.thumb_func
reset:
    movs r4, #64
    movs r7, #0
    ldr r6, =0x20005000
    movs r2, #77
    str r2, [r6]
    movs r3, #88
    str r3, [r6, #4]
    movs r5, #99
    str r5, [r6, #8]
    ldr r1, =target
    str r1, [r6, #12]
    ldr r0, =0xe000ed24
    ldr r1, =0x50000
    str r1, [r0]
    movs r0, #0
    mov r8, r0
    mov r9, r0
    ldr r0, =0xe000e010
    movs r1, #127
    str r1, [r0, #4]
    str r1, [r0, #8]
    movs r1, #7
    str r1, [r0]
again:
    cmp r7, #0
    bne enter
    /* An IRQ after POP can legitimately stack over the now released words.
       Reinitialize the test input on the ordinary stack each iteration. */
    movs r1, #77
    str r1, [r6]
    movs r1, #88
    str r1, [r6,#4]
    movs r1, #99
    str r1, [r6,#8]
    ldr r1, =target
    str r1, [r6, #12]
enter:
    movs r5, #167
    movs r3, #166
    movs r2, #165
    mov sp, r6
    b source
.ltorg

.balign 1024
.thumb_func
source:
    pop {r2, r3, r5, pc}

.balign 1024
.thumb_func
target:
    mov r1, sp
    ldr r0, =0x20002000
    mov sp, r0
    adds r0, r6, #16
    cmp r1, r0
    bne fail
    cmp r7, #1
    beq invalid_thumb
    cmp r7, #4
    beq reprogram
    cmp r7, #0
    bne fail
    cmp r3, #88
    bne fail
    cmp r5, #99
    bne fail
    cmp r2, #77
    bne fail
    subs r4, #1
    bne again
    ldr r0, =0xe000e010
    movs r1, #0
    str r1, [r0]
    ldr r0, =0x20000000
    ldr r1, [r0]
    cbz r1, prepare_mmio
    adr r1, debug_msg
    movs r0, #4
    bkpt 0xab
debug_loop:
    ldr r0, =0x20000000
    ldr r1, [r0]
    cmp r1, #0
    bne debug_loop
    movs r4, #1
    b again

prepare_mmio:
    /* Reads from the NVIC MPU RBAR return (base & ~31) | region_number.
       Make the same POP return through real MMIO to the Thumb target. */
    ldr r0, =0xe000ed98
    movs r1, #1
    str r1, [r0]
    ldr r1, =target
    bic r1, r1, #31
    str r1, [r0, #4]
    subs r6, r0, #8
    movs r7, #1
    b again

invalid_thumb:
    cmp r5, #1
    bne fail
    /* Give the RAM return an even target and require INVSTATE at that PC. */
    ldr r6, =0x20005000
    ldr r1, =target
    bic r1, r1, #1
    str r1, [r6, #12]
    movs r7, #2
    b again

.thumb_func
usagefault:
    cmp r7, #2
    bne fail
    ldr r0, [sp, #24]
    ldr r1, =target
    bic r1, r1, #1
    cmp r0, r1
    bne fail
    ldr r0, =0xe000ed28
    ldr r1, [r0]
    tst r1, #0x20000
    beq fail
    str r1, [r0]
    ldr r1, =prepare_denied
    bic r1, r1, #1
    str r1, [sp, #24]
    ldr r1, [sp, #28]
    orr r1, r1, #0x1000000
    str r1, [sp, #28]
    bx lr

.thumb_func
prepare_denied:
    ldr r6, =FRAME
    movs r1, #77
    str r1, [r6]
    movs r1, #88
    str r1, [r6, #4]
    movs r1, #99
    str r1, [r6, #8]
    ldr r1, =target
    str r1, [r6, #12]
    movs r7, #4
    b again
reprogram:
    cmp r2, #77
    bne fail
    cmp r3, #88
    bne fail
    cmp r5, #99
    bne fail
    ldr r0, =0xe000ed98
    movs r1, #0
    str r1, [r0]
    adds r1, r6, #12
    str r1, [r0, #4]
    movs r1, #DENIED_REGION
    str r1, [r0, #8]
    movs r1, #5
    str r1, [r0, #-4]
    dsb
    isb
    movs r7, #3
    b again
.thumb_func
memfault:
    cmp r7, #3
    bne fail
    ldr r0, [sp, #24]
    ldr r1, =source
    bic r1, r1, #1
    cmp r0, r1
    bne fail
    ldr r0, =0xe000ed28
    ldr r1, [r0]
    and r1, r1, #0x82
    cmp r1, #0x82
    bne fail
    ldr r1, [r0, #12]
    adds r0, r6, #12
    cmp r1, r0
    bne fail
    ldr r1, [sp, #8]
    cmp r1, #77
    bne fail
    ldr r1, [sp, #12]
    cmp r1, #88
    bne fail
    cmp r5, #99
    bne fail
    adr r1, pass_msg
    b report
.thumb_func
systick:
    add r8, #1
    ldr r0, [sp, #24]
    ror r9, r9, #5
    eor r9, r9, r0
    bx lr
.thumb_func
fail:
    adr r1, fail_msg
report:
    movs r0, #4
    bkpt 0xab
    movs r0, #0x18
    ldr r1, =0x20026
    bkpt 0xab
.balign 4
pass_msg: .asciz "scopt-multi-bl-pass\n"
.balign 4
fail_msg: .asciz "scopt-multi-bl-fail\n"
.balign 4
debug_msg: .asciz "scopt-multi-bl-debug-ready\n"
.ltorg
