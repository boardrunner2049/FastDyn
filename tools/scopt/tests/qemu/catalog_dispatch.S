/* Direct-mapped jump-cache collisions in an uncached Cortex-M3 guest. */
.syntax unified
.cpu cortex-m3
.thumb
.text
.word 0x20010000
.word reset
.thumb_func
.global reset
reset:
    ldr r3, =first
.ifdef DISTINCT
    ldr r4, =second
.else
    ldr r4, =duplicate
.endif
    movw r7,#512
    movs r5,#0
    movs r6,#0
loop:
.ifdef DIRECT
    b.n first
.else
    bx r3
.endif
after_a:
.ifdef DIRECT
.ifdef DISTINCT
    b.n second
.else
    b.n duplicate
.endif
.else
    bx r4
.endif
after_b:
    subs r7,#1
    bne loop
    cbnz r6,verify
    cmp.w r5,#2048
    bne fail
    movs r6,#1
    ldr r7, =4000000
    movs r5,#0
    ldr r1, =begin
    movs r0,#4
    bkpt #0xab
    b loop
verify:
    ldr r0, =16000000
    cmp r5,r0
    bne fail
    ldr r1, =passed
    movs r0,#4
    bkpt #0xab
    ldr r1,=ok
    b exit
fail:
    ldr r1,=bad
exit:
    movs r0,#0x20
    bkpt #0xab
.ltorg
.balign 4
ok: .word 0x20026,0
bad: .word 0x20026,1
begin: .asciz "LOOKUP-BEGIN\n"
passed: .asciz "LOOKUP-PASS\n"
.org 0x180
.thumb_func
first:
    adds r5,#1
    b.n after_a
.org 0x1c4
.thumb_func
duplicate:
    adds r5,#3
    b.n after_b
.org 0x240
.thumb_func
second:
    adds r5,#3
    b.n after_b
