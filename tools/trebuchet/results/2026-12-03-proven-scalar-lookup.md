# Scalar firmware lookup at offline-proven ARM call sites

The packaged runtime increased throughput by **15.15% [14.25%, 16.05%]** on a Cortex-M4 loop with a dynamically selected callee and two returning callees. Both arms used the same five scopt-selected sites. On the measured ArduCopter O4 artifact, 296 of 5,600 sampled return lookups entered an existing specialized wrapper. Mission throughput for this new option remains unmeasured. [Paired observations](2026-12-03-proven-scalar-lookup-pairs.csv)

## Runtime change

The previous scalar firmware-index optimization applied only when QEMU computed the whole key in its generic helper. A site admitted by `--lookup-state-reuse` instead called a named wrapper that rebuilt the aggregate key on the host stack and tail-called a shared lookup routine. This explains why the offline proof could save ARM state reads and still select a slower native implementation.

The new option sends the caller-proven ARM flags and base directly to the scalar firmware-index lookup. The guest destination PC stays live. The interworking form also reads Thumb live. Both forms retain QEMU's control flags, breakpoints, address range check, atomic slot read, context comparisons, invalidation and cache refill. The original TB call return address reaches profiling. GCC specialized the new hit path into the named wrappers. In the disabled release the 32 wrapper bodies and common proven helper occupy 2,130 bytes of symbol text. Enabled, the 32 bodies occupy 15,744 bytes. The complete executable grew 20,432 bytes.

Apply the QEMU patch on top of the scalar firmware-index patch. Configure with `--enable-tcg-arm-scalar-fw-hit --enable-tcg-arm-proven-scalar-fw-hit` and the ordered firmware-slot prerequisites. Scopt selects the sites with `--lookup-state-reuse`. A clean Meson configuration verified the dependency error when the prerequisite is absent and both feature defines when enabled. The disabled build reproduced the catalog-corrected control byte-for-byte. [QEMU patch](../../scopt/patches/qemu-arm-proven-scalar-fw-hit.patch) · [O4 configuration](../../scopt/docs/O4.md)

## Component measurements

The checked guest executes four million calls. Its call source performs an ordinary guest-memory load, then jumps to one of two Thumb targets. Both callee-return sites use the production compiler's live-Thumb proof. Each QEMU produced its own SCM capture, runtime identity, debugger-derived CPU layout and independently rebound warm cache. The control SHA-256 begins `c9eea75c6a02`, the enabled build begins `47f34aa29bd5`, and the checked guest begins `b7b32de9f1f7`. All launches restored with sealed icount and immutable firmware.

| Comparison | Qualified change | All first attempts |
|---|---:|---:|
| Packaged runtime on versus off with both caches rebound, 16 paired blocks | **+15.15% [14.25%, 16.05%]** | +15.25% [14.45%, 16.06%] |
| Runtime on versus off with both caches rebound, independent 12-block four-way crossover | +14.47% [12.78%, 16.17%] | +15.09% [14.15%, 16.03%] |
| Runtime on versus off with both caches ordinary, same crossover | +1.02% [−0.36%, 2.42%] | +0.72% [−0.93%, 2.39%] |
| Rebound versus ordinary within the old runtime | **−3.34% [−4.13%, −2.54%]** | −3.99% [−4.81%, −3.16%] |
| Rebound versus ordinary within the new runtime | **+9.53% [7.80%, 11.28%]** | +9.71% [7.98%, 11.46%] |
| Ratio of the runtime effects with and without offline rebinding | **+13.31% [11.21%, 15.45%]** | +14.27% [12.30%, 16.27%] |

The crossover establishes a benefit specific to the specialized call route. On the previous runtime, the generic lookup already used the scalar firmware-index path. Rebinding selected the aggregate-key path. With the new option both routes use scalar lookup, and the proven wrappers save part of the key computation. The earlier prototype measured +15.40% [13.77%, 17.05%] in a separate 16-pair run.

Each block used the same checked guest work and balanced order. The endpoint was guest vCPU scheduled time between the guest's start and completion markers. Paired intervals use Student's t distribution on log ratios. The worker ran on logical CPU 17, its physical sibling was monitored, and the controller ran on CPU 3. Gates required zero major faults, run-queue delay at most 5%, average memory pressure at most 1%, sibling occupancy at most 20%, and a sibling occupancy spread of at most five percentage points. The complete pair or quartet repeated after a rejection. The primary series needed 19 attempts for 16 qualified blocks, and the crossover needed 19 attempts for 12 qualified blocks.

## Guest and cache validation

The Cortex-M4 fixture exercised a warm guest breakpoint and single-step, a precise MPU fault, and asynchronous SysTick. Both builds produced the same 24 interrupt deliveries and the same folded sequence of interrupted PCs. Firmware index enabled and disabled each matched the control's ordered guest/dispatcher trace in ordinary and sealed modes, with 466 and 472 events respectively. The two ordinary-profile comparisons reproduced all 74 edges and 256 successful lookups.

A separate debugger experiment entered the actual live-Thumb wrapper on a warmed destination. It cleared the slot after the final live control-mask read, then independently substituted a same-PC descriptor with different ARM flags, base or control flags. Each of the four cases entered the normal refill exactly once, returned the original valid native target and completed the guest checksum.

## ArduCopter coverage

The training column counts exact, unflagged public lookup edges on the broad-memory O4 artifact after excluding its installed public direct-call candidates. Published source and imported native bytes were joined by stable TB identity. The three active-task profiles were independently matched by sampled native return address, the published caller descriptor and its actual final helper pointer.

| Returning source class | Training transfers | Active return lookup samples |
|---|---:|---:|
| Existing live-Thumb specialization | 3,505,948 | 296 |
| Guest memory before the return, with I/O closed | 17,583,909 | 1,715 |
| Guest memory in the final instruction, with I/O open | 21,347,607 | 2,464 |
| Guest memory in the final instruction, with I/O closed | 16,835 | 3 |
| Additional TCG helper calls | 12,087,110 | 1,080 |
| Unbound memoryless caller | 678,579 | 34 |
| Public code or placement changed by O4 | 47,458 | 8 |
| **Total** | **55,267,446** | **5,600** |

Across all lookup kinds, 579 of 21,974 active-task samples resolved to proven wrapper call sites on those three captures. The new option can improve those paths. Reaching the large memory-return group requires a separate caller proof. A returning MMIO or IOMMU callback can change translation state. A native TLB hit already distinguishes ordinary RAM access. An implementation can specialize eligible fast paths while preserving the original slow helper, callback and exception behavior. The existing ordered-address replay emits `POP {pc}` at its target PCs and accordingly yielded zero admitted sites among 11,916 lookup tails with the current compiler.
