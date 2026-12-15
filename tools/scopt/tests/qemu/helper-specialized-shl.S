.syntax unified
.cpu cortex-m4
.thumb
.text
.word 0x20010000
.word reset
.thumb_func
.global reset
reset:
    @ Writing NZCVQ preserves the Cortex-M4 DSP GE bits on both paths.
    ldr r0, =0x000a0000
    msr APSR_g, r0
    ldr r0, =0xf8000000
    msr APSR_nzcvq, r0
    mrs r1, apsr
    ldr r0, =0xf80a0000
    cmp r1, r0
    bne fail
    movs r0, #0
    msr APSR_nzcvq, r0
    mrs r1, apsr
    ldr r0, =0x000a0000
    cmp r1, r0
    bne fail
    ldr r8, =cases
    movs r5, #0
case_loop:
    @ Check both incoming carry values and both V values.
    movs r6, #0
initial_flags:
    and r0, r6, #1
    lsl r7, r0, #29
    and r0, r6, #2
    orr r7, r7, r0, lsl #27
    msr APSR_nzcvq, r7
    ldr r3, [r8]
    mov.w r4, #1
    lsls.w r2, r4, r3
    mrs r0, apsr
    ldr r1, [r8, #4]
    cmp r1, r2
    bne fail
    ldr r1, [r8, #8]
    @ Bit 0 set denotes a shift divisible by 256, which preserves carry.
    tst r1, #1
    it eq
    biceq r7, r7, #0x20000000
    bic r1, r1, #1
    orr r7, r7, r1
    and r0, r0, #0xf0000000
    cmp r0, r7
    bne fail
    adds r6, #1
    cmp r6, #4
    bne initial_flags
    add r8, r8, #12
    adds r5, #1
    cmp r5, #12
    bne case_loop
    ldr r1, =ok
    movs r0, #4
    bkpt #0xab
    ldr r1, =success
    movs r0, #0x20
    bkpt #0xab
fail:
    ldr r1, =bad
    movs r0, #4
    bkpt #0xab
    ldr r1, =failure
    movs r0, #0x20
    bkpt #0xab
.align 2
@ (shift, expected value, NZC plus "preserve previous carry" marker).
cases:
.word 0,1,1
.word 1,2,0
.word 5,32,0
.word 30,0x40000000,0
.word 31,0x80000000,0x80000000
.word 32,0,0x60000000
.word 33,0,0x40000000
.word 255,0,0x40000000
.word 256,1,1
.word 257,2,0
.word 288,0,0x60000000
.word 0xffffffff,0,0x40000000
success: .word 0x20026,0
failure: .word 0x20026,1
ok: .asciz "PASS shl x=1 48 calls\n"
bad: .asciz "FAIL shl x=1\n"
