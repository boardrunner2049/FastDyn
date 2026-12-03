# Which ArduCopter returns can bypass TB lookup?

The offline verifier identified **1,398 combinations of leaf TB and return PC across 431 leaf TBs** with a proved incoming caller. Their incoming calls and outgoing returns cover up to **11,630,537** matched transfers in training and **11,664,104** in a separate five-waypoint ArduCopter flight. The busiest pair accounts for just over one million in each flight. An actual private copy still needs to be installed, reached, and used for the return before a lookup is saved. [Instrumented private-return pilot and Cortex-M4 checks](2026-12-02-arducopter-private-returns.md)

## What scopt can prove

The screen starts from unpredicated direct Thumb `BL` instructions. Each establishes a known link register and reaches a leaf that executes guest memory operations and ends with `BX LR`. The verifier checks the emitted host code, reviewed normal and faulting memory paths, guest return PC and Thumb state, I/O state, full continuation key and physical firmware mapping. It checks the configured plugin's PC-modifying callbacks. The verifier admits a private entry only from a proved incoming caller. A shared public leaf can return to many continuations and retains its ordinary entry and lookup. [Memory-helper contract](../../scopt/docs/closed-memory-helpers.md) · [Symbolic verifier](../../hostsym/README.md)

Of 1,646 candidate contexts, the native callee proof passed for 1,597. Of the 49 remaining contexts, 42 had unproved native effects, six had unresolved I/O state and one lacked an eligible lookup in the capture. The subsequent caller and continuation checks left 1,398 with weighted call and return coverage. For each context we count the smaller of the two observed frequencies, incoming calls from proved sources and returns to its continuation. Separate edge counts cannot establish that a particular call completed its return. Cold linking, private layout, asynchronous events and entries through other callers further affect the eventual installed count.

For example, `SRV_Channels::set_output_pwm()` calls a seven-instruction leaf at `0x0845bb28`. It stores to the stack, reads a signed halfword and returns to `0x0810080a`. This pair accounted for up to 1,054,720 returns in training and 1,057,662 in the second flight. Both arms of a future throughput comparison must keep the guest, QEMU build, helper configuration and upstream O4 passes identical.

## Where the active time went

On the full O4 control, 429 of 8,326 active-task host stack samples (5.15%) were inside a lookup attributed to one of the 431 callee TBs. For 295 of those samples, the unwinder recovered the initialized guest PC from the lookup helper’s frame. All 295 matched a continuation observed in the edge trace. Of these, 257 matched a context with a proved incoming caller, or 3.09% of all active samples. The helper stack itself does not identify the incoming caller. We also counted 466 samples at those callee TBs on a separate flight, of which 324 exposed a guest PC and 284 matched a proved context. This second flight used the same firmware and QEMU and enabled single-load call chaining. The `BX LR` sites retained their lookup in both flights. [Full O4 control configuration](2026-12-02-arducopter-multi-bl.md)

To evaluate a budget for private copies, we ranked contexts in two ways. The first ranks by matched steady call/return counts. The second ranks by active lookup samples in the control flight and breaks ties using the first ranking. The last two columns count recovered contexts in the separate active-stack flight (284 total). These sparse samples describe selection coverage. They do not project an end-to-end speedup.

| Contexts | Training transfers, frequency rank | Separate flight transfers, frequency rank | Captured leaf bytes to copy, frequency rank | Separate active samples, frequency rank | Separate active samples, active rank |
|---:|---:|---:|---:|---:|---:|
| 1 | 1,054,720 | 1,057,662 | 528 | 7 | 7 |
| 16 | 3,682,356 | 3,693,100 | 11,312 | 20 | 26 |
| 64 | 5,647,160 | 5,663,321 | 39,680 | 47 | 60 |
| 128 | 6,978,523 | 6,997,620 | 87,520 | 65 | 84 |
| 1,398 | 11,630,537 | 11,664,104 | 864,672 | 284 | 284 |

The byte column counts each selected callee’s captured native extent once per continuation. Actual publication also needs linkage and layout space. At 64 contexts, frequency ranking covers 5.65 million matched training transfers. Active ranking covers 3.42 million and reaches 60 of the 284 independently sampled active contexts. The hardware pilot’s component timing and the full mission’s per-task throughput are separate endpoints.

## Which public returns actually ran during scheduler callbacks

A separate diagnostic flight counted **12,994,591 entries into public return lookups** with one of the 1,398 identified leaf/continuation combinations. **10,796,149** occurred on the main thread inside an AP_Scheduler callback with no active exception. Another 1,627,111 lookups at those same 431 leaves targeted a different continuation, including 1,342,363 during callbacks.

The instrumented cache used the single-load chaining arm. At each identified lookup `CALL`, the diagnostic redirected only its pointer operand. It counted the live guest PC, restored every touched register and the host flags, and tail-jumped to the original helper at its original native return address. The per-site totals matched the task, IRQ, other-thread and outside-callback totals exactly. All 14 WHOPR regions activated, and the flight reached waypoint five and landed. The counter window ran from mission start through landing. Counts include public lookup attempts at a matching pair from any incoming caller. The earlier 11.63 million bound uses approved incoming calls and a separate steady-profile window.

| Public leaf → continuation | All matching lookups in this mission | During scheduled callbacks |
|---|---:|---:|
| `0x0845bb28 → 0x0810080a` (servo output) | 1,053,056 | 1,053,056 |
| `0x0845bc70 → 0x081016da` (return into `SRV_Channels::calc_pwm`) | 263,264 | 263,264 |
| `0x08404e38 → 0x080dad70` (return into `AP_Scheduler::run`) | 551,173 | 0 |
| `0x084ddc2c → 0x084ddcf0` (existing WHOPR region) | 3 | 3 |

In the third row, the firmware ELF identifies the caller as the scheduler itself, which explains why the active-task meter excluded those returns. The last row shows why region ownership matters. The existing WHOPR region already executed this callee privately. The separate pilot measured about 182,000 private visits per control flight. Counting public lookups alone would miss that work. [Private region component timings](2026-12-02-arducopter-private-returns.md)

For bounded publication we prioritized the pairs that ran inside callbacks and whose observed incoming source descriptors and edge kinds all had training proof. Of 1,398 pairs, 1,377 passed that selection rule. The top 16 accounted for **2,826,721** public lookup attempts inside tasks, and the top 64 accounted for **4,531,723**. Counts at private entries and installed private returns are needed to measure how many these copies actually remove. In an independent diagnostic flight instrumenting 427 of the 431 leaves, the top 16 in that subset accounted for 1,829,709 active lookup attempts. The same 16 accounted for 1,832,658 in the complete flight.

Both stack flights used QEMU SHA-256 `b90a3615fbb15497d699e964ab5c86b13742f7bdcce39102d63c68592a5a82f0` and firmware SHA-256 `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079`. The sealed cache SHA-256 prefixes were `129b5256` for the control and `a03b3fef` for the second stack flight. The edge census used exact, unflagged steady-phase edges that mapped to public TBs. The active samples covered scheduled callbacks on the main ChibiOS thread outside interrupt handlers.
