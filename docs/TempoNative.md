# Native Tempo participant

FastDyn owns `adapters/tempo/`, an optional native adapter against installed
Tempo public headers/library. Tempo has no QEMU/FastDyn dependency. FastDyn's
Meson build detects `tempo` and `json-c` with pkg-config and otherwise skips this
adapter. No Python callback executes in the grant/stop/query/event loop.

The initial profile is deliberately source-only. The guest starts paused under
deterministic instruction-count time, and accepts positive conservative grants.
It has no modeled input ports. An optional INT64 output named `stop` emits every
externally requested early STOP at the **observed guest time**. Normal deadline
stops are runtime observations and do not invent model events. This is not a GPIO,
network or arbitrary device-I/O adapter: those interfaces need timestamped effect
and input application contracts. Guest host output such as semihosting is allowed
only for this irrevocable conservative profile. No complete device restoration,
reset, algebraic evaluation, numerical trials or Time Warp is advertised.

Virtual time is QEMU's deterministic instruction-count model, not a claim of
hardware-cycle accuracy. The example uses `shift=5`, or 32 ns per retired
instruction. Its adapter resolution is 32 ns. Query results are authoritative;
requested time is never substituted for reached time.

## Absolute deadlines and early stops

FastDyn's QEMU extension `run-until(deadline)` replaces the old outstanding
budget while the VM is paused/prelaunch, installs its timer, then resumes.
A running VM, past/equal deadline or deadline beyond signed 64-bit virtual time
is rejected without changing its budget. This is an additive generic QMP API;
legacy cumulative `run-for` is unchanged. The patch is
`patches/qemu-budget-absolute-deadline.patch`, against the pinned QEMU commit
`51ae96fed4afb2bfb05538c27c509d3d98c1c34f`. Apply it to a clean matching checkout.
Do not reapply the older combined icount patch: this base already contains it.

The native client rejects QEMU without `run-until`. It verifies paused state,
queries actual current time and exact-stop mode, sends the absolute deadline,
waits for STOP, and queries again. STOP can precede the command's reply; it is
retained. The reply merely acknowledges a grant. Unused budget after an early
stop is replaced, never added to `target-currenttime`. No second owner may move
the clock. Overshoot, regression, reset, shutdown, mismatched request IDs,
malformed/oversized frames and loss of the exact-mode guarantee fail the run.

The current FastDyn baseline had commented out the call enabling exact budget
stops despite forwarding the configuration setting. This change restores that
existing call. A live pre-fix run reported `exact=false` and was rejected; the
post-fix run landed on all twelve deadlines. A configuration flag alone is not
used as evidence of actual stopping behavior.

QMP uses bounded newline-delimited JSON on one ordered Unix stream. Partial
reads/writes are handled. Requests carry monotonically increasing IDs. Frames
are limited to 65536 bytes and parser depth to 32. Deadlines for host I/O use a
monotonic wall clock, independently of simulation time. Close releases only the
connection; the launcher owns and cleans up the guest process group. No reconnect
or reset recovery is attempted after protocol failure.

## Public ownership and capabilities

`fastdyn_tempo_open` consumes a `FastdynTempoConfig` with Tempo ABI/version and
structure size, socket, timeout and declared resolution. It connects and checks
the real protocol before binding. After successful `tempo_runtime_bind`, Tempo
owns exactly one destruction; on a bind failure the caller frees the instance.
`fastdyn_tempo_error` retains the adapter diagnostic. Callback failure propagates
to Tempo's participant error.

The advertised mask is VARIABLE_STEP, PRE_EVENT, EARLY_RETURN and OUTPUT_BOUND
(0x102c). Output bounds are open at observed local time; the adapter never claims
that an empty host receive buffer excludes a same-time future stop. With no
modeled inputs, grants can stop at the pre-event boundary; a closed grant permits
the adapter to return the weaker pre-event phase. Internal firmware state is not
an exact input API. Connecting input ports or requesting restoration is rejected.

`fastdyn_budget_open/grant/wait/query/pause/close` expose the native protocol
client separately. One owner and one outstanding grant are permitted. On error,
close the client and fail the run. A pause requests an external synchronization
stop; wait reports the resulting actual tag. It does not invent a predetermined
event timestamp.

## Reproduce

Set `FASTDYN_ROOT`, `TEMPO_SOURCE`, `QEMU_SOURCE` and a new `WORK` directory to
configured absolute paths. QEMU_SOURCE must be the pinned checkout above, or the
same checkout with this patch already applied. The example uses a fresh isolated
build; it does not delete existing user builds.

```sh
# Install the Tempo SDK (the adapter never uses private includes).
meson setup "$WORK/tempo-build" "$TEMPO_SOURCE" --prefix="$WORK/tempo-sdk" -Dfmi=disabled
meson compile -C "$WORK/tempo-build"
meson install -C "$WORK/tempo-build"
# Set this to the installed pkg-config directory printed by installation.
export TEMPO_PKGCONFIG

# Apply only if not already present.
git -C "$QEMU_SOURCE" apply "$FASTDYN_ROOT/patches/qemu-budget-absolute-deadline.patch"
mkdir -p "$WORK/qemu-build"
cd "$WORK/qemu-build"
"$QEMU_SOURCE/configure" --target-list=arm-softmmu --enable-plugins \
  --disable-docs --disable-werror --disable-gtk --disable-sdl --disable-vnc --disable-slirp
ninja -j 6 qemu-system-arm

meson setup "$WORK/fastdyn-build" "$FASTDYN_ROOT" \
  --pkg-config-path="$TEMPO_PKGCONFIG" -Dqemu_path="$QEMU_SOURCE" \
  -Ddevice_models=false -Denable_phy=false
meson compile -C "$WORK/fastdyn-build"
# Use the project's Python environment/dependencies and public run API.
export FASTDYN_PYTHON
# Firmware source and reproducible build already live in FastDyn.
"$FASTDYN_ROOT/tests/firmwares/world_rlc_gpio/build.sh"
```

The qemu build directory is explicit in the rendered configuration, so it need
not be the default in-tree location recorded in FastDyn's build metadata.
Render two fresh configurations (all settings remain in TOML):

```sh
"$FASTDYN_PYTHON" - <<'PY'
import json, os
from pathlib import Path
from string import Template
root, work = Path(os.environ['FASTDYN_ROOT']), Path(os.environ['WORK'])
template = Template((root / 'adapters/tempo/guest.toml.in').read_text())
for mode in ('runtime', 'retarget'):
    values = dict(qemu=work/'qemu-build/qemu-system-arm', qmp=work/f'{mode}.qmp',
                  ram=work/f'{mode}.ram', plugin=work/'fastdyn-build/libfastdyn.so',
                  firmware=root/'tests/binaries/world_rlc_gpio/world_rlc_gpio.elf')
    (work/f'{mode}.toml').write_text(template.substitute(
        {key: json.dumps(str(value)) for key, value in values.items()}))
PY
for mode in runtime retarget; do
  "$FASTDYN_PYTHON" "$FASTDYN_ROOT/adapters/tempo/smoke.py" \
    --config "$WORK/$mode.toml" --mode "$mode" --work-dir "$WORK/$mode-run" \
    --probe "$WORK/fastdyn-build/adapters/tempo/fastdyn_tempo_probe"
done
```

`smoke.py` only configures/launches/reaps via `fastdyn.run_config`; the native
probe performs every repeated grant and exchange. The runtime test requests
500000, 1000000, …, 6000000 ns and checks all twelve actual reached tags. The
retarget test grants 60 s, waits for observed positive progress, requests an
external stop, and replaces the remaining budget with `observed+500000 ns`.
It checks exact arrival at that shorter deadline. The early stop's time can vary
with host scheduling; it is recorded, not chosen from wall-clock duration.

Protocol tests require the installed SDK but no QEMU:

```sh
PKG_CONFIG_PATH="$TEMPO_PKGCONFIG" "$FASTDYN_PYTHON" -m pytest -q \
  "$FASTDYN_ROOT/tests/unit/test_tempo_native.py"
# Optional native client/adapter sanitizer run:
PKG_CONFIG_PATH="$TEMPO_PKGCONFIG" FASTDYN_NATIVE_TEST_CFLAGS='-fsanitize=address,undefined -fno-omit-frame-pointer' \
  "$FASTDYN_PYTHON" -m pytest -q "$FASTDYN_ROOT/tests/unit/test_tempo_native.py"
```

The deterministic peer tests preserve a 300000 ns early STOP as an exact event,
including its next microstep at a native event observer, and verify rescheduling.
They also test fragmented messages, STOP-before-reply, stale IDs, old protocol,
inexact stops, malformed clock fields, oversized frames, overshoot, worker death
and shutdown. Both normal and sanitizer runs passed 12 tests. Live evidence:
12/12 deadlines exact; one positive early stop at 4803168 ns, old deadline
60000000000 ns, replacement and reached time both 5303168 ns. No CPU/RAM snapshot
is used or advertised. This is conservative native evidence, not optimistic
firmware support or arbitrary co-simulation I/O support.


## Validation record

Inspected FastDyn base `dd2205ca74d04f9de52aa25f97e23651fa279a24` and QEMU
base `51ae96fed4afb2bfb05538c27c509d3d98c1c34f`. The tested QEMU patch commit
is `a30a2f7` (the patch above is identical). GCC 9.5.0, Python 3.12 and a Linux
x86_64 host were used. The existing minimal workload passed through `run_config`.
The full unit suite passed **364 tests, 21 skipped** with its checkout prerequisites
available. Earlier failures identified the absent CMSIS-SVD catalog and QEMU
headers, not adapter failures. Initialize the catalog and expose the matching
QEMU plugin headers when running the broader suite:

```sh
git -C "$FASTDYN_ROOT" submodule update --init third_party/common/cmsis-svd-data
# The checkout model builder expects third_party/common/qemu or a qemu/ link.
# CPATH also supplies headers to tests invoking clang directly.
CPATH="$QEMU_SOURCE/include" PKG_CONFIG_PATH="$TEMPO_PKGCONFIG" \
  "$FASTDYN_PYTHON" -m pytest -q "$FASTDYN_ROOT/tests/unit"
```

These are correctness checks, not a performance comparison. The native adapter
uses only installed Tempo headers and its shared library; no internal test
library is linked. The optional package is skipped when that SDK is absent.

## Tempo Python/TOML configuration plugin

FastDyn also owns `src/fastdyn/tempo.py`, an optional setup-only plugin for Tempo's
public `tempo.native` interface. It declares the optional INT64 `stop` port and
creates the same native adapter once at compilation. Every descriptor callback
remains C. It does not introduce a Python grant/STOP/exchange loop. The launcher
still owns guest lifetime; the plugin requires a running paused guest and releases
only its QMP connection on destruction.

```toml
[runtime]
end_time = "6ms"
plugins = ["fastdyn.tempo"]
[[regions]]
name = "firmware"
execution = "event"
[coordination]
mode = "conservative"
window = "0.5ms"
[[participants]]
name = "guest"
type = "fastdyn"
qmp_socket = "configuration.qmp"
resolution_ns = "32ns"
timeout_ms = 10000
stop_output = true
```

Socket paths resolve relative to the Tempo TOML file, including nested
configuration, or the working directory for Python dictionaries. Unknown keys,
invalid timeouts/resolution and nonboolean stop_output fail setup. The native
library still validates the live paused/exact/absolute-deadline contract and
reports actual guest time. Unsupported restoration is not added by the plugin.

After the earlier native build, install Tempo's Python control plane into the
same configured environment, render a fresh guest configuration, and use the
existing smoke launcher in configuration mode:

```sh
"$FASTDYN_PYTHON" -m pip install -e "$TEMPO_SOURCE"
export FASTDYN_TEMPO_LIB="$WORK/fastdyn-build/adapters/tempo/libfastdyn_tempo.so"
export TEMPO_LIB="$(PKG_CONFIG_PATH="$TEMPO_PKGCONFIG" pkg-config --variable=libdir tempo)/libtempo.so"
# Save the Tempo TOML above as $WORK/tempo-configuration.toml.
"$FASTDYN_PYTHON" - <<'PYCODE'
import json, os
from pathlib import Path
from string import Template
root, work = Path(os.environ['FASTDYN_ROOT']), Path(os.environ['WORK'])
values = dict(qemu=work/'qemu-build/qemu-system-arm', qmp=work/'configuration.qmp',
              ram=work/'configuration.ram', plugin=work/'fastdyn-build/libfastdyn.so',
              firmware=root/'tests/binaries/world_rlc_gpio/world_rlc_gpio.elf')
(work/'configuration.toml').write_text(Template((root/'adapters/tempo/guest.toml.in').read_text()).substitute(
    {key: json.dumps(str(value)) for key, value in values.items()}))
PYCODE
"$FASTDYN_PYTHON" "$FASTDYN_ROOT/adapters/tempo/smoke.py" \
  --mode configuration --config "$WORK/configuration.toml" \
  --tempo-config "$WORK/tempo-configuration.toml" --work-dir "$WORK/configuration-run"
```

The configuration smoke runs the public Tempo CLI and saves its V2 diagnostic
JSON. Reading that trace afterward observed twelve exact reached tags:
500000, 1000000, …, 6000000 ns. The live example uses the repository's unchanged
firmware, not the deterministic QMP test peer. The peer separately verifies a
300000 ns early stop and native rescheduling, and rejects old protocol, inexact
mode and overshoot through configuration. The combined native/plugin suite has
17 cases. The plugin package is optional; ordinary FastDyn imports do not import
Tempo. `FASTDYN_TEMPO_LIB` selects a build library; an installed shared library can
instead be found through the system loader path.

Final plugin validation: 17 native/protocol/configuration cases passed normally
and under address/undefined sanitizers. The full configured FastDyn unit suite
passed 369 tests with 21 skips. The live configuration run recorded all twelve
exact deadlines, saved 36 V2 diagnostic records and left no running guest group.
The plugin requires the Tempo branch exposing `tempo.native`; older Python
control planes fail the explicit plugin import instead of substituting a loop.

## Repeated native timing probe

`fastdyn_tempo_probe budget QMP_SOCKET` performs the same twelve 500000 ns
absolute grants directly through FastDyn's native budget client. `runtime`
performs them through Tempo with diagnostic observations. Both print monotonic
`run_wall_seconds` after initialization, and validate every observed reached
time. Run each with a fresh paused guest using `smoke.py --mode budget` or
`--mode runtime`; all repeated control stays in C. This comparison includes
QMP round trips and exact-stop overhead in both modes, excludes guest startup,
and does not establish a general simulator throughput improvement.

Both timing modes format their observation lines after the measured loop. To
measure a particular Tempo build, set `LD_LIBRARY_PATH` to that build's library
directory for the native probe; `TEMPO_LIB` alone selects only the Python CFFI
loader and does not override a native executable's SDK runtime path.

The native budget client and Tempo adapter expose version-1
`FastdynBudgetStatistics` through `fastdyn_budget_statistics` and
`fastdyn_tempo_statistics`. The caller initializes the ABI version and structure
size and owns the destination storage. Counters are cumulative until destruction,
saturate at UINT64_MAX, and remain readable after failure. Invalid descriptors
are rejected without modifying the destination. Reading statistics performs no
QMP operation and changes no simulation state.

The counters distinguish completely written commands, decoded incoming JSON
objects (greeting, replies and events), and actual sent/received bytes including
framing and partial I/O. They count protocol messages, not socket read calls or
TCP packets. The probe prints total counters and run-only deltas around the same
interval as its monotonic timing; connection negotiation and initialization are
excluded from those deltas. The deterministic peer fragments every frame into
seven-byte writes and independently verifies native counts against its actual
commands, frames and byte totals, including STOP-before-reply ordering. CFFI
layout and repeated nonmutating observation are also tested.

## Managed guests in a single Tempo configuration

The setup plugin accepts `launch` as an alternative to attaching to `qmp_socket`:

```toml
[runtime]
end_time = "6ms"
plugins = ["fastdyn.tempo"]
[[regions]]
execution = "event"
[coordination]
mode = "conservative"
window = "0.5ms"
[[participants]]
name = "controller{index}"
count = 20
type = "fastdyn"
library = "/absolute/fastdyn-build/adapters/tempo/libfastdyn_tempo.so"
[participants.launch]
configuration = "controller-machine.toml"
timeout_ms = 20000
log_directory = "guest-logs"
```

Alternatively, embed the complete FastDyn configuration under
`participants.launch.machine` (`Machine`, `CPU`, `Memory`, `Device`, etc.) in that
same experiment file. `library` is optional when the adapter is installed on the
loader path or `FASTDYN_TEMPO_LIB` is set. Reference paths resolve relative to
the experiment; paths inside a machine file resolve relative to that file.
Standard QEMU/firmware/plugin paths are made absolute before rendering a private
configuration. Other FastDyn-relative paths use the machine source directory as
working directory.

Each managed instance uses public `run_config` in a separate process session,
with private QMP socket and file-backed RAM. Monitor port and writable endpoint
settings are overridden to avoid accidental cross-instance sharing. The guest
must start paused with exact budget stopping; false settings fail setup. QMP
handshake and every time request remain in the native adapter. Python handles
only launch/readiness and process cleanup, not simulation steps.

A completed run or failed execution shuts down owned guests automatically, while
partial runs retain them. Context exit and partial initialization failure also
stop/reap every successfully launched guest. Controller pipe EOF interrupts the
private launcher group if the controller exits unexpectedly. Normal shutdown
reaps QEMU through FastDyn's launch path; bounded fallback kills surviving helper
processes. Temporary files are removed. `log_directory` optionally preserves
uniquely named logs, rendered configuration and timing data. Attach-only
`qmp_socket` instances retain their original ownership: the guest is not killed.

This requires the Tempo setup lifecycle extension (`NativeInstance.shutdown`)
and its pre-compilation `count` expansion. It adds no firmware input or snapshot
capability: the existing source-only conservative restrictions still apply.
The Tempo delivery's `integrations/fastdyn/fleet/fleet.toml` embeds a complete
machine definition with 200 FMUs and 20 managed firmware instances. Its optional
`verify.py` checks reached times, launcher/QEMU reaping and temporary file cleanup.

Optional `launch.work_root` selects an existing scratch directory for private
socket/RAM/work files. It defaults to the system temporary directory; a suitably
sized tmpfs can avoid host disk contention for large fleets. This has no effect
on modeled time or physical connection delay. Startup and QMP wall-clock timeouts
remain separately configurable.
