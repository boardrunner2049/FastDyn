.syntax unified
.cpu cortex-m4
.thumb
.section .text,"ax"

.macro lookup_branch register
    .ifdef lookup_mov_pc
    mov pc, \register
    .else
    bx \register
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
    .ifdef table_targets
    ldr r8, =targets
    .else
    ldr r12, =target
    .endif
    ldr lr, =returned+1
    ldr r3, =0x20005000
    movs r2, #1
    str r2, [r3]
    movs r4, #0
    movs r5, #0
    movs r6, #0
    .ifdef table_targets
    ldr r7, =(2 * table_targets)
    .else
    ldr r7, =16
    .endif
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
source:
    ldr r2, [r3]
    add.w r4, r4, r2
    .ifdef table_targets
    and r0, r7, #(table_targets - 1)
    ldr r12, [r8, r0, lsl #2]
    .else
    nop
    .endif
    lookup_branch r12
returned:
    .ifdef table_targets
    nop
    .else
    eor r12,r12,#8
    .endif
    subs r7, #1
    bne source
    b phase_end
.balign 1024
.ifdef table_targets
.altmacro
.macro emit_target index
    .balign table_stride, 0
    .thumb_func
jump\index:
    cmp r0, #\index
    bne.w fail
    adds r5, #1
    lookup_branch lr
.endm
.set target_index, 0
.rept table_targets
    emit_target %target_index
    .set target_index, target_index + 1
.endr

.macro emit_pointer index
    .word jump\index
.endm
.balign 4
targets:
.set target_index, 0
.rept table_targets
    emit_pointer %target_index
    .set target_index, target_index + 1
.endr
.thumb_func
witness:
    bl jump0
    b init
.else
.thumb_func
target:
    adds r5, #1
    lookup_branch lr
.balign 8
.thumb_func
target2:
    adds r5, #1
    lookup_branch lr
.balign 1024
.thumb_func
witness:
    bl target
    b init
.endif
