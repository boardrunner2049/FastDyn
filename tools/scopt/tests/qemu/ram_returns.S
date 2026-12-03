/* SPDX-License-Identifier: GPL-2.0-or-later */
.syntax unified
.cpu cortex-m4
.thumb
.ifdef MULTI_RAM
.set PC_WORD, 4
.else
.set PC_WORD, 0
.endif
.section .text,"ax"
.word 0x20002000, reset, fail, fail, memfault, fail, usagefault
.rept 9
.word fail
.endr

.global reset
.thumb_func
reset:
    movs r4, #64
    movs r7, #0
    ldr r6, =0x20005000
.ifdef MULTI_RAM
    movs r2, #77
    str r2, [r6]
.endif
    ldr r1, =target
    str r1, [r6, #PC_WORD]
    ldr r0, =0xe000ed24
    ldr r1, =0x50000
    str r1, [r0]
again:
.ifdef MULTI_RAM
    movs r2, #165
.endif
    mov sp, r6
    b source
.ltorg

.balign 1024
.thumb_func
source:
.ifdef MULTI_RAM
    pop {r2, pc}
.else
    pop {pc}
.endif

.balign 1024
.thumb_func
target:
    mov r1, sp
    ldr r0, =0x20002000
    mov sp, r0
    adds r0, r6, #(4 + PC_WORD)
    cmp r1, r0
    bne fail
    cmp r7, #1
    beq invalid_thumb
    cmp r7, #0
    bne fail
.ifdef MULTI_RAM
    cmp r2, #77
    bne fail
.endif
    subs r4, #1
    bne again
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
    adds r6, r0, #(4 - PC_WORD)
    movs r7, #1
    b again

invalid_thumb:
.ifdef MULTI_RAM
    cmp r2, #1
    bne fail
.endif
    /* Give the RAM return an even target and require INVSTATE at that PC. */
    ldr r6, =0x20005000
    ldr r1, =target
    bic r1, r1, #1
    str r1, [r6, #PC_WORD]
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
.ifdef MULTI_RAM
    /* Re-enter the very same POP in Handler mode, with a real EXC_RETURN.
       Its ordinary exception path must remain available at the public PC. */
    push {r2, lr}
    b source
.else
    bx lr
.endif

.thumb_func
prepare_denied:
.ifdef MULTI_RAM
    /* First word in permitted SRAM, second in the denied MPU region. */
    ldr r6, =0x200053fc
    movs r1, #77
    str r1, [r6]
.endif
    ldr r0, =0xe000ed98
    movs r1, #0
    str r1, [r0]
    adds r1, r6, #PC_WORD
    str r1, [r0, #4]
    movs r1, #0x13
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
    adds r0, r6, #PC_WORD
    cmp r1, r0
    bne fail
.ifdef MULTI_RAM
    ldr r1, [sp, #8]
    cmp r1, #77
    bne fail
.endif
    adr r1, pass_msg
    b report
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
