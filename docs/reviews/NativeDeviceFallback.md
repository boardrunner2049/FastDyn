# Generic dependency: preserve native device reads

Separate core/device-maintainer review request under CodingConventions §1.2.
This fixes existing dispatch behavior; it introduces no heap policy or public
SDK extension. Starting FastDyn revision: `443e9d5`; QEMU: `2e22c0b9`.

`dev_read()` treated every MemoryRegion name beginning with `g` as a generic
FastDyn fallback. That includes QEMU's `gic_dist` and `gic_cpu`. With no configured
model, reads returned zero and suppressed the native interrupt-controller read.
The source-built NuttX `qemu-armv7a:nsh` image consequently dispatched IRQ 0 and
panicked during boot. Allocation counts from that execution were incomplete.

Use the actual fallback names from the pinned QEMU tree: `generic_io`,
`generic_io_64`, `generic_io_port_64`, and the `generic_pcie_` BAR namespace.
Apply the same classification to read and write dispatch. Preserve explicit
model routing, NVIC handling, fallback zero reads, and PCI model selection.
Native GIC and other unrelated devices retain their own handlers.

Validation is the NuttX and RT-Thread source-built census with native serial
evidence, plus the ordinary minimal run, existing heap checks, and unit suite.
See `docs/HeapProfile.md` for outcomes and reproducible corpus commands.
