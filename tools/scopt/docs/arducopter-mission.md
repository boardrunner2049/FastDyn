# Scopt on the ArduCopter 4.6.2 mission

The workload is the Courbet STM32F427 rehost in `configs/copter462.toml`. It runs the checked-in Cortex-M4 ArduCopter firmware, the FMI 3 quadrotor plant, MAVProxy and the MAVLink mission helper. The helper uploads the mission, arms the vehicle, starts AUTO, follows the waypoints and confirms a landing. See [the flight-controller setup](../../../docs/FlightControllerSimulation.md).

## Capture an ordinary SuperCache

1. Build the flight-controller plugin, QEMU and FMU using the flight-controller setup. Make a working copy of the config in `configs/` so its relative paths still resolve. Give this run its own RAM backing files, QMP socket, monitor and helper ports. Use the same paths for successive flights.
2. Build the quadrotor FMU once. Use the unpacked output from that same build with `build = false` under `[FMU.models.quadrotor]`. FastDyn fingerprints the native FMU path and modification time. Its packaged mode extracts the library to a fresh directory on each run, which changes that fingerprint. The unpacked build supplies both the model description and its matching library from a stable path.
3. Set `[Machine].supercache` to an absolute working cache filename and `supercache_flat = false`. Keep the original icount shift of 5 and 1 ms timer. Use a disposable work directory outside the source tree. The launcher recreates it, so keep the cache and capture outside that directory.
4. Start with fresh RAM and an empty cache directory. Run the mission with the same fixed host address layout used by the patched QEMU. Allow the mission process to finish and QEMU to exit cleanly so it flushes the capture. FastDyn uses `lsof` for monitor-based shutdown. Sending QMP `quit` after the mission helper exits successfully also flushes the capture.

With `CFG`, `SC`, `WORK` and `OUT` set to the config, configured cache path, run directory and experiment directory, respectively, the capture and import commands are

```bash
QEMU_SC_CAPTURE="$OUT/mission.scm" setarch x86_64 -R fastdyn run -c "$CFG" --work-dir "$WORK"
mkdir -p "$OUT/reference"
cp --sparse=always "$SC" "$OUT/reference/fw.sc"
cp "$SC.fastdyn.json" "$OUT/reference/fw.sc.fastdyn.json"
SNAPSHOT=$(python3 tools/scopt/experiments/import_copter_mission.py \
    --fastdyn-src "$PWD" --config "$CFG" --cache "$OUT/reference/fw.sc" \
    --capture "$OUT/mission.scm" --virtuals "$WORK/virtuals/virtuals.txt" --store "$OUT/store")
scopt sfb package "$SNAPSHOT" --store "$OUT/all" --out "$OUT/all.json"
```

Use the scopt Python environment for the import and packaging commands. Point `SCOPT_ENVLAYOUT_PATH` at the layout for the QEMU build. The importer uses the generated FastDyn manifest, checks the config and virtuals against their captured digests, and records the runtime and admission facts.

## Train and replay

Restore a sparse copy of the frozen reference cache and its companion manifest to their configured paths before each warm launch. Reset the run's disposable RAM backing files after QEMU exits. To train on the full mission, run with `QEMU_SC_PROFILE="$OUT/mission.qprof"` and preserve the working cache after that run. Its newly translated blocks are needed to join the profile. Whole-run profiling uses the phase name `boot`, which includes the flight and landing.

```bash
bundle_field() {
    python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' \
        "$SNAPSHOT/bundle.json" "$1"
}
scopt profile ingest "$OUT/mission.qprof" --staged-sc "$SC" --snapshot "$SNAPSHOT" \
    --bundle-id "$(bundle_field bundle_id)" --contract-id "$(bundle_field contract_id)" \
    --runtime-identity "$SNAPSHOT/runtime_identity.json" --out "$OUT/profile.json"
scopt sfb package "$SNAPSHOT" --profile "$OUT/profile.json" --phase boot \
    --entry-coverage 90 --store "$OUT/hot" --out "$OUT/hot.json"
```

Only time published artifacts. Stage a fresh copy of the artifact's `cache.sc` at `$SC` with the original, matching `$SC.fastdyn.json` before each flight. Leave capture, profiling and statistics disabled for timing. The uncached reference uses a copy of the same config with the two SuperCache settings omitted. The warm reference uses the frozen, unmodified cache.

Scopt's packaged O4 preflight requires a sealed, icount-off capture. The mission uses instruction-counted time to drive the plant and IRQ 66. The guarded TB-chaining validator reports two admission failures for this mission. Its CPU allowlist covers Cortex-M3, and this rehost uses Cortex-M4. Its asynchronous-plugin exclusion also names the ArduPilot virtual. The ordinary icount-entry rewrite preserves the entry's interrupt and instruction-count checks.

## Reference measurement

On an Intel Xeon w5-3435X, four balanced rounds of this mission produced the following times. Each of the 16 flights reached waypoint 5, exceeded 10 m and landed. Launch-to-landing and mission-start-to-landing times are medians. Speedups use the geometric mean of the four within-round launch-to-landing ratios.

| Configuration | Launch to landing | Mission start to landing | Speedup over uncached FastDyn |
|---|---:|---:|---:|
| Uncached FastDyn QEMU | 50.02 s | 20.28 s | 1.00× |
| Unmodified warm SuperCache | 49.53 s | 19.80 s | 0.98× |
| Scopt, all 31,757 eligible blocks | 38.51 s | 16.89 s | 1.30× |
| Scopt, one profile-selected block | 37.23 s | 15.98 s | 1.34× |

The one-block cache gave a 1.37× launch-to-landing speedup over the unmodified warm cache. ArduCopter's `__idle_thread` at `0x081721b8` branches to itself. It accounted for 3,765,244,511 of 4,044,137,589 TB entries in whole-mission training. Repeated entries run the TCG icount check back to back. On this host, scopt's rewrite lets the next load of the low half of the counter forward from the previous 16-bit store. A separate diagnostic flight matched the rewritten prefix in QEMU memory and sampled the vCPU host instruction pointer inside it. This one change also gave a 1.30× speedup over uncached FastDyn over a fixed 100 simulated seconds (40–140 s on the plant clock).

The input ELF SHA-256 was `3fc6ee14e94f5f8b4133b06747145a8e40c7755940b9f87fdab1ad4323c0aa8c`. The warm snapshot ID was `sha256:8e8e3027808d8b997d89df490124894832e1e4f882d7e2a450b35d464207ba07`. Training and timing used the same mission with separate launches.

## WHOPR reference for native pass experiments

Reimport the published one-block cache with its matching derived capture and FastDyn manifest. Run the full mission in profile mode on this reimport and ingest the profile against its new snapshot ID. The native pass reference retains the one-block idle-loop rewrite and adds the private regions from the following build.

```bash
scopt optimize "$HOT_SNAPSHOT" --pipeline arducopter-whopr --profile "$HOT_PROFILE" \
    --prep "$PREP" --elf "$FIRMWARE" --v7-exe "$VERIFIED_QEMU_SHA256" --store "$OUT/whopr"
```

The mission uses Cortex-M4 floating-point context, instruction-counted time and a periodic interrupt. WHOPR preserves the ordinary entry poll, instruction accounting and recovery data. It patches verified direct TB-chaining slots, leaves dynamic lookup and returns with QEMU, and drops private continuations that these side exits made unreachable. Four partitions plan roots with at least 100,000 observed calls. The price model rejected every region once it accounted for the public returns. This experimental reference disables that price gate so that a pass can be compared against an active WHOPR build.

On the profiled 32,001-TB cache, WHOPR emitted 12 regions with 55 members. A diagnostic flight reached mission item 5, climbed to 15 m and landed. `QEMU_SC_V7_STATS` recorded safe mode, 12 activations, 104,449 successful region-entry lookups, zero dependency refusals and zero trusted activations. Those lookups are loader counters. The pass timings use independent flights with profiling and counters disabled.

For the independent pass timings, placement checks and production comparison, see the [ArduCopter native BOLT pass report](arducopter-native-bolt.md).
