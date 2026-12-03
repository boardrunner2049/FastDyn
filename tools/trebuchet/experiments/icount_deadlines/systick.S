/* SPDX-License-Identifier: GPL-2.0-or-later */
.syntax unified
.cpu cortex-m4
.thumb
.section .text,"ax"
.word 0x20002000, reset
.rept 13
.word fail
.endr
.word tick
.global reset
.thumb_func
reset:
    movs r0, #1
    ldr r1, =stdio
    bkpt 0xab
    ldr r4, =0x20000000
    str r0, [r4]
    add r0, r4, #32
    str r0, [r4, #4]
    movs r0, #1
    str r0, [r4, #8]
    ldr r1, =initmsg
    bl report
    bl wait_for_host
    /* Warm the same guest path before the timed interval. */
    movs r5, #64
    bl work
    ldr r1, =ready
    bl report
    bl wait_for_host
    ldr r5, =iterations
    bl work
    mov r0, r6
    add r1, r4, #64
    bl print_hex
    ldr r1, =done
    bl report
    bl wait_for_host
    movs r0, #0x18
    ldr r1, =0x20026
    bkpt 0xab
.thumb_func
work:
    /* Count foreground iterations until the requested number of interrupts. */
    movs r6, #0
.ifdef NO_TIMER
    ldr r1, =6250
    muls r5, r1
    mov r7, r5
1:  adds r6, #1
    subs r7, #1
    bne 1b
.else
    ldr r2, =0xe000e010
    ldr r0, =reload
    str r0, [r2, #4]
    movs r0, #0
    str r0, [r2, #8]
    movs r0, #7
    str r0, [r2]
1:  adds r6, #1
    cmp r5, #0
    bne 1b
    ldr r0, [r2]
    tst r0, #1
    bne fail
.endif
    bx lr
.thumb_func
tick:
    subs r5, #1
    bne 1f
    ldr r0, =0xe000e010
    /* Stop SysTick on the final interrupt. */
    str r5, [r0]
1:  bx lr
.thumb_func
wait_for_host:
    movs r0, #6
    mov r1, r4
    bkpt 0xab
    cmp r0, #0
    bne fail
    bx lr
.thumb_func
report:
    movs r0, #4
    bkpt 0xab
    bx lr
.thumb_func
print_hex:
    mov r12, r1
    movs r3, #8
1:  lsrs r2, r0, #28
    cmp r2, #9
    ite ls
    addls r2, #48
    addhi r2, #87
    strb r2, [r1], #1
    lsls r0, #4
    subs r3, #1
    bne 1b
    movs r2, #10
    strb r2, [r1]
    movs r2, #0
    strb r2, [r1, #1]
    mov r1, r12
    b report
.thumb_func
fail:
    ldr r1, =failed
    bl report
    movs r0, #0x18
    ldr r1, =0x20023
    bkpt 0xab
.balign 4
stdio: .word tt,0,3
tt: .asciz ":tt"
initmsg: .asciz "TABLE-INIT\n"
ready: .asciz "LOOP-READY\n"
done: .asciz "LOOP-DONE\n"
failed: .asciz "LOOP-FAIL\n"
