.syntax unified
.cpu cortex-m4
.thumb
.section .vectors,"a"
.word 0x20002000, reset
.rept 14
.word 0
.endr

.section .text,"ax"
.global reset
.thumb_func
reset:
    ldr r4, =probe
    movs r5, #0
    movw r6, #30000
repeat:
    blx r4
    /* Bound trace volume while the public monitor schedules its command. */
    movw r2, #32768
delay:
    subs r2, #1
    bne delay
    subs r6, #1
    bne repeat
    movs r0, #0x18
    ldr r1, =0x20026
    bkpt 0xab

.section .probe,"ax"
.global probe
.thumb_func
probe:
    adds r5, #1
    bx lr
