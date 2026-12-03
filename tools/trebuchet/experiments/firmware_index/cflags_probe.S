/* RAM holds request, completed request, arithmetic result, and ready flag.
 * The host increments request once per invocation. Returning from the indirect
 * call publishes the result before the acknowledgement.
 */
.syntax unified
.cpu cortex-m4
.thumb
.section .vectors,"a"
.word 0x20010000
.word reset
.rept 14
.word 0
.endr
.section .text,"ax"
.global reset, park, probe
.thumb_func
reset:
    ldr r4, =0x20000000
    ldr r6, =probe
    movs r5, #0
    movs r3, #0
    movs r0, #1
    str r0, [r4,#12]
park:
    ldr r0, [r4]
    adds r1, r5, #1      /* Accept exactly the next host request. */
    cmp r0, r1
    bne park
    mov r5, r0
    movs r3, #0
    blx r6              /* Reuse the same dynamic target after each settings change. */
    str r3, [r4,#8]
    str r5, [r4,#4]
    b park
.section .probe,"ax"
.thumb_func
probe:
    adds r3, #1
    adds r3, #2
    adds r3, #4
    bx lr
