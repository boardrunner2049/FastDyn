# Expanded application census

The eight-build pilot in `results/` is separate from the completed
[expanded census](ExpandedAnalysis.md). It has separate cohorts for upstream samples and
product firmware. Build variants, repetitions, and multiple applications within
one project do not become independent product families.

The profiler observes declared allocator **entries**, including failed attempts.
It does not measure successful allocations or lifetimes. Report API counters
separately: `realloc` can call `malloc`, and a language allocator can call TLSF.
Do not add nested calls, layers, or repeated runs to produce an allocation total.
Page-rounded projections are conditional on success and the chosen interception
layer; they are not measured sanitizer RSS. A program with no observed libc calls
can still allocate through a pool, slab, TLSF, or language-managed heap.

All source checkouts, SDKs, binaries, package downloads, FMUs, and run directories
belong outside version control. Only recipes and final compact evidence should
be committed. These campaigns use original guest allocators and the diagnostic
`heap_profile` plugin; they do not extend guarded UAF/OOB support to these targets.

## Zephyr

Use the Zephyr revision pinned in `build_corpus.py`, a west workspace, and Zephyr
SDK **0.17.2**, including `arm-zephyr-eabi`. The ordinary distribution's embedded
Newlib lacks retargetable locking needed by several samples. Do not disable that
requirement to force the builds through.

In addition to FastDyn's environment and Arm compiler, install `gperf`, `wget`,
`unzip`, `xxd`, `lsof`, CMake, Ninja and Device Tree Compiler. The optional campaign
Python dependencies include `west`, `natsort`, `tabulate`, `pyserial`, `ply`,
`anytree`, `junitparser`, `coverage`, `tqdm`, `patool`, `requests` and `semver`.
Run the following with `ZEPHYR_SOURCE` pointing to the pinned source and
`CAMPAIGN` pointing to a new output directory:

```bash
source fastdyn-env/bin/activate
cd "$ZEPHYR_SOURCE"
west update cmsis cmsis_6 mbedtls zcbor littlefs fatfs lvgl
west sdk install --version 0.17.2 --install-base "$SDK_BASE" \
  --toolchains arm-zephyr-eabi --no-hosttools
cd "$FASTDYN_CHECKOUT"
export ZEPHYR_TOOLCHAIN_VARIANT=zephyr
export ZEPHYR_SDK_INSTALL_DIR="$SDK_BASE/zephyr-sdk-0.17.2"
python "$ZEPHYR_SOURCE/scripts/twister" -T "$ZEPHYR_SOURCE/samples" \
  -p mps2/an385 -E "$CAMPAIGN/candidates.json" -O "$CAMPAIGN/plan"
python benchmarks/heap_profile/zephyr_campaign.py select \
  "$CAMPAIGN/candidates.json" "$CAMPAIGN/selected.json"
python "$ZEPHYR_SOURCE/scripts/twister" -b -j 8 --report-filtered \
  -T "$ZEPHYR_SOURCE/samples" -p mps2/an385 \
  -F "$CAMPAIGN/selected.json" -O "$CAMPAIGN/builds"
python benchmarks/heap_profile/zephyr_campaign.py inventory \
  "$ZEPHYR_SOURCE" "$CAMPAIGN/selected.json" "$CAMPAIGN/builds" \
  "$CAMPAIGN/inventory.json"
python benchmarks/heap_profile/zephyr_campaign.py run \
  "$CAMPAIGN/inventory.json" "$CAMPAIGN/runs" \
  --seconds 15 --repetitions 3 --jobs 4
python benchmarks/heap_profile/exercises.py "$CAMPAIGN/inventory.json" \
  "$CAMPAIGN/exercises.json" --supplement-only
python benchmarks/heap_profile/zephyr_campaign.py run \
  "$CAMPAIGN/exercises.json" "$CAMPAIGN/exercise-runs" \
  --seconds 40 --repetitions 3 --jobs 4
```

Selection chooses one configuration per source directory, runnable first and
then lexicographic name. It does not inspect allocator use. Preserve the build
report even when Twister returns nonzero. The inventory retains failures and
hardware-filtered cases. Sample test fixtures are identified separately.
Save `twister.json` and `testplan.json` before an `--only-failed` retry: Twister
can replace the reports and remove earlier filtered-case reasons. That happened
in this measurement; the 58 unbuilt Zephyr entries are retained with their
unavailable individual reasons disclosed.

The MPS2 machine has 16 MiB external RAM in addition to its native internal
memory map. The firmware's upstream board configuration remains unchanged.
Each run has private RAM, UART logs, QMP and monitor endpoints. Upstream console
assertions establish the stated sample behavior; a boot message or `main` entry
alone does not. Shell/network samples require a declared stimulus before they
can count as exercised. A finite observation window is not a physical-board
allocation rate, and parallel diagnostic runs are not timing benchmarks.

## RIOT

Use RIOT **2025.10**, commit `0b9def6ea710480d2a9069e1317781f811417b84`. The
initial board is `microbit`, whose QEMU machine supports ARM Cortex-M0. Build
every tracked example Makefile, retaining failures and component-only targets:

```bash
python benchmarks/heap_profile/riot_campaign.py "$RIOT_SOURCE" "$CAMPAIGN/riot-builds"
python benchmarks/heap_profile/riot_campaign.py "$RIOT_SOURCE" "$CAMPAIGN/riot-builds" \
  --execution-inventory "$CAMPAIGN/riot-inventory.json"
python benchmarks/heap_profile/zephyr_campaign.py run \
  "$CAMPAIGN/riot-inventory.json" "$CAMPAIGN/riot-runs" \
  --seconds 10 --repetitions 3 --jobs 4
```

The shared execution harness uses `family` to select the validated machine/ABI
configuration. RIOT's profile separates libc wrappers, TLSF, fixed-size memarrays,
and MicroPython GC entry points. Missing or inlined symbols are explicit coverage
limits. GC reclamation is not necessarily a call to `gc_free`. A language runtime
inside a statically reserved pool must not be reported as “no dynamic allocation.”

## NuttX application workloads

First prepare the pinned `nuttx/` and `apps/` trees using `build_corpus.py`.
The following recipe rebuilds that dedicated source checkout from
`qemu-armv7a:nsh` plus `nuttx_apps.config`; do not use a checkout containing
unrelated local configuration work. The runner exercises JSON, Lua, pipe I/O,
`popen`, `system`, C++ construction, shared memory and TIFF output. Each command
sequence has explicit result checks. This is **one firmware build with eight
workloads**, not eight independently developed firmwares.

```bash
python benchmarks/heap_profile/build_corpus.py "$CORPUS" --targets nuttx
python benchmarks/heap_profile/nuttx_campaign.py "$CORPUS" "$CAMPAIGN/nuttx-build"
python benchmarks/heap_profile/zephyr_campaign.py run \
  "$CAMPAIGN/nuttx-build/inventory.json" "$CAMPAIGN/nuttx-runs" \
  --seconds 60 --repetitions 3 --jobs 3
```

The merger checks that every requested Kconfig option actually took effect.
The ELF and `.config` are copied into the private build output. The guest's
existing `/tmp` filesystem receives the TIFF output; no new mount is needed.
The configured local-stream and local-datagram demos collide on their builtin
command names, so neither is counted as exercised.

## Product workloads

Initialize the checkout's pinned Rumoca and Modelica submodules and install the
toolchain prerequisites documented in `docs/FlightControllerSimulation.md`.
Rumoca additionally needs `libudev-dev` for its default gamepad feature. Its
pinned Rust toolchain must be active, with `cargo` on `PATH`. Initialize
`third_party/courbet_deps/fire_modelica_models` for PX4. Run
`python utils/setup_fire_toolchain.py` to fetch pinned FMI headers and install
`tomli-w` in the FastDyn environment for configuration serialization.

```bash
python benchmarks/heap_profile/products.py "$CAMPAIGN/products" \
  --targets copter px4 --repetitions 3 --sample-memory
```

The runner uses the existing firmware/configurations and public run API. It
expands the pinned Modelica library into named package roots required by the
pinned compiler. It privatizes writable RAM, logs, QMP, MAVProxy working
directories and the documented swarm ports. Runs remain sequential because the
legacy GPS-input service uses a fixed port.

ArduCopter and PX4 execute the existing complete flight missions, through landing
and disarming. The inputs are the repository's **already tracked** ArduCopter
4.6.2 and PX4 1.17.0 ARM ELFs; this study did not rebuild those two inputs or add
firmware binaries. Their hashes are retained in every run. See the existing
[flight-controller guide](../../docs/FlightControllerSimulation.md) and
[PX4 profile](../../virtuals/physics/flight_controllers/courbet/px4/fmu_v6c/README.md)
for toolchains, slicing/ABI checks, hardware substitutions and source provenance.
Replacing an ELF requires regenerating and validating its execution configuration;
an upstream source rebuild is not claimed to reproduce these ELF hashes bit for bit.

Optional `--targets rover plane` attempts configuration and mission upload,
followed by telemetry monitoring. Those attempts did not complete here and are
excluded from verified workload counts. They remain members of the ArduPilot
project family. The generated configuration, firmware hash, operation
evidence and per-entry counts accompany each result. A timeout or failed helper
is not successful evaluation. The stored runtime is diagnostic wall time, not a
sanitizer speed comparison.

## Export and review

`campaign_summary.py` accepts repeated `--campaign NAME INVENTORY RUN_DIRECTORY`
and `--products NAME RUN_DIRECTORY` arguments. Later declarations supersede
earlier results for the same application, including failures; it never chooses
the best repetition. It preserves old rows with `primary=false`. This permits a
declared serial-startup fix or longer observation window without counting the
application twice. All repetitions of the primary workload must pass to call it
exercised. Examples:

```bash
python benchmarks/heap_profile/campaign_summary.py "$CAMPAIGN/results" \
  --campaign zephyr "$CAMPAIGN/inventory.json" "$CAMPAIGN/runs" \
  --campaign zephyr-exercises "$CAMPAIGN/exercises.json" "$CAMPAIGN/exercise-runs" \
  --campaign riot "$CAMPAIGN/riot-inventory.json" "$CAMPAIGN/riot-runs" \
  --campaign nuttx "$CAMPAIGN/nuttx-build/inventory.json" "$CAMPAIGN/nuttx-runs" \
  --products products "$CAMPAIGN/products"
python benchmarks/heap_profile/campaign_plot.py "$CAMPAIGN/results"
```

The plot needs Matplotlib. Only compact **final** measurements, inventory,
derived tables and plots belong in version control. Generated firmware,
downloaded trees, FMUs, build caches and console logs stay in the chosen output
directories. `expanded_results/` records the actual campaign ordering, revisions,
hashes, requests, primary/excluded statuses, variability and sampled product
memory. Early runs predate runner/QEMU-binary hash capture; their metadata does
not pretend to contain those unavailable fields.
