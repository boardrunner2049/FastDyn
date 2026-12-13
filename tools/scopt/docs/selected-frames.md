# Selected helper stack frames

`host-inline` can set `trusted_preserve_root_frame = true` together with
`trusted_selected_root = true`. The default remains false in older pipeline configurations. Compiler fixes can
change emitted bytes; historical reproduction also needs the recorded source hashes. The policy flag is serialized in
the native splice and replayed during certificate reconstruction.

The selected-root compiler still prefers smaller frameless lowering. When
that cannot represent the helper, frame preservation reuses the existing
trusted native graph relocator on **one root body**. The original helper CALL
becomes a LEA of the relocated continuation, a PUSH of that address, and
fallthrough into the copied prologue. Incoming stack arguments retain their
positions, stack alignment is unchanged, and all original frame allocation,
frame-pointer, register-save, epilogue and RET instructions remain. This is
frame-preserving inlining, not frame elimination.

Direct branches within the root are relocated. Direct calls and tail exits
to other functions use the original shared executable through absolute-target
stubs; register-indirect calls remain intact. Supported RIP-relative data
references use the existing graph relocation rules. Thus dynamic stack sizes,
multiple epilogues, stack locals and nested calls do not require a single
recognized prologue template. A source instruction that the relocator cannot
represent, such as unsupported relative-loop encodings or certain combined
RIP/RSP operands, is still rejected.

The fixed-point optimizer repeatedly decodes the expanded code, inlines eligible
calls, propagates constants, folds branches and removes dead operations until
the bodies stop changing or the cumulative growth budget prevents further
expansion. Frame lowering emits that optimized root, including when it grows
past an original external function address. It never substitutes the original
root merely because the optimized root grew.

The renderer retains original shared CALL and RIP-relative data targets while
rebasing local branch destinations. Indirect calls remain conservative barriers
for register facts but no longer disable transformation of other direct calls
in the same body. It does not propagate values read from memory. Frame relocation preserves those two edge kinds explicitly:
a shared CALL still uses an external thunk even if its numerical target now
falls inside the expanded root's synthetic extent. Original authenticated bodies
remain in the certificate and reconstruction repeats the same optimization and
lowering. A final encoding that exceeds the growth budget is rejected, rather
than silently replacing optimized code with an unoptimized body. Frame-mode
elimination and branch-fold counters include only transformations applied to
the root; changes confined to children that remain shared are excluded.

This inherits the **trusted native graph contract**, including its exclusions
for CET shadow stacks, asynchronous unwinding and live fault recovery through
original host PCs. The stack slot contains the actual relocated continuation;
it is not numerically the original source CALL's return address. Source-PC
introspection is not preserved. Selected-root mode explicitly rejects memory
slow helpers requiring original fault-PC recovery, even when their native
target has become resolvable. Removing that rejection requires a separate
recovery mapping design.

Root RETs remain real RETs so the copied helper can observe and modify its
return slot just as an ordinary helper can. LEA/PUSH does not create a hardware
return-stack predictor entry; performance must therefore be measured. A later
optimization that replaces root RETs with direct continuation jumps needs a
proof or explicit contract that the return slot remains intact.

The current host-operation analysis treats non-integer native splices as
opaque. In particular, copying a dispatcher helper removes the exact
`mov rdi,rbp; call lookup_tb_ptr; jmp rax` pattern consumed by the existing
chaining matcher. Such a transformation can reduce later B3 optimization
coverage even when the copied helper is semantically correct. Pipeline
selection must account for that interaction; static inline counts alone
cannot establish a better O4 configuration.

`study-fixedpoint` enables `preserve_chaining = true` as well as frame preservation.
For a TB with a verified dispatcher tail, it declines non-integer native splices
with a `preserve_chaining` receipt instead of making the entire TB opaque to the
next analysis stage. This retains the existing chaining opportunity; it does not
teach B3 to understand arbitrary expanded frames. The inliner still runs its
fixed-point compiler on admitted helpers. Emission receipts include iteration
counts, eliminated nested calls, folded branches and the actual stopping reason.
`fixed_point` means stability under the implemented legal transformations;
`growth_budget` explicitly identifies a budget stop. It is not a promise that
all possible x86 optimizations have been discovered.

`tests/unit/test_selected_frame.py` executes original and emitted SysV code
for saved registers, stack locals, dynamic allocation, early returns, nested
direct and indirect calls, stack-passed arguments, RIP-relative globals and
observable return slots. It also verifies policy serialization, reconstruction,
unsupported control encodings, fixed-point stability and expanded bodies whose
shared-call targets overlap their synthetic instruction extent. The inspected
QEMU `helper_lookup_tb_ptr` compiles through this backend from 779 source
bytes to 1133 emitted bytes, retaining its 12 nested calls. This is compiler
coverage evidence; firmware replay and timing provide separate runtime checks.

`study-frames` enables this experimental fallback. The original comparison used the policy at its recorded Git commit
on Compute and Kernbench to measure selection coverage and downstream
chaining. [FreeRTOS preparation and replay](../../trebuchet/experiments/o4_fixed_point/README.md)

The `study-fixedpoint` profile preserves dispatcher chaining opportunities when
selecting emitted helper bodies. [Pipeline settings](../pipelines/study-fixedpoint.toml)
