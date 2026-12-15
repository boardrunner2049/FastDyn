"""
One of the supported targets by Fastdyn: QEMU.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import signal
import tempfile
import time

from ..utils import helper, twintrace
from ..binary import binary_wrange
import logging

from .. import logs, profiling, timing
from ..virtual_preprocessing import (
    VirtualRule,
    prepare_run_preprocessors,
    prepare_virtual_rules,
)
log = logging.getLogger(__name__)

DEFAULT_QMP_SOCKET = "/tmp/qmp.sock"
UNIX_SOCKET_PATH_MAX = 107  # sun_path holds 108 bytes, including the final NUL
SUPERCACHE_MANIFEST_VERSION = 1


def _machine_argument(machine, memory_backend, properties):
    """Serialize TOML [Machine.properties] using QEMU's -machine keyval syntax."""
    if not isinstance(properties, dict):
        raise TypeError("[Machine.properties] must be a table")
    fields = [machine]
    if memory_backend:
        fields.append(f"memory-backend={memory_backend}")
    for key in sorted(properties):
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*", key) or key in ("type", "memory-backend"):
            raise ValueError(f"invalid or managed QEMU machine property {key!r}")
        value = properties[key]
        if isinstance(value, bool):
            value = "on" if value else "off"
        elif not isinstance(value, (str, int)):
            raise TypeError(f"[Machine.properties].{key} must be a string, integer or boolean")
        fields.append(f"{key}={str(value).replace(',', ',,')}")
    return ",".join(fields)


def run_qmp_socket(work_dir):
    """The QMP socket of a run that keeps the default ``qmp_socket``.

    It is ``<work_dir>/qmp.sock``, so parallel runs do not collide. When that
    path is too long for a Unix socket, the socket goes to a short per-user
    folder instead, named after the work directory: under ``$XDG_RUNTIME_DIR``,
    the temporary directory or ``/tmp``, the first where it fits.
    """
    work_dir = os.path.abspath(work_dir)
    path = os.path.join(work_dir, "qmp.sock")
    if len(os.fsencode(path)) <= UNIX_SOCKET_PATH_MAX:
        return path
    name = f"qmp-{hashlib.sha1(os.fsencode(work_dir)).hexdigest()[:16]}.sock"
    for base in (os.environ.get("XDG_RUNTIME_DIR"), tempfile.gettempdir(), "/tmp"):
        if not base:
            continue
        folder = os.path.join(base, f"fastdyn-{os.getuid()}")
        short = os.path.join(folder, name)
        if len(os.fsencode(short)) <= UNIX_SOCKET_PATH_MAX:
            os.makedirs(folder, mode=0o700, exist_ok=True)
            log.info("QMP socket at %s (%s is too long for a Unix socket)", short, path)
            return short
    raise ValueError(f"no folder for a QMP socket short enough for a Unix socket; set qmp_socket in [Machine] "
                     f"(the default {path} is too long)")


def _dedup_preserve_order(items):
    seen = set()
    out = []
    for x in items:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _read_lines_if_exists(path):
    if not path or not os.path.isfile(path):
        return []
    with open(path, "r") as f:
        return f.readlines()


def _read_existing_config(path):
    if not path:
        return [], []

    if os.path.isdir(path):
        virtuals_path = os.path.join(path, "virtuals.txt")
        modifiers_path = os.path.join(path, "modifiers.txt")
        return _read_lines_if_exists(virtuals_path), _read_lines_if_exists(modifiers_path)

    if os.path.isfile(path):
        return [], _read_lines_if_exists(path)

    raise FileNotFoundError(f"existing_config_path not found: {path}")


def _bool01(v: bool) -> str:
    return "1" if bool(v) else "0"


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _supercache_content_file(path):
    """Identity for small configuration-like files whose bytes matter."""
    if not path:
        return None
    path = os.path.abspath(os.fspath(path))
    if not os.path.isfile(path):
        return {"missing": path}
    return {"sha256": _sha256_file(path), "size": os.path.getsize(path)}


def _supercache_native_file(path):
    """Cheap identity for large native/firmware artifacts.

    The filesystem is trusted; size and nanosecond mtime make a rebuild or
    firmware replacement invalidate the cache without hashing large binaries
    on every FastDyn launch.
    """
    if not path:
        return None
    path = os.path.abspath(os.fspath(path))
    try:
        stat = os.stat(path)
    except FileNotFoundError:
        return {"missing": path}
    return {
        "path": path,
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def _supercache_fingerprint(*, settings, content_files, native_files):
    payload = {
        "version": SUPERCACHE_MANIFEST_VERSION,
        "settings": settings,
        "content_files": {
            name: _supercache_content_file(path)
            for name, path in sorted(content_files.items())
        },
        "native_files": {
            name: _supercache_native_file(path)
            for name, path in sorted(native_files.items())
        },
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest(), payload


def _write_json_atomic(path, value):
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _configure_supercache(cache_path, *, flat, settings, content_files, native_files):
    """Invalidate a cache whose FastDyn-owned translation inputs changed."""
    cache_path = os.path.abspath(os.fspath(cache_path))
    manifest_path = f"{cache_path}.fastdyn.json"
    cache_dir = os.path.dirname(cache_path)
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)

    fingerprint, inputs = _supercache_fingerprint(
        settings=settings,
        content_files=content_files,
        native_files=native_files,
    )
    old_fingerprint = None
    manifest_current = False
    manifest_error = None
    try:
        with open(manifest_path, encoding="utf-8") as stream:
            old_manifest = json.load(stream)
        old_fingerprint = old_manifest.get("fingerprint")
        manifest_current = (
            old_manifest.get("version") == SUPERCACHE_MANIFEST_VERSION
            and old_fingerprint == fingerprint
        )
    except FileNotFoundError:
        manifest_error = "missing FastDyn manifest"
    except (OSError, ValueError, AttributeError) as exc:
        manifest_error = f"unreadable FastDyn manifest: {exc}"

    if os.path.exists(cache_path) and old_fingerprint != fingerprint:
        reason = manifest_error or "translation inputs changed"
        try:
            os.unlink(cache_path)
        except OSError as exc:
            raise RuntimeError(f"Unable to invalidate stale supercache {cache_path!r}: {exc}") from exc
        log.info("Invalidated stale QEMU supercache %s (%s)", cache_path, reason)

    if not manifest_current:
        _write_json_atomic(manifest_path, {
            "version": SUPERCACHE_MANIFEST_VERSION,
            "fingerprint": fingerprint,
            "inputs": inputs,
        })

    accel = f"tcg,supercache={cache_path}"
    if flat:
        accel += ",supercache-flat=on"
    return accel


_MEMORY_SIZE_RE = re.compile(r"^(0x[0-9a-fA-F]+|\d+)\s*([kmgtpeKMGTPE]?)(?:i?[bB])?$")
_MEMORY_SIZE_MULTIPLIERS = {
    "": 1,
    "K": 1024,
    "M": 1024 ** 2,
    "G": 1024 ** 3,
    "T": 1024 ** 4,
    "P": 1024 ** 5,
    "E": 1024 ** 6,
}


def _parse_memory_size(size):
    if isinstance(size, int):
        return size

    text = str(size).strip()
    match = _MEMORY_SIZE_RE.match(text)
    if not match:
        raise ValueError(f"Unsupported QEMU memory size: {size!r}")

    value = int(match.group(1), 0)
    suffix = match.group(2).upper()
    return value * _MEMORY_SIZE_MULTIPLIERS[suffix]


def _memory_backend_is_file(memory):
    backend = getattr(memory, "memory_backend", None)
    backend_name = getattr(backend, "name", str(backend)).upper()
    return backend_name == "FILE"


def _memory_backend_object(memory, share_flag):
    """The QEMU ``memory-backend-*`` object for a memory bank."""
    backend = getattr(memory, "memory_backend", None)
    backend_name = getattr(backend, "name", str(backend)).lower()
    base = f"id={memory.memory_id},size={memory.memory_size},share={share_flag}"
    if backend_name == "file":
        return f"memory-backend-file,{base},mem-path={memory.memory_file}"
    if backend_name in ("ram", "memfd"):
        return f"memory-backend-{backend_name},{base}"
    raise ValueError(f"Memory {memory.memory_name!r} has an unknown backend {backend!r}.")


def _default_memory_files(machine, work_dir):
    """Give file-backed banks without a memory_file one in the work directory."""
    for memory in (machine.memories or {}).values():
        if _memory_backend_is_file(memory) and not getattr(memory, "memory_file", None):
            memory.memory_file = os.path.join(os.path.abspath(work_dir or "."), f"{memory.memory_id}.ram")


def _has_nonzero_memory_start(memory):
    """Whether a memory start address requires a FastDyn QEMU global.

    TOML preserves hexadecimal addresses as strings, so ``"0x0"`` is truthy
    even though it deliberately means "use the board's default RAM address".
    This matters for non-Cortex-M boards such as QEMU ``virt`` where a
    fabricated ``<machine>-soc.ram_baseaddr*`` global is invalid.
    """
    memory_start = getattr(memory, "memory_start", None)
    if memory_start in (None, ""):
        return False

    try:
        return int(str(memory_start), 0) != 0
    except ValueError:
        # Preserve legacy support for QEMU global values that are not integer
        # literals; QEMU remains responsible for validating those values.
        return True


def _ensure_memory_backend_file(memory):
    if not _memory_backend_is_file(memory):
        return

    memory_file = getattr(memory, "memory_file", None)
    if not memory_file:
        raise ValueError(f"Memory {memory.memory_name!r} uses a file backend but has no memory_file.")

    size_bytes = _parse_memory_size(memory.memory_size)
    memory_dir = os.path.dirname(memory_file)
    if memory_dir:
        os.makedirs(memory_dir, exist_ok=True)

    with open(memory_file, "ab"):
        pass

    if os.path.getsize(memory_file) != size_bytes:
        os.truncate(memory_file, size_bytes)
        log.info(
            f"Prepared QEMU memory backend {memory_file} with size {memory.memory_size}."
        )


def _path_has_separator(path):
    return os.sep in path or (os.altsep is not None and os.altsep in path)


def _ensure_executable(executable, description):
    if os.path.isabs(executable) or _path_has_separator(executable):
        exists = os.path.isfile(executable) and os.access(executable, os.X_OK)
    else:
        exists = shutil.which(executable) is not None

    if exists:
        return

    raise FileNotFoundError(
        f"{description} not found or not executable: {executable}\n"
        "Run `source ./setup.sh --build-qemu` or build the patched QEMU fork "
        "at the path configured by [Machine].qemu_path or $FASTDYN_QEMU."
    )


class QemuExitError(RuntimeError):
    """QEMU exited with a non-zero status that FastDyn did not request."""

    def __init__(self, machine_name, exit_code, work_dir=None):
        self.machine_name = machine_name
        self.exit_code = exit_code
        self.work_dir = work_dir
        reason = f"code {exit_code}"
        if exit_code < 0:
            reason += f" (killed by signal {-exit_code})"
        message = f"QEMU for {machine_name} exited with {reason}"
        if work_dir:
            message += f"; see the QEMU output above and {os.path.join(work_dir, 'qemu.log')}"
        super().__init__(message)


QEMU_ENV_VAR = "FASTDYN_QEMU"
BUILD_RECORD_NAME = "fastdyn_build.json"


def resolve_qemu_binary(qemu_path, arch, plugin_library, *, supercache=False):
    """Return ``(executable, source)`` for the QEMU used by a run.

    Resolution order, first match wins:

    1. ``[Machine].qemu_path`` from the configuration, when set;
    2. the ``FASTDYN_QEMU`` environment variable;
    3. the QEMU this FastDyn build was compiled against, read from
       ``fastdyn_build.json`` next to the plugin library;
    4. ``qemu-system-<target>`` on ``PATH``.
    """
    if qemu_path:
        return qemu_path, "[Machine].qemu_path"
    env_path = os.environ.get(QEMU_ENV_VAR)
    if env_path:
        return env_path, f"${QEMU_ENV_VAR}"

    target = str(arch or "arm").lower()
    executable = f"qemu-system-{target}"
    tried = []
    if plugin_library:
        record = os.path.join(os.path.dirname(os.path.abspath(plugin_library)), BUILD_RECORD_NAME)
        if os.path.isfile(record):
            try:
                with open(record, encoding="utf-8") as stream:
                    qemu_dir = json.load(stream).get("qemu_dir")
            except (OSError, ValueError) as exc:
                raise RuntimeError(f"Unable to read FastDyn build record {record}: {exc}") from exc
            if qemu_dir:
                candidate = os.path.join(qemu_dir, "build-sc" if supercache else "build", executable)
                if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                    return candidate, f"build record {record}"
                tried.append(candidate)
        else:
            tried.append(f"{record} (missing)")

    on_path = shutil.which(executable)
    if on_path:
        return on_path, "PATH"
    tried.append(f"{executable} on PATH")
    build_hint = "tools/trebuchet/runner/build-runtime.sh" if supercache else "source ./setup.sh --build-qemu"
    raise FileNotFoundError(
        "No QEMU executable found. Tried:\n  " + "\n  ".join(tried) + "\n"
        f"Set [Machine].qemu_path or ${QEMU_ENV_VAR}, or build the QEMU this "
        f"FastDyn build points at ({build_hint})."
    )
def _abs_path(path, base=None):
    if path is None:
        return None

    path = os.path.expanduser(str(path))
    if os.path.isabs(path):
        return os.path.normpath(path)

    if base is not None:
        return os.path.abspath(os.path.join(base, path))

    return os.path.abspath(path)


def _write_savestate_extra_ranges(out_path, ranges):
    """Serialize validated TOML ranges for the fuzzer plugin at startup."""
    if not ranges:
        return None

    path = os.path.abspath(os.path.join(out_path, "savestate-extra-ranges"))
    with open(path, "w", encoding="utf-8") as f:
        for start, size in ranges:
            f.write(f"0x{start:X}\t0x{size:X}\n")

    return path


def _extract_monitor_port(qemu_cmd):
    """
    Parses `-monitor tcp:127.0.0.1:<port>,server,nowait` from the cmd list.
    Returns int port or None.
    """
    try:
        i = qemu_cmd.index("-monitor")
        spec = qemu_cmd[i + 1]  # tcp:127.0.0.1:5555,server,nowait
        if not spec.startswith("tcp:"):
            return None
        # take last ':' segment up to first ','
        host_port = spec.split(",", 1)[0]
        port_str = host_port.rsplit(":", 1)[1]
        return int(port_str)
    except Exception:
        return None


def _extract_plugin_path(qemu_cmd):
    """
    Parses `--plugin <plugin_path>,k=v,...` from the cmd list.
    Returns plugin path or None.
    """
    try:
        i = qemu_cmd.index("--plugin")
        spec = qemu_cmd[i + 1]
        return spec.split(",", 1)[0].strip()
    except Exception:
        return None


def _build_qemu_env(qemu_cmd):
    """
    Build an environment for QEMU execution with runtime library paths.

    This avoids requiring users to manually export LD_LIBRARY_PATH for
    common Fastdyn runtime dependencies.
    """
    env = os.environ.copy()
    existing_paths = [p for p in env.get("LD_LIBRARY_PATH", "").split(":") if p]
    extra_paths = []

    plugin_path = _extract_plugin_path(qemu_cmd)
    if plugin_path:
        plugin_abs = os.path.abspath(plugin_path)
        plugin_dir = os.path.dirname(plugin_abs)
        extra_paths.append(plugin_dir)

        # Common repository layout: build/libfastdyn.so
        # Add known sibling runtime-lib directories automatically.
        if os.path.basename(plugin_dir) == "build":
            repo_root = os.path.dirname(plugin_dir)
            extra_paths.append(os.path.join(repo_root, "virtuals/fuzzer/fastdyn_fuzz_lib/target/release"))
            extra_paths.append(os.path.join(repo_root, "out/deps/cjson/install/lib"))
            extra_paths.append(os.path.join(repo_root, "out/deps/cjson/install/lib64"))

    extra_paths = [p for p in extra_paths if os.path.isdir(p)]
    merged = _dedup_preserve_order(extra_paths + existing_paths)
    if merged:
        env["LD_LIBRARY_PATH"] = ":".join(merged)

    return env

def _reset_file_memory_backends(machine):
    """
    Clear persistent file-backed RAM images before launching QEMU.

    QEMU's memory-backend-file maps the given file as RAM. If that file is
    reused, stale bytes from a previous firmware run can survive into the next
    boot. Truncating keeps the configured path but lets QEMU grow a fresh image.
    """
    if not getattr(machine.qemu_target_opts, "reset_memory_files", False):
        return

    for memory in (machine.memories or {}).values():
        if not _memory_backend_is_file(memory):
            continue

        memory_file = getattr(memory, "memory_file", "")
        if not memory_file:
            continue

        memory_dir = os.path.dirname(memory_file)
        if memory_dir:
            os.makedirs(memory_dir, exist_ok=True)

        try:
            with open(memory_file, "wb"):
                pass
            size_bytes = _parse_memory_size(memory.memory_size)
            os.truncate(memory_file, size_bytes)
        except OSError as exc:
            raise RuntimeError(f"Unable to reset memory backend file {memory_file!r}: {exc}") from exc

        log.info(f"Reset file-backed memory image: {memory_file}")

def build_qemu_cmd(machine, dev_config_path, out_path):
    """
    Builds the full qemu command from machine + qemu_target_opts.
    Supports N CPUs as SMP if they are homogeneous.
    """
    if not machine.cpus:
        raise ValueError("Machine has no CPUs configured.")

    cpus = machine.cpus
    cpu0 = cpus[0]
    opts = machine.qemu_target_opts
    print_command = opts.print_command
    qemu_bin, qemu_source = resolve_qemu_binary(
        opts.qemu_path, cpu0.arch, cpu0.plugin_library, supercache=bool(getattr(opts, "supercache", None))
    )
    _ensure_executable(qemu_bin, "QEMU executable")
    log.info(f"QEMU executable: {qemu_bin} (from {qemu_source})")

    # QEMU CLI is per-instance: we support SMP (homogeneous CPU model/binary/machine).
    for c in cpus[1:]:
        if (c.machine != cpu0.machine) or (c.cpu != cpu0.cpu) or (c.binary != cpu0.binary) or (c.arch != cpu0.arch):
            raise ValueError(
                "Multiple CPUs are configured but are not homogeneous. "
                "Current QEMU runner supports SMP only (same machine/cpu/binary/arch)."
            )

    # ------------------------ Memory: main is mandatory ------------------------
    memories = machine.memories or {}
    main_memory = memories.get("main")
    if main_memory is None:
        raise ValueError("Machine.memories must contain a 'main' memory entry.")

    main_mem_id = main_memory.memory_id  # this is what -machine memory-backend must refer to
    share_flag = "on" if getattr(main_memory, "memory_share", True) else "off"
    _ensure_memory_backend_file(main_memory)

    # ------------------------ Base QEMU command ------------------------
    cmd = [qemu_bin]

    # Machine and RAM Size
    properties = opts.machine_properties
    cpu_configs = ["-M", _machine_argument(cpu0.machine, main_mem_id, properties)]

    if getattr(main_memory, "memory_size", None):
        cpu_configs.extend(["-m", main_memory.memory_size])

    if getattr(cpu0, "cpu", None):
        cpu_configs.extend(["-cpu", cpu0.cpu])

    # Kernel (only if binary is explicitly set and is NOT a disk image)
    kernel_file = getattr(cpu0, "binary", None)
    drive_file = getattr(cpu0, "drive_file", None) or getattr(opts, "drive_file", None)
    if kernel_file and kernel_file != drive_file and kernel_file != "":
        if helper.is_elf(kernel_file) or not drive_file:
            cpu_configs.extend(["-kernel", kernel_file])

    # Firmware BIOS ROM file
    bios_file = getattr(opts, "bios", None) or getattr(cpu0, "bios", None)
    if bios_file:
        cpu_configs.extend(["-bios", bios_file])

    # Disk Drive
    if drive_file:
        drive_fmt = getattr(cpu0, "drive_format", "raw")
        cpu_configs.extend(["-drive", f"file={drive_file},format={drive_fmt}"])

    # Display (-display none)
    display_opt = getattr(opts, "display", None)
    if display_opt:
        cpu_configs.extend(["-display", display_opt])

    # Monitor (-monitor stdio / tcp)
    monitor_opt = getattr(opts, "monitor", None)
    if monitor_opt:
        cpu_configs.extend(["-monitor", monitor_opt])
    elif getattr(opts, "monitor_port", None):
        cpu_configs.extend(["-monitor", f"tcp:127.0.0.1:{opts.monitor_port},server,nowait"])

    # Serial (-serial none / mon:stdio)
    serial_opt = getattr(opts, "serial", None)
    if serial_opt:
        cpu_configs.extend(["-serial", serial_opt])
    elif monitor_opt == "stdio":
        cpu_configs.extend(["-serial", "none"])

    # QMP socket
    qmp_socket = opts.qmp_socket
    if qmp_socket:
        if qmp_socket == DEFAULT_QMP_SOCKET:
            qmp_socket = run_qmp_socket(out_path)
        cpu_configs.extend(["-qmp", f"unix:{qmp_socket},server,nowait"])

    # Icount / Logging / SMP
    icount = str(os.environ.get("FASTDYN_QEMU_ICOUNT", opts.icount or "")).strip()
    if icount.lower() not in ("", "none", "off", "false", "0"):
        cpu_configs.extend(["-icount", icount])

    log_options = str(cpu0.log_options or "").strip()
    if log_options.lower() not in ("", "none", "off", "false", "0"):
        qemu_log_file = cpu0.log_file
        if qemu_log_file and not os.path.isabs(qemu_log_file):
            qemu_log_file = os.path.join(out_path, qemu_log_file)
        cpu_configs.extend(["-d", log_options])
        if qemu_log_file:
            cpu_configs.extend(["-D", qemu_log_file])

    if len(cpus) > 1:
        cpu_configs.extend(["-smp", str(len(cpus))])

    # GDB debugging
    if opts.enable_gdb:
        gdb_port = int(getattr(opts, "gdb_port", 1234))
        if gdb_port == 1234:
            cpu_configs.append("-s")
        else:
            cpu_configs.extend(["-gdb", f"tcp::{gdb_port}"])

    if opts.stop_on_start:
        cpu_configs.append("-S")

    if opts.semihosting and getattr(cpu0, "arch", "").lower() not in ("x86", "x86_64", "i386"):
        cpu_configs.extend(["--semihosting", "--semihosting-config", opts.semihosting_config])

    # Optional init_nsvtor for Cortex-M targets
    init_nsvtor = getattr(cpu0, "init_nsvtor", None)
    if init_nsvtor not in (None, 0):
        cpu_configs.extend(["-global", f"armv7m.init-nsvtor={init_nsvtor}"])
    elif getattr(cpu0, "arch", "").lower() == "arm" and getattr(cpu0, "machine", "").lower() == "cortexm":
        if helper.is_elf(cpu0.binary):
            nsvtor_elf = helper.elf_file_parser(cpu0.binary)
            cpu_configs.extend(["-global", f"armv7m.init-nsvtor={nsvtor_elf}"])

    # Generic global key-value overrides from TOML [Machine.globals]
    machine_globals = getattr(opts, "globals", {}) or {}
    for g_key, g_val in machine_globals.items():
        cpu_configs.extend(["-global", f"{g_key}={g_val}"])

    cmd.extend(cpu_configs)

    # ------------------------ Virtuals & Modifiers (aggregate across CPUs) ------------------------
    virtuals_dir = os.path.join(out_path, "virtuals")
    os.makedirs(virtuals_dir, exist_ok=True)

    virtuals_path = os.path.join(virtuals_dir, "virtuals.txt")
    modifiers_path = os.path.join(virtuals_dir, "modifiers.txt")

    # Direct setup_qemu callers bypass Fastdyn.run, so prepare run-wide
    # modules here as a compatibility fallback.
    if not getattr(machine, "preprocessing_prepared", False):
        prepare_run_preprocessors(machine, out_path)

    raw_virtuals_by_cpu = {id(cpu): [] for cpu in cpus}
    all_modifiers = []

    if cpu0.exstng_config_path:
        existing_virtuals, existing_modifiers = _read_existing_config(cpu0.exstng_config_path)
        raw_virtuals_by_cpu[id(cpu0)].extend(
            VirtualRule(virtual=line, origin="existing_config")
            for line in existing_virtuals
        )
        all_modifiers.extend(existing_modifiers)

    for c in cpus:
        raw_virtuals_by_cpu[id(c)].extend(
            VirtualRule(virtual=line, origin="user")
            for line in (getattr(c, "virtuals", []) or [])
        )
        raw_virtuals_by_cpu[id(c)].extend(
            getattr(machine, "generated_virtual_rules", {}).get(id(c), [])
        )
        all_modifiers.extend(getattr(c, "modifiers", []) or [])

    all_virtuals = []
    for c in cpus:
        all_virtuals.extend(
            prepare_virtual_rules(c, out_path, raw_virtuals_by_cpu[id(c)])
        )
    all_modifiers = _dedup_preserve_order(all_modifiers)

    log.info(f"Virtual Instructions available at {virtuals_path}")
    with open(virtuals_path, "w") as f:
        f.write("\n".join(all_virtuals) + ("\n" if all_virtuals else ""))

    log.info(f"Modifier Instructions available at {modifiers_path}")
    with open(modifiers_path, "w") as f:
        f.write("\n".join(all_modifiers) + ("\n" if all_modifiers else ""))

    # ------------------------ Memory objects ------------------------
    memory_config = []

    # main memory object
    main_mem_args = ["-object", _memory_backend_object(main_memory, share_flag)]
    # ram_baseaddr* is a FastDyn generic Cortex-M SoC property. Board models
    # (for example Zephyr's lm3s6965evb target) own their fixed RAM mapping
    # and reject that synthetic global option.
    is_generic_cortexm = str(getattr(cpu0, "machine", "")).lower() in {"cortexm", "cortexm7"}
    if is_generic_cortexm and _has_nonzero_memory_start(main_memory):
        main_mem_args.extend([
            "-global",
            f"{cpu0.machine}-soc.ram_baseaddr0={main_memory.memory_start}",
        ])
    memory_config.extend(main_mem_args)

    # additional memories (stable order: by key name)
    extra_keys = sorted([k for k in memories.keys() if k != "main"])
    for idx, key in enumerate(extra_keys, start=1):
        m = memories[key]
        share_flag = "on" if getattr(m, "memory_share", True) else "off"
        _ensure_memory_backend_file(m)
        extra_mem_args = ["-object", _memory_backend_object(m, share_flag)]
        if is_generic_cortexm and _has_nonzero_memory_start(m):
            extra_mem_args.extend([
                "-global",
                f"{cpu0.machine}-soc.ram_baseaddr{idx}={m.memory_start}",
                "-global",
                f"{cpu0.machine}-soc.ram_backend{idx}={m.memory_id}",
            ])
        memory_config.extend(extra_mem_args)

    cmd.extend(memory_config)

    #-----------------generate twin trace binary from the hardware log------------------------
    replay_hardware_log = getattr(cpu0, "hardware_trace", None)
    twintrace_opt = getattr(cpu0, "twintrace", None)
    replay_binary = None

    if twintrace_opt == "replay":
        #create a binary for faster parsing of hardware log for the replayer
        replay_binary = os.path.join(out_path, "replay_bin.ttbin")
        log.info(replay_hardware_log)

        # Decide what to put in the .ttbin based on the TOML's replay-time
        # routing. Two replay modes the framework supports (per paper §RQ2,
        # tab:rq1_sixcase_f103, columns "Replay (all trace)" vs
        # "Replay (target model only)"):
        #
        #   * All-trace:    every peripheral routes through twintrace at
        #                   replay time. The .ttbin must contain every
        #                   recorded event. Heuristic: no device has the
        #                   passthrough handler enabled.
        #
        #   * Target-only:  only the target peripheral(s) replay; the rest
        #                   stay on passthrough (live HW). The .ttbin must
        #                   contain only the target's events, otherwise
        #                   replay's index walks past records that QEMU
        #                   never delivers (bookkeeping divergence at idx=0).
        #                   Heuristic: at least one device has the
        #                   passthrough handler enabled.
        #
        # The filter axis is **address range / IRQ vector**, NOT the
        # [model] tag in the io.log. Tags reflect the recording-time
        # routing (often "everything on twintrace" so the same trace can
        # serve both replay columns); ranges/IRQs reflect the replay-time
        # routing the user is configuring now.
        twintrace_devices = [
            dev for dev in machine.devices.values()
            if any(h.model == "twintrace" and h.enabled for h in dev.handlers)
        ]
        if not twintrace_devices:
            raise ValueError(
                "twintrace = 'replay' requires at least one [Device.X] "
                "with a twintrace handler enabled; none found."
            )

        passthrough_enabled = any(
            h.model == "passthrough" and h.enabled
            for dev in machine.devices.values()
            for h in dev.handlers
        )

        target_ranges = None
        target_irqs = None
        if passthrough_enabled:
            target_ranges = []
            target_irqs = []
            for dev in twintrace_devices:
                for r in (dev.supported_ranges or []):
                    target_ranges.append((int(r[0]), int(r[1])))
                for v in (dev.irq_range or []):
                    target_irqs.append(int(v))

        twintrace.convert(replay_hardware_log, replay_binary,
                          target_ranges=target_ranges,
                          target_irqs=target_irqs)
        #quick verification
        twintrace.replay_binary_verifier(replay_binary)
    elif twintrace_opt == "None":
        twintrace_opt= "off"

    # ------------------------ Fuzzer ------------------------
    if (opts.fuzzing or opts.coverage):
        binary_wrange.run(f"{out_path}/bin-writable-ranges", cpu0.binary)

    savestate_extra_ranges_path = _write_savestate_extra_ranges(
        out_path, getattr(opts, "savestate_extra_ranges", [])
    )

    # ------------------------ Plugin ------------------------
    plugin_lib = cpu0.plugin_library
    for c in cpus[1:]:
        if getattr(c, "plugin_library", None) != plugin_lib:
            raise ValueError("Different plugin_library across CPUs is not supported (QEMU loads plugins per instance).")
    if not os.path.isfile(plugin_lib):
        raise FileNotFoundError(
            f"FastDyn QEMU plugin not found: {plugin_lib}\n"
            "Build it from the FastDyn repository root after patched QEMU is ready, for example:\n"
            "  make qemu_path=../qemu PHY=true FLIGHT_CONTROLLERS=true FMU=true"
        )

    plugin_kv = [
        f"{plugin_lib},dev={dev_config_path}",
        f"log_level={logs.native_level()}",
        f"virtual={virtuals_path}",
        f"modifier={modifiers_path}",
        f"coverage={_bool01(opts.coverage)}",
        f"fuzzing={_bool01(getattr(opts, 'fuzzing', False))}",
        f"edge_coverage={_bool01(getattr(opts, 'edge_coverage', False))}",
        f"twintrace={twintrace_opt}",
        f"twintrace_binary={replay_binary}",
        f"exact_budget_stop={_bool01(getattr(opts, 'exact_budget_stop', False))}",
    ]
    # Native code of plugins loaded from a `source` folder.
    if getattr(machine, "virtual_libraries", None):
        plugin_kv.append("virtual_libraries=" + ":".join(str(lib) for lib in machine.virtual_libraries))

    fuzzing_schema = getattr(opts, "fuzzing_schema", None)
    if fuzzing_schema:
        plugin_kv.append(f"fuzzing_schema={fuzzing_schema}")

    if savestate_extra_ranges_path:
        plugin_kv.append(
            f"savestate_extra_ranges={savestate_extra_ranges_path}"
        )

    for key, attribute in (("fmu", "fmu_path"), ("fmu_name", "fmu_name"),
                           ("fmu_token", "fmu_token"), ("fmu_resources", "fmu_resources")):
        value = getattr(machine, attribute, None)
        if value is not None:
            if "," in value or "\0" in value:
                raise ValueError(f"FMU plugin argument {key} cannot contain a comma or NUL")
            plugin_kv.append(f"{key}={value}")
    for name, value in sorted(getattr(machine, "fmu_parameters", {}).items()):
        if "," in name or "=" in name:
            raise ValueError(f"FMU parameter name cannot contain ',' or '=': {name!r}")
        plugin_kv.append(f"fmu_param_{name}={value:.17g}")
    for name, value in sorted(getattr(machine, "fmu_value_references", {}).items()):
        if "," in name or "=" in name:
            raise ValueError(f"FMU value reference name cannot contain ',' or '=': {name!r}")
        plugin_kv.append(f"fmu_vr_{name}={int(value)}")

    timer_irq_period_ns = os.environ.get(
        "FASTDYN_TIMER_IRQ_PERIOD_NS",
        getattr(opts, "timer_irq_period_ns", None),
    )
    if isinstance(timer_irq_period_ns, str):
        timer_irq_period_ns = timer_irq_period_ns.strip()
    if timer_irq_period_ns not in (None, "", "none", "off", "false", "0", False):
        timer_irq_period_ns = int(timer_irq_period_ns)
        if timer_irq_period_ns <= 0:
            raise ValueError("[Machine].timer_irq_period_ns must be positive")
        plugin_kv.append(f"timer_irq_period_ns={timer_irq_period_ns}")

    if opts.finline is not None:
        plugin_kv.append(f"finline={opts.finline}")

    supercache_path = getattr(opts, "supercache", None)
    if supercache_path:
        file_plugin_keys = {
            "dev", "virtual", "modifier", "twintrace_binary",
            "virtual_libraries", "fuzzing_schema", "savestate_extra_ranges",
            "fmu", "fmu_resources", "finline",
        }
        scalar_plugin_options = []
        for option in plugin_kv[1:]:
            key = option.split("=", 1)[0]
            if key not in file_plugin_keys:
                scalar_plugin_options.append(option)

        content_files = {
            "fastdyn_config": getattr(opts, "config_path", None),
            "device_config": dev_config_path,
            "virtuals": virtuals_path,
            "modifiers": modifiers_path,
            "fuzzing_schema": fuzzing_schema,
            "savestate_extra_ranges": savestate_extra_ranges_path,
        }
        if opts.finline not in (None, "None") and os.path.isfile(str(opts.finline)):
            content_files["finline"] = opts.finline
        for index, artifact in enumerate(getattr(machine, "preprocessing_artifacts", []) or []):
            content_files[f"preprocessing_artifact_{index}"] = artifact

        native_files = {
            "qemu": qemu_bin,
            "plugin": plugin_lib,
            "firmware": kernel_file,
            "drive": drive_file,
            "bios": bios_file,
            "fmu": getattr(machine, "fmu_path", None),
        }
        for index, library in enumerate(getattr(machine, "virtual_libraries", []) or []):
            native_files[f"virtual_library_{index}"] = library

        accel = _configure_supercache(
            supercache_path,
            flat=getattr(opts, "supercache_flat", False),
            settings={
                "platform": machine.platform,
                "cpus": [{
                    "arch": cpu.arch,
                    "machine": cpu.machine,
                    "cpu": cpu.cpu,
                    "init_nsvtor": cpu.init_nsvtor,
                } for cpu in cpus],
                "icount": icount,
                "log_options": log_options,
                "globals": machine_globals,
                **({"machine_properties": properties} if properties else {}),
                "plugin_options": scalar_plugin_options,
                "supercache_flat": bool(getattr(opts, "supercache_flat", False)),
            },
            content_files=content_files,
            native_files=native_files,
        )
        cmd.extend(["-accel", accel])

    cmd.extend(["--plugin", ",".join(plugin_kv)])

    # Avoid -nographic: it binds QEMU's serial/monitor chardevs to stdio,
    # which QEMU closes before plugin atexit callbacks run.
    if "-display" not in cmd:
        cmd.extend(["-display", "none"])

    # ------------------------ GDB command ------------------------
    gdb_cmd, launch_gdb, binary = get_gdb_cmd(machine, out_path)

    if print_command:
        lines = [cmd[0]]
        idx = 1
        while idx < len(cmd):
            arg = cmd[idx]
            if arg.startswith("-") and idx + 1 < len(cmd) and not cmd[idx + 1].startswith("-"):
                val = cmd[idx + 1]
                if "," in val and len(val) > 60:
                    val_parts = val.split(",")
                    val_str = ",\n    ".join(val_parts)
                    lines.append(f"{arg} {val_str}")
                else:
                    lines.append(f"{arg} {val}")
                idx += 2
            else:
                lines.append(arg)
                idx += 1
        formatted_cmd = " \\\n  ".join(lines)
        log.info(f"Running following qemu command:\n{formatted_cmd}")
    return cmd, gdb_cmd, launch_gdb, binary


def get_gdb_cmd(machine, out_path):
    """
    Returns (gdb_cmd, launch_gdb, binary) to match your call sites.
    """
    opts = machine.qemu_target_opts
    cpu0 = machine.cpus[0]

    binary = cpu0.binary
    launch_gdb = bool(opts.enable_gdb)
    gdb_cmd = None

    if launch_gdb:
        gdb_port = int(getattr(opts, "gdb_port", 1234))
        gdb_script_path = os.path.join(out_path, "gdb_init.txt")
        with open(gdb_script_path, "w") as f:
            f.write(f"target remote localhost:{gdb_port}\n")

        if opts.launch_gdb:
            gdb_cmd = ["xterm", "-e", f"gdb-multiarch -x {gdb_script_path} {binary}"]

    return gdb_cmd, launch_gdb, binary


def setup_qemu(machine, work_dir=None):
    """
    Prepares output dir, writes device config, returns QEMU and GDB commands.
    """
    with timing.phase("qemu.setup"):
        _default_memory_files(machine, work_dir)
        _reset_file_memory_backends(machine)
        with timing.phase("qemu.write_device_config"):
            dev_config_path = helper.write_dev_config_json(output_dir=work_dir, data=machine.parsed_device)

        with timing.phase("qemu.build_command"):
            qemu_cmd, gdb_cmd, launch_gdb, binary = build_qemu_cmd(machine, dev_config_path, work_dir)
    return qemu_cmd, gdb_cmd, launch_gdb, binary


def start_execution(
    qemu_cmd,
    launch_gdb,
    gdb_cmd,
    binary,
    python_endpoints=None,
    exit_timeout_ms=5000,
):
    """
    Starts QEMU. If enabled, optionally launches a GDB terminal.

    Returns QEMU's exit code. On Ctrl-C, QEMU is stopped (forcefully after
    ``exit_timeout_ms``) and the KeyboardInterrupt is re-raised, so callers
    such as ``fastdyn loop`` can stop instead of treating it as a clean exit.
    """
    if (
        isinstance(exit_timeout_ms, bool)
        or not isinstance(exit_timeout_ms, int)
        or exit_timeout_ms <= 0
    ):
        raise ValueError("exit_timeout_ms must be a positive integer")

    # best-effort cleanup based on the monitor port in this command
    port = _extract_monitor_port(qemu_cmd)
    if port is not None:
        with timing.phase("qemu.kill_existing", monitor_port=port):
            kill_qemu_process(port)

    with timing.phase("qemu.build_env"):
        qemu_env = _build_qemu_env(qemu_cmd)

    endpoint_procs = []
    for ep_path, dev_name in python_endpoints or []:
        pty_path = f"/tmp/{dev_name}_pty"
        log.info("Launching Python endpoint: %s on %s", ep_path, pty_path)
        with timing.phase("qemu.endpoint.popen", endpoint=ep_path):
            endpoint_procs.append(subprocess.Popen(["python3", ep_path, pty_path]))

    effective_cmd = profiling.wrap_perf_command(
        qemu_cmd,
        name="qemu",
        work_dir=os.environ.get("FASTDYN_WORK_DIR"),
    )
    with timing.phase("qemu.popen", command=" ".join(effective_cmd[:8])):
        qemu_proc = subprocess.Popen(effective_cmd, env=qemu_env)
    timing.mark("qemu.pid", child_pid=qemu_proc.pid)
    log.info("Letting QEMU run.")

    if launch_gdb:
        if gdb_cmd is not None:
            with timing.phase("qemu.gdb.popen"):
                subprocess.Popen(gdb_cmd)
        else:
            log.info(f"Connect by running: gdb-multiarch {binary}")

    try:
        with timing.phase("qemu.wait"):
            ret = qemu_proc.wait()
            log.info(f"QEMU exited with code {ret}")
    except KeyboardInterrupt:
        try:
            qemu_proc.wait(timeout=exit_timeout_ms / 1000.0)
        except subprocess.TimeoutExpired:
            log.warning(
                "QEMU did not exit within %d ms after Ctrl-C; forcing termination.",
                exit_timeout_ms,
            )
            if port is not None:
                kill_qemu_process(port)
            else:
                qemu_proc.kill()
        raise
    finally:
        for ep_proc in endpoint_procs:
            try:
                ep_proc.terminate()
            except Exception:
                pass

    return ret


def _pids_using_port(port):
    try:
        result = subprocess.check_output(["lsof", "-ti", f"tcp:{port}"])
        pids = result.decode().strip().split("\n")
        return [int(pid) for pid in pids if pid.strip()]
    except Exception:
        return []


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop_qemu_process(port, timeout_ms=5000):
    """Stop whatever is bound to the QEMU monitor TCP port, letting QEMU exit
    normally: SIGINT first, so plugins write their results at exit (e.g.
    bbl.txt), then SIGKILL for anything still running after ``timeout_ms``."""
    pids = [pid for pid in _pids_using_port(port) if pid != os.getpid()]
    for pid in pids:
        try:
            os.kill(pid, signal.SIGINT)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + timeout_ms / 1000.0
    while any(_alive(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.05)
    survivors = [pid for pid in pids if _alive(pid)]
    if survivors:
        log.warning("QEMU did not exit within %d ms of SIGINT; killing it.", timeout_ms)
    for pid in survivors:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if survivors and os.isatty(0):
        subprocess.run(["stty", "sane"])


def kill_qemu_process(port):
    """
    Best-effort kill whatever is bound to the QEMU monitor TCP port.
    Still not ideal, but at least it uses the configured port.
    """
    for pid in _pids_using_port(port):
        try:
            os.kill(pid, signal.SIGKILL)
            if os.isatty(0):
                subprocess.run(["stty", "sane"])
        except ProcessLookupError:
            pass
        except Exception as e:
            log.warning(f"Failed to kill PID {pid} on port {port}: {e}")
