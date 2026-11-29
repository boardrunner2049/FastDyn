# BOLT replay of an ordinary x86-64 SuperCache

Run the experiment from the repository root with the scopt Python dependencies, GNU binutils, and LLVM BOLT installed. Supply a fresh output directory and the SCM capture that belongs to the input cache.

```sh
PYTHONPATH=tools/scopt python3 -m experiments.bolt_weighted \
  source.sc capture.scm work/weighted --bolt /path/to/llvm-bolt
```

Replay `work/weighted/candidate.sc` with the same QEMU binary, arena address, and firmware as the source cache. QEMU writes to its cache during replay, so stage a fresh copy for each run. The tool targets ordinary public TBs in captures with x86-64 host code and v1 TB chunks. The original SCM describes the source cache. The output is a runtime replay artifact.

The tool writes the input and optimized ELFs, the estimated branch counts in `heuristic.fdata`, the BOLT log, and an import report to the work directory. The report lists each imported TB, the number of TBs whose operation order changed, how often the final cache preserved BOLT's order, and the reasons for any original bodies retained.

## What the optimizer sees

Each TB has its own ELF function. The profile generator seeds all TBs equally, propagates heat over unambiguous static guest transfers, and weights guest backedges 4 to 1. It estimates one slow TLB path or interrupt exit per 1,024 opportunities. Straight-line fall-through edges into joins also carry counts. These values are static estimates. They require no input-specific execution trace.

The exporter supplies ELF relocations for the runtime exits and RIP-relative operands. It models mutable TB-chaining slots as tail jumps. An indirect exit with one statically captured guest destination can contribute an edge to the layout profile. QEMU still performs the runtime lookup and register-indirect jump. The symbols in this ELF model QEMU's runtime ABI and the ELF is an offline optimizer input.

## What returns to QEMU

The importer walks the original and optimized control-flow graphs together. It checks both outcomes of each condition and follows transparent jumps. It emits the matched BOLT operations and layout, binds helper and literal-pool references, aligns the mutable jump fields, and reconstructs the cold reset paths QEMU uses before it installs a chain. It regenerates the guest-PC search table and checks the recovery state at helper return addresses. The final machine code is decoded again to check branch destinations, fall-through, runtime exits, and relocation values.

QEMU's search table has one ordered interval per guest instruction. The importer applies that constraint to the final layout and reports when it changes BOLT's operation order. It pins a source TB if the verified correspondence fails. The output is published after a strict cache readback.

## Timing controls

```sh
# Same profiled BOLT output, with the TBs placed in source record order.
PYTHONPATH=tools/scopt python3 -m experiments.bolt_weighted \
  source.sc capture.scm work/capture-order --function-order capture

# Full reimport with an unprofiled BOLT run, also in source record order.
PYTHONPATH=tools/scopt python3 -m experiments.bolt_weighted \
  source.sc capture.scm work/unweighted --profile none --function-order capture
```

Use identical guest inputs and timing markers for stock QEMU, the original warm cache, and these candidates. Measure the guest work window separately from cache construction and startup.
