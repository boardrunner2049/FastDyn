"""Optional Tempo configuration plugin; all guest execution stays native."""
from pathlib import Path
import os
import copy
import tomli

from tempo.config import ConfigError
from tempo.native import NativeInstance, NativeParticipant, NativePort, ffi, register_native_participant_type
from tempo import parse_duration

ffi.cdef("""
typedef struct FastdynTempo FastdynTempo;
typedef struct FastdynBudgetStatistics {
    uint32_t abi_version, struct_size;
    uint64_t requests, frames_received, bytes_sent, bytes_received;
} FastdynBudgetStatistics;
int fastdyn_tempo_statistics(const FastdynTempo *, FastdynBudgetStatistics *);
typedef struct FastdynTempoConfig {
    uint32_t abi_version, struct_size;
    const char *qmp_socket;
    uint32_t timeout_ms, reserved;
    tempo_time_t resolution_ns;
} FastdynTempoConfig;
int fastdyn_tempo_open(const FastdynTempoConfig *, FastdynTempo **, char *, size_t);
const tempo_adapter_t *fastdyn_tempo_adapter(const FastdynTempo *);
const char *fastdyn_tempo_error(const FastdynTempo *);
void fastdyn_tempo_free(FastdynTempo *);
""")


def _declare(entry, source):
    location = "participants." + entry["name"]
    extra = set(entry)-{"name", "type", "qmp_socket", "timeout_ms", "resolution_ns", "stop_output", "launch", "library"}
    if extra:
        raise ConfigError("unknown FastDyn settings: " + ", ".join(sorted(extra)), location)
    base = Path(source).resolve().parent if not source.startswith("<") else Path.cwd()
    library_path = entry.get("library")
    if library_path is not None:
        if not isinstance(library_path, str): raise ConfigError("library must be a path", location)
        library_path = str((base / library_path).expanduser().resolve())
    launch = entry.get("launch")
    machine = None
    log_directory = None
    work_root = None
    startup_timeout = 20000
    if launch is not None:
        if "qmp_socket" in entry or not isinstance(launch, dict):
            raise ConfigError("choose launch or an existing qmp_socket", location)
        extra = set(launch)-{"configuration", "machine", "timeout_ms", "log_directory", "work_root"}
        if extra: raise ConfigError("unknown launch settings: "+", ".join(sorted(extra)), location)
        if ("configuration" in launch) == ("machine" in launch):
            raise ConfigError("launch requires exactly one of configuration or machine", location)
        if "configuration" in launch:
            path = (base / launch["configuration"]).resolve()
            try: machine = tomli.loads(path.read_text())
            except (OSError, ValueError) as exc: raise ConfigError(str(exc), location) from None
            base = path.parent
        else:
            machine = copy.deepcopy(launch["machine"])
        if not isinstance(machine, dict) or not isinstance(machine.get("Machine"), dict):
            raise ConfigError("launch machine requires a Machine table", location)
        for key in ("stop_on_start", "exact_budget_stop"):
            if machine["Machine"].get(key, True) is not True:
                raise ConfigError("managed launch requires Machine."+key+"=true", location)
        startup_timeout = launch.get("timeout_ms", 20000)
        if isinstance(startup_timeout, bool) or not isinstance(startup_timeout, int) or not 1 <= startup_timeout <= 3600000:
            raise ConfigError("launch.timeout_ms must be in 1..3600000", location)
        if "log_directory" in launch:
            log_directory = (Path(source).resolve().parent if not source.startswith("<") else Path.cwd()) / launch["log_directory"]
        if "work_root" in launch:
            work_root = (Path(source).resolve().parent if not source.startswith("<") else Path.cwd()) / launch["work_root"]
            if not work_root.is_dir(): raise ConfigError("launch.work_root must be an existing directory", location)
        # The generated configuration lives in a private directory. Resolve
        # standard input paths before moving it; other FastDyn paths use cwd=base.
        def paths(value):
            for key, item in value.items():
                if isinstance(item, dict): paths(item)
                elif isinstance(item, list):
                    for child in item:
                        if isinstance(child, dict): paths(child)
                elif key in {"qemu_path", "binary", "plugin_library", "drive_file", "device_scroll"} and isinstance(item, str) and item:
                    value[key] = str((base / item).resolve())
        paths(machine)
        socket_path = None
    else:
        if not isinstance(entry.get("qmp_socket"), str):
            raise ConfigError("provide launch to own a guest, or qmp_socket to attach", location)
        socket_path = (base / entry["qmp_socket"]).expanduser().resolve()
    resolution = parse_duration(entry.get("resolution_ns", "32ns"))
    timeout = entry.get("timeout_ms", 10000)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 3600000 or resolution <= 0:
        raise ConfigError("positive resolution and timeout_ms in 1..3600000 are required", location)
    output = entry.get("stop_output", True)
    if not isinstance(output, bool):
        raise ConfigError("stop_output must be boolean", location)

    def create():
        path = library_path or os.environ.get("FASTDYN_TEMPO_LIB", "libfastdyn_tempo.so")
        try:
            library = ffi.dlopen(path)
        except OSError as exc:
            raise ConfigError("native FastDyn Tempo library unavailable: " + str(exc), location) from None
        guest = None
        if machine is not None:
            from .tempo_guest import ManagedGuest
            try: guest = ManagedGuest(machine, base, startup_timeout, log_directory, work_root)
            except Exception as exc: raise ConfigError(str(exc), location+".launch") from None
        try:
            return connect(library, guest)
        except BaseException:
            if guest: guest.close()
            raise

    def connect(library, guest):
        encoded = ffi.new("char[]", str(guest.socket if guest else socket_path).encode())
        config = ffi.new("FastdynTempoConfig *", dict(abi_version=2,
            struct_size=ffi.sizeof("FastdynTempoConfig"), qmp_socket=encoded,
            timeout_ms=timeout, resolution_ns=resolution))
        pointer, error = ffi.new("FastdynTempo **"), ffi.new("char[1024]")
        result = library.fastdyn_tempo_open(config, pointer, error, 1024)
        if result < 0:
            raise ConfigError(ffi.string(error).decode(), location)
        return NativeInstance(library.fastdyn_tempo_adapter(pointer[0]), pointer[0],
            release=lambda: library.fastdyn_tempo_free(pointer[0]),
            error=lambda: ffi.string(library.fastdyn_tempo_error(pointer[0])).decode(),
            keepalive=(library, guest), shutdown=guest.close if guest else lambda: None)

    return NativeParticipant({}, {"stop": NativePort("int64")} if output else {}, create)


register_native_participant_type("fastdyn", _declare)
