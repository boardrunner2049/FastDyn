/* Cortex-M4 loop of 32 checksummed direct branches. Define rounds and stride.
 * Define guest_load for flash loads or guest_load and guest_sram for SRAM.
 * The warmup, timed interval and exit use semihosting read gates. */
.syntax unified
.cpu cortex-m4
.fpu fpv4-sp-d16
.thumb
.section .text,"ax"
.word 0x20002000, reset
.global reset
.thumb_func
reset:
    .ifdef guest_sram
    ldr r3,=0x20000100
    movs r0,#1
1:  str r0,[r3],#4
    adds r0,#1
    cmp r0,#33
    bne 1b
    .endif
    ldr r0, =0xe000ed88
    ldr r1, [r0]
    orr r1,r1,#0x00f00000
    str r1,[r0]
    dsb
    isb
    movs r0,#1
    adr r1,open_args
    bkpt 0xab
    ldr r1,=0x20000000
    str r0,[r1]
    add r0,r1,#16
    str r0,[r1,#4]
    movs r0,#1
    str r0,[r1,#8]
    movs r0,#4
    adr r1,init
    bkpt 0xab
    bl wait_input
    ldr r6,=0x0
    ldr r5,=0x40800000
    movs r7,#64
    bl loop
    movs r0,#4
    adr r1,ready
    bkpt 0xab
    bl wait_input
    ldr r7,=rounds
    bl loop
    movs r0,#4
    adr r1,done
    bkpt 0xab
    bl wait_input
    movs r0,#0x18
    ldr r1,=0x20026
    bkpt 0xab
.thumb_func
wait_input:
    ldr r1,=0x20000000
    movs r0,#6
    bkpt 0xab
    cbnz r0,fail
    bx lr
fail:
    movs r0,#4
    adr r1,failed
    bkpt 0xab
    movs r0,#0x18
    ldr r1,=0x20023
    bkpt 0xab
.balign 4
init: .asciz "TABLE-INIT\n"
.balign 4
ready: .asciz "LOOP-READY\n"
.balign 4
done: .asciz "LOOP-DONE\n"
.balign 4
failed: .asciz "LOOP-FAIL\n"
.balign 4
open_args: .word terminal,0,3
terminal: .asciz ":tt"
.ltorg

.balign 4
.thumb_func
loop:
    movs r0,#0
    mov r10,r7
    .ifdef guest_sram
    ldr r9,=0x20000100
    .else
    ldr r9,=table
    .endif
    b.w block0
.ltorg

before_blocks:
.altmacro
.macro emit_block index, next
    .if stride == 4
    .balign 4
    .else
    .balign stride, 0
    .endif
block\index:
    .ifdef guest_load
    ldr.w r2,[r9,#(4 * \index)]
    add.w r0,r0,r2
    .else
    add.w r0,r0,#(\index + 1)
    .endif
    .if \index < 31
    b.w block\next
    udf #0
    .else
    subs r7,r7,#1
    bne.w block0
    .endif
.endm
.set block_index, 0
.rept 32
    emit_block %block_index, %(block_index + 1)
    .set block_index, block_index + 1
.endr
    movw r2,#528
    mul r2,r2,r10
    cmp r0,r2
    bne.w fail
    bx lr
.balign 4
table: .word 1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31,32
