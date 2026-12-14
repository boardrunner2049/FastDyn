"""Optional Tempo configuration plugin; all guest execution stays native."""
from pathlib import Path
import os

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
    extra = set(entry)-{"name", "type", "qmp_socket", "timeout_ms", "resolution_ns", "stop_output"}
    if extra:
        raise ConfigError("unknown FastDyn settings: " + ", ".join(sorted(extra)), location)
    if not isinstance(entry.get("qmp_socket"), str):
        raise ConfigError("qmp_socket is required for an already launched paused guest", location)
    socket_path = Path(entry["qmp_socket"]).expanduser()
    if not socket_path.is_absolute():
        socket_path = (Path(source).resolve().parent if not source.startswith("<") else Path.cwd()) / socket_path
    resolution = parse_duration(entry.get("resolution_ns", "32ns"))
    timeout = entry.get("timeout_ms", 10000)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 3600000 or resolution <= 0:
        raise ConfigError("positive resolution and timeout_ms in 1..3600000 are required", location)
    output = entry.get("stop_output", True)
    if not isinstance(output, bool):
        raise ConfigError("stop_output must be boolean", location)

    def create():
        path = os.environ.get("FASTDYN_TEMPO_LIB", "libfastdyn_tempo.so")
        try:
            library = ffi.dlopen(path)
        except OSError as exc:
            raise ConfigError("native FastDyn Tempo library unavailable: " + str(exc), location) from None
        encoded = ffi.new("char[]", str(socket_path.resolve()).encode())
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
            keepalive=library)

    return NativeParticipant({}, {"stop": NativePort("int64")} if output else {}, create)


register_native_participant_type("fastdyn", _declare)
