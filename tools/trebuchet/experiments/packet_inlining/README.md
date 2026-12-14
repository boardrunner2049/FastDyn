# Packet helper-inlining benchmark

`replay.py` measures warm execution of full O4 artifacts for the semihosting FreeRTOS Packet workload on Linux x86-64. It also accepts diagnostic derivatives of the same cache. Pass a duplicate of the baseline under a second name to measure A/A variation. Each arm runs the same firmware, QEMU executable, input and runtime settings.

The December 13 measurements used the compiler and scripts at
`c5d8067d582db49766a88cfd468c90ec92cbc33f`. For an exact source reproduction,
run the following command from the FastDyn repository. Install scopt from that
checkout and follow the [instructions at the measured commit](https://github.com/boardrunner2049/FastDyn/blob/c5d8067d582db49766a88cfd468c90ec92cbc33f/tools/trebuchet/experiments/packet_inlining/README.md).

```sh
git worktree add --detach ../fastdyn-packet-dec13 c5d8067d582db49766a88cfd468c90ec92cbc33f
```

To compare the historical pass settings with current `O4` on a new
capture, use the preparation and replay commands below.

## Fixture and artifacts

The fixture uses the Cortex-M3 MPS2 Packet (`compute`) firmware, compiled at `-O0`. `semihost.patch` contains the change to its six reporting functions used by the timed image. It writes `START` at `vComputeWindowStart` and `DONE` at `vComputeDone`, followed by all 16 result words as one 128-character hexadecimal line. Apply the patch to the **fixture copy** before building. Use a fresh work directory because fixture preparation rewrites its input corpus.

```sh
export TREBUCHET_WORK=/absolute/path/to/new-work
export TREBUCHET_WORKLOAD=compute
export TREBUCHET_QEMU=/absolute/path/to/qemu-system-arm
qemu=$TREBUCHET_QEMU
experiment=$PWD/tools/trebuchet/experiments/packet_inlining
tools/trebuchet/trebuchet.sh fixture firmware
demo=$TREBUCHET_WORK/FreeRTOS/FreeRTOS/Demo/CORTEX_MPS2_QEMU_IAR_GCC
patch -d "$demo" -p1 < "$experiment/semihost.patch"
tools/trebuchet/trebuchet.sh fixture build
```

The recorded Packet executable was SHA-256 `31d3ac5033c12d116ac203ebd5c40beaaae51259b5241994575fc05e5eb4d614` and the runtime was `7e40ae4dbadd67c7d8d83971feb5b8f45631fe72f44036a3af440d93dde25249`. A fresh build or host can have different identities. Capture and import the matching sealed cache on the replay host. The launch consumed here is for the standalone semihosting firmware. It uses `-M cortexm,memory-backend=ram0`, `-cpu cortex-m3`, `-accel tcg,thread=single,tb-size=32,supercache=...`, `-semihosting`, 8 MiB of RAM at `0x20000000` and a 1 MiB input RAM bank at `0x21000000`. The QEMU `loader` device copies the input into that bank. Set `disable_aslr` in the compiled launch. The runtime signature also covers host mappings and library identity.

Generate the capture with scopt and its dependencies on `PYTHONPATH`, ARM GNU binutils and a host GDB with Python. Supply the same QEMU environment layout and helper effects used during compilation. Set `SCOPT_ENVLAYOUT_PATH` to the directory containing the digest-named layout and `SCOPT_HELPER_EFFECTS_PATH` to the corresponding helper-effects directory. The following command takes a known v7-capable QEMU at `$qemu`.

```sh
elf=$TREBUCHET_WORK/compute/fw/O0/RTOSDemo.out
corpus=$TREBUCHET_WORK/inputs
training=$TREBUCHET_WORK/packet-training
out=$TREBUCHET_WORK/packet-comparison
python3 "$experiment/prepare.py" --qemu "$qemu" --elf "$elf" \
  --train "$corpus/train/compute/"train-{1,2,3}.bin --out "$training"
prep=$training/sealed
snapshot=$(cat "$training/snapshot")
merged=$training/merged.json
calls=$training/calls.json
identity=$training/runtime.json
heldout=$corpus/heldout/compute
```

Use the three training inputs for the merged edge profile, with `steady@vComputeWindowStart,end@vComputeDone` resolved against the measured ELF. Collect complete per-call-site counts on `train-1` and reuse that file for every candidate. Use the matching QEMU environment layout and helper effects. The full optimizer command for the baseline is shown below. `--v6-exe`, `--v7-trusted-exe` and `--v7-member-skip-exe` describe capabilities of the known matching runtime in this experiment.

```sh
mkdir -p "$out"
git show c5d8067d582db49766a88cfd468c90ec92cbc33f:tools/scopt/pipelines/O4-r7.toml |
  sed 's/^name = "O4-r7"$/name = "packet-control"/' > "$out/packet-control.toml"
qsha=sha256:$(sha256sum "$qemu" | cut -d' ' -f1)
python3 -m scopt optimize "$snapshot" --pipeline "$out/packet-control.toml" \
  --profile "$merged" --helper-site-profile "$calls" --prep "$prep" \
  --elf "$elf" --runtime-identity "$identity" --qemu "$qemu" \
  --v6-exe "$qsha" --v7-trusted-exe "$qsha" --v7-member-skip-exe "$qsha" \
  --store "$out/baseline" --json > "$out/baseline-receipt.json"
```

On a QEMU with a linked specialization catalog, use `QEMU_TCG_HELPER_SPECIALIZE=on` for capture and pass `--helper-spec` to both optimizer invocations. Preparation records the SCM specialization mode in the replay launch. Build the production candidate with `--pipeline O4` and a fresh output store. For the switch study use `--pipeline study-switches`. For a custom experimental policy supply its TOML path and a fresh output store. Use the `cache.sc` under each final receipt's `artifact_dir`. The `native-generations/` artifact contains only the first stage. In the reference baseline the native compiler admitted two helper sites, the downstream passes converged in two rounds and the linker emitted 65 firmware regions. The standard capture and profile tooling is documented in the [FreeRTOS O4 experiment](../o4_fixed_point/README.md) and [scopt O4 guide](../../../scopt/docs/O4.md).

The experimental TOMLs are copies of the indicated base pipeline with distinct names. Change only the listed pass parameter for each arm.

| Arm | Base | Pass | Parameter |
| --- | --- | --- | --- |
| Real CALL | `study-switches` | `host-inline` | `trusted_switch_call_frame = true` |
| Direct return | `study-switches` | `host-inline` | `trusted_switch_direct_return = true` |
| Register-clear cleanup | `study-switches` | `host-inline` | `trusted_trim_return_clears = true` |
| Branch threading | `packet-control.toml` | `firmware-inline` | `private_branch_threading = true` |
| Read forwarding | `packet-control.toml` | `firmware-inline` | `private_read_forwarding = true` |

For a read-forwarding sham with the same layout, replace `python3 -m scopt` in the candidate build with `python3 "$experiment/read_control.py"` and choose a fresh `--store`. This control preserves the thunks and restores their jumps to the original lookup paths. Compare the published baseline, a duplicate baseline, candidate and control together.

### Ordinary warm baseline

Add `--ordinary-warm` to the preparation command to train
`$training/ordinary.sc` on the same Packet ELF and training inputs with
ordinary FastDyn translation. This is a separate capture from the sealed
input to the optimizer. Set `O4_ARTIFACT` to the `artifact_dir` in the O4 compile receipt. The command measures
the two caches with one QEMU executable and verifies each output against
the stock guest. The O4 arm uses sealed replay with immutable firmware.
The warm arm uses default restore. An untimed run for each input checks
ordinary cache restoration and entry into the optimized regions.

```sh
python3 "$experiment/replay.py" --launch "$prep/launch.json" \
  --stock-qemu "$STOCK_QEMU" --cpu "$CPU" --blocks 12 \
  --ordinary-warm warm --arm "warm=$training/ordinary.sc" \
  --arm "O4=$O4_ARTIFACT/cache.sc" \
  --input "$corpus/final/compute/final-1.bin" \
  --input "$corpus/final/compute/final-2.bin" \
  --input "$corpus/final/compute/final-3.bin" --out "$out/warm-vs-o4"
```

## Replay and analysis

```sh
python3 "$experiment/replay.py" \
  --launch "$prep/launch.json" --stock-qemu /usr/bin/qemu-system-arm \
  --input "$heldout/heldout-1.bin" \
  --arm "baseline=$baseline_cache" --arm "duplicate=$baseline_cache" \
  --arm "candidate=$candidate_cache" \
  --cpu 15 --blocks 12 --seed 20261212 --out "$out/heldout"
```

Choose an available CPU and keep its SMT sibling idle. `--out` must be new. The script checks each input against stock QEMU on the `mps2-an385` board and verifies the packet counters. Qualification then requires all 16 words to match and positive firmware-region entries in a trusted, composed v7 replay. Timed runs check the same words with diagnostic counters disabled. Only host monotonic time between the two guest marker lines contributes to a sample. Capture, optimization, cache copying, process startup and result printing precede or follow that interval.

For a comparison of two QEMU builds, capture and compile each arm against its own matching executable. Supply the reference launch via `--launch` and the other one via `--arm-launch candidate=/path/to/launch.json`. Repeat the override for each arm that uses the second executable. The harness checks that both launches have identical firmware bytes, machine arguments and environment settings. Each sample retains its process-lifetime monotonic timestamps and the busy fraction of the chosen core's SMT siblings, when present.

For confirmation, pass three separate `--input` arguments for `final-1.bin`, `final-2.bin` and `final-3.bin` and use a fresh `--out`. A balanced design cycle has one row per arm for even arm counts and two rows per arm for odd counts. Whole cycles balance arm positions and order. Within each block, `replay.py` shuffles the inputs and runs every arm for each input. `summary.json` gives the median paired baseline/candidate time ratio, with a percentile 95% interval from 20,000 whole-block bootstrap samples. Above one favors the candidate. The multi-input estimate first sums the fixed input times within each block. It also reports each input separately. `design.json` binds executable, firmware, inputs and caches by hash. `oracle.json`, per-arm v7 counters and `samples.json` retain the correctness and timing evidence.

To check execution of the forwarded reads separately from timing, run the following command with a symbolized x86-64 QEMU and a Python-enabled GDB. The probe finds the two retargeted jumps in each changed private member by comparing the candidate with its same-layout control. It verifies their installed bytes, enables breakpoints at `START`, disables them at `DONE` and checks the full stock output. On the recorded heldout input, all six continuations executed. The result gives a presence or absence for each continuation.

```sh
python3 "$experiment/probe_reads.py" --launch "$prep/launch.json" \
  --candidate "$candidate_cache" --control "$control_cache" \
  --input "$heldout/heldout-1.bin" --oracle "$out/heldout/oracle.json" \
  --out "$out/read-probes"
```
