@ Jump shim for the FLSUN V400's accelerometer board, written at 0x08001538: the
@ address FLSun's reset handler (page 0, read-protected so write-locked)
@ jumps to. Hands over to the Klipper image at 0x08007000, which sets its
@ own stack, VTOR and interrupts.
@
@ This file may be distributed under the terms of the GNU GPLv3 license.
        .syntax unified
        .cpu cortex-m3
        .thumb
        .text
        .global reset
        .type reset, %function
reset:  ldr     r0, =0x08007000
        ldr     r1, [r0, #0]
        msr     msp, r1
        ldr     r1, [r0, #4]
        bx      r1
        .ltorg
