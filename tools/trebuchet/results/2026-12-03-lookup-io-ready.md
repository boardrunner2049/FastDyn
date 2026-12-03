# Skipping a repeated I/O permission store at next-TB lookup

QEMU sets `cpu->neg.can_do_io` to true in `helper_lookup_tb_ptr`. In the captured ArduCopter O4 training profile, 3,044 published public caller blocks had already written true on every admitted path to that call. They accounted for 40,827,498 of 74,966,541 residual lookup events (54.46%). Removing just the repeated byte store yielded **+0.10% [−0.51%, +0.73%]** on a register-return replay and **−0.14% [−0.68%, +0.43%]** on the mixed replay. Keep the ordinary O4 helper for this workload.

## What could be proved offline

The native dataflow analysis starts each public TB with unknown I/O permission. It requires a dominating store of true to the exact byte, on every incoming path to the lookup. Other calls and possible aliasing stores invalidate the fact. The binder checks the SCOPT helper annotation and original relocations against the published host bytes, rejects unclassified indirect entries, and preserves ordinary helper binding at every unproved site. The full O4 artifact SHA-256 was `9e3b02d45bbd0a6d170acb63e0fc99635a0cdefb28ec662640459300e4918c3d`. The initial screen admitted 3,058 candidates. The final check excluded ten private-region members representing 3,228,440 training events and four changed blocks representing 25,598. This count establishes coverage on the training image. It does not measure time saved on a flight.

## What actually executed

The register-return fixture uses 524,288 ordered guest destinations drawn from the ArduCopter trace. Each target returns through a register to a common memory-return trampoline. The mixed fixture selects 830 target PCs, totaling 96,816 visits per sweep. In a separate assertion build, every call to the specialized entry checked the live flag. One warm and four measured sweeps completed with 2,621,440 successful checks on the register fixture and 484,080 on the mixed fixture. The original memory-return fixture made 2,621,445 ordinary calls and zero specialized calls. Its memory helper invalidated the offline fact.

The timed variants contain no runtime assertion or new guard. One control rebinds a proved call to a specialized helper which still writes the byte. The fixed-layout treatment replaces the four bytes of that store with a four-byte NOP. Both variants retain the same code and branch addresses. Each arm measures the same sequence by vCPU execution time. The interval is a paired 95% bootstrap interval with the established host noise gates.

| Throughput comparison | Register returns, 15 qualified triples | Mixed fixture, 17 qualified triples |
|---|---:|---:|
| Eliminate the store, same helper address | +0.10% [−0.51%, +0.73%] | −0.14% [−0.68%, +0.43%] |
| Rebind the helper, keep the store, versus ordinary | +1.16% [+0.59%, +1.69%] | +0.52% [−0.30%, +1.25%] |

On the register fixture, rebinding alone reproduced nearly all of the apparent 1.26% improvement over the ordinary symbol. The timed omission still performs the same lookup and indirect transfer. These measurements establish that eliminating this store contributed too little to resolve on either sequence. Attribution to a particular cache or processor execution unit would require separate hardware evidence.

## Removing the instruction at compile time

Compiling the specialized function without the store shrank it from 763 to 747 bytes after alignment. Disassembly shows the same normalized operations as the NOP build except for the removed NOP and changed padding. The function starts at the same address, but 13,726 of 37,409 named symbols shared between the executables moved. A source-only comparison therefore changes both the local hot loop and other runtime code.

The compiler-elided version lost 3.94% [−4.98%, −3.11%] on register returns and 3.15% [−3.82%, −2.48%] on the mixed replay over the same-address NOP version. A separate four-arm experiment ran each executable with either ordinary or specialized lookup bindings. When every call used the ordinary helper, the smaller binary itself lost 1.59% [−2.47%, −0.73%] and 1.26% [−1.95%, −0.52%] respectively. The interaction with actually entering the specialized body was another −1.57% [−2.61%, −0.45%] and −1.39% [−2.39%, −0.35%]. Eleven of sixteen four-arm blocks qualified for register returns and thirteen for mixed. The unchanged store result and the unused-body control both identify host layout as material. These experiments do not resolve the processor-level cause of that layout sensitivity.
