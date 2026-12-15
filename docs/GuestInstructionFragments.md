# Guest instruction fragments

FastDyn plugins can register a bounded sequence of register operations at a guest PC with `virtual_insert_before`. SCOPT decodes the fragment offline and compiles a native function. The ordinary FastDyn instruction callback invokes that function before the original guest instruction. QEMU translates the original firmware normally.

## Build and run

From the root of a built FastDyn checkout, install the compiler into the active Python environment and compile the Thumb fragment used by the public plugin example.

```sh
python -m pip install ./tools/hostsym './tools/scopt[hooks]'
echo '{"kind":"fragment","mode":"thumb","code":"00f0ff0000f10700"}' > hooks.jsonl
scopt compile-hooks hooks.jsonl --qemu third_party/common/qemu/build/qemu-system-arm --output hooks.so
SCOPT_HOOK_LIBRARY="$PWD/hooks.so" tests/integration/run_fastdyn_guest_code_fragment_smoke.sh
```

Compile against the exact unstripped x86-64 Linux ARM executable used at run time. The compiler binds QEMU's existing instruction-state recovery information, which identifies an instruction inside a Thumb IT block. A catalog for another executable fails registration. Recompile after rebuilding QEMU.

## Supported operations and lifecycle

The compiler accepts bounded little-endian A32 and Thumb scalar integer operations on r0–r12 and NZCV in a single-vCPU run. Memory, branch, PC, system and unsupported register operations fail compilation. AArch64, x86 and RISC-V fragment profiles currently lack offline implementations.

Plugins register the PC, instruction encoding profile and bytes during initialization. Matching fragments run in registration order. Each site and profile admits up to 128 instructions and 2048 bytes. IT/ECI state, a conflicting control-state callback, detour or PC modifier prevents execution. Read-only observers run before the fragment.

The example plugin lives in `tests/plugins/guest_code_fragments/`. Setting `SCOPT_HOOK_REQUESTS` to a writable JSONL file records requests during registration. A required fragment without a matching compiled function fails registration.
