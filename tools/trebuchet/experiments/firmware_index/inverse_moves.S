.syntax unified
.cpu cortex-m4
.thumb
.section .text,"ax"

/* Check the two inverse MOV pairs in the released chMtxQueueNotEmptyS.
 * mode 0 = original; 1 = equal-size NOP; 2 = physical deletion.
 * The callee returns r0 + 1, leaving caller R0 and R3 observable.
 */
.macro second_move
    .if mode == 0
    mov r0,r3
    .elseif mode == 1
    nop
    .endif
.endm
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

    movs r4, #0
    movs r5, #0
    movs r6, #0
    movs r7, #16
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
witness:
    b init
.thumb_func
source:
    mov r0,r5
    .ifdef enter_second
    bl splitcaller
    .else
    bl chMtxQueueNotEmptyS
    .endif
    adds r4,#1
    adds r5,#1
    cmp r0,r5
    bne.w fail
    cmp r3,r5
    bne.w fail
    subs r7,#1
    bne source
    b phase_end
.section .probetarget,"ax",%progbits
.thumb_func
ch_queue_notempty:
    adds r0,#1
    bx lr
.section .probe,"ax",%progbits
.thumb_func
chMtxQueueNotEmptyS:
    push {lr}
    sub sp,#12
    str r0,[sp,#4]
    mov r3,r0
second_entry:
    second_move
    bl ch_queue_notempty
    mov r3,r0
    second_move
    add sp,#12
    ldr.w pc,[sp],#4

.ifdef enter_second
/* Arrange the same stack frame with unequal source registers, then enter
 * directly at the second MOV. The original guest restores the required R0.
 */
.section .text,"ax",%progbits
.thumb_func
splitcaller:
    push {lr}
    sub sp,#12
    str r0,[sp,#4]
    mov r3,r0
    adds r0,#7
    b.w second_entry
.endif
