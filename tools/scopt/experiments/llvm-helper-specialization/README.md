# LLVM helper specialization

This offline tool produces native helper variants and a proposed supercache call target for each eligible site. The inputs are an original scopt import, its matching x86-64 System V QEMU ELF, its helper-site profile, and linked LLVM 20 bitcode from the same configured QEMU sources. The profile supplies execution counts for ranking.

`collect.py` proves scalar integer arguments from the emitted host instructions at each annotated helper call. It checks the call binding and helper signature against the capture and limits propagation to supported instructions within a basic block. Each proof records the TB identifier, call offset, instruction offsets and code hash.

`specialize.py` checks each binding against the original LLVM integer width, names the same-ABI variant, selects one layer of eligible direct calls with literal integer arguments for inlining, and specifies the simplification passes. Its LLVM bridge (`llvm_bridge.cpp`) clones and edits the IR, checks which call frames are safe to inline, and verifies that surviving references can be linked into QEMU. Address-insignificant private literal data can travel with the clone. Other surviving private dependencies cause the candidate to be skipped.

`generate.py` groups the proofs, runs LLVM verification and native code generation, and records the ELF object hash and exported symbol. In `--site-facts` mode, `variants.json` also maps candidate TB call offsets to symbols for auditing. At translation time QEMU checks the actual constant operands again. It can use the same variant at other sites with the same proven operands.

## Run

Use an environment with scopt and its Python dependencies installed. Set `LLVM_BIN` to the bin directory for an LLVM 20 installation with development headers and shared libraries. Run these commands from this directory. The Python tool uses the standard library's `ctypes` and builds its bridge once per catalog with `llvm-config` and `CXX` (default `c++`).

```sh
python3 collect.py --snapshot "$SNAPSHOT" --profile "$HELPER_SITE_PROFILE" \
    --qemu "$QEMU" --out "$WORK/facts"

python3 generate.py --bitcode "$QEMU_BITCODE" --site-facts "$WORK/facts/site-facts.jsonl" \
    --llvm-bin "$LLVM_BIN" --opt-level 3 --output "$WORK/variants"
```

To inspect a single variant, give the Python tool a helper symbol and one or more zero-based `INDEX=VALUE` arguments. It prints the exported symbol and writes bitcode ready for `opt` or `llvm-dis`. Exit status 1 identifies an unsupported candidate. Status 2 indicates a command, input, or toolchain failure.

```sh
python3 specialize.py --llvm-bin "$LLVM_BIN" "$QEMU_BITCODE" "$WORK/shl-one.bc" helper_shl_cc 1=1
"$LLVM_BIN/llvm-dis" "$WORK/shl-one.bc" -o -
```

The default `--opt-level 3` optimizes each clone after substituting the caller's constants. It runs LLVM's O3 IR pipeline and aggressive native code generation before emitting the object for the QEMU link. Use `--opt-level 2` for an O2 comparison. The manifest records the level for reproducing a build.

Prepare `QEMU_BITCODE` by compiling the helper-defining translation units with Clang's `-emit-llvm` using the QEMU build's target configuration, generated headers and ABI flags, then combining the units with `llvm-link`. Including a callee's translation unit lets LLVM propagate constants across that call. The variants use the original helper calling convention.

## Use the catalog in O4

From the FastDyn repository, run `tools/trebuchet/runner/build-runtime.sh --helper-catalog "$WORK/variants/variants.json"` to link the catalog and its native code into the ARM QEMU binary. To use an existing QEMU build, `link_catalog.py` creates a relocatable object accepted by the QEMU Meson option `-Dtcg_helper_spec_object=/absolute/path/to/bundle.o`.

O4 enables `--helper-spec` when the selected executable contains the catalog. Pass `--no-helper-spec` for a control. The ArduCopter trainer applies the selected mode during capture, profiling and qualification. For manually launched producers, use `QEMU_TCG_HELPER_SPECIALIZE=on` or `off` consistently when building and restoring each cache. A change of mode requires a matching capture. Plain scalar helper calls retain their original ABI, and call sites with unknown arguments use their generic helper. To count translation-time selections in a diagnostic run, set `QEMU_TCG_HELPER_SPECIALIZE_STATS` to an output JSON path.
