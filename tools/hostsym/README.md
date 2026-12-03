# hostsym

`hostsym` proves properties of bounded x86-64 code fragments offline. Capstone
decodes the instructions. Z3 reasons about fixed-width arithmetic, x86 flags and
branch conditions. The tool accepts raw host bytes and has no dependency on scopt,
FastDyn snapshots or a running QEMU instance.

## Command line

With Python 3.12 or newer, install from the FastDyn checkout root.

```sh
python -m pip install -e tools/hostsym
hostsym --hex '48 89 f8 48 01 f0 48 29 f0 48 29 f8 c3' --register rax --equals 0
```

This fragment computes `((rdi + rsi) - rsi) - rdi`. The command proves
`rax == 0` for every input pair, including pairs for which the addition wraps.
Supply `--file PATH` to read a raw binary. The exit status is 0 for a proof, 1
when the solver finds an input that violates the claim and 2 for an inconclusive
analysis or invalid invocation.

Raw fragments use flat, byte-addressed RAM. Reads and writes require a concrete
effective address. The model assumes mapped memory and immutable instruction
bytes. Analysis stops before a near return or upon reaching the end of the
fragment. The Python API also accepts initial registers and RAM bytes and lets
the caller set path and instruction limits.

## Python API

```python
from hostsym.engine import execute_bytes
from hostsym.solver import constant_value

result = execute_bytes(bytes.fromhex("4889f84801f04829f04829f8c3"))
if result.complete:
    for path in result.paths:
        print(constant_value(path.regs["rax"], 8, path.cond))
```

Solver widths are in bytes. A constant requires a satisfiable path and an
unsatisfiable query for a different value. An unsupported operation, missing
memory model, timeout or exploration limit can leave a question open. Check
exploration completeness before using a conclusion about all exits.

The scopt adapter supplies the semantics for QEMU helper calls, guest-memory
accesses and translation-block exits. [scopt validator documentation](../scopt/docs/hostsym.md)

## LLVM function write footprints

`llvm/verify-argument-writes.cpp` checks which memory a function can write
on a normal return. It takes LLVM bitcode or text IR, a zero-based pointer
argument index, an allowed prefix length in bytes, and one or more function
names. The checker inlines local definitions in an analysis copy. It checks
each store's width, its constant pointer offsets and every arm of a pointer
merge. Destinations must lie inside either the given prefix or a static
stack allocation. An unproved instruction rejects the function.

Build and run with LLVM 20. Given bitcode for the implementation and its
callees, preserve the externally callable roots when internalizing.

```sh
clang++ $(llvm-config --cxxflags) -O2 tools/hostsym/llvm/verify-argument-writes.cpp \
  -o verify-argument-writes $(llvm-config --ldflags --link-shared --libs passes irreader --system-libs)
python3 tools/hostsym/llvm/test-argument-writes.py ./verify-argument-writes
llvm-link implementation.bc callees.bc -o linked.bc
opt -passes='internalize,globaldce,default<O2>' \
  -internalize-public-api-list=helper_vfp_adds,helper_vfp_subs,helper_vfp_muls,helper_vfp_divs \
  linked.bc -o reachable.bc
./verify-argument-writes reachable.bc 2 2 helper_vfp_adds helper_vfp_subs helper_vfp_muls helper_vfp_divs
```

The checker accepts ordinary LLVM arithmetic, selected arithmetic intrinsics,
and two precisely matched x86-64 integer assembly forms used by softfloat.
The integer minimum intrinsic is also supported. Indirect or returning
external calls, unknown assembly and volatile or atomic
memory accesses reject a proof. A nonreturning call immediately followed by
`unreachable` has no normal successor. The result concerns writes in the
supplied IR. A consumer must establish the native build identity, ABI, and
actual pointer supplied at each call site.
