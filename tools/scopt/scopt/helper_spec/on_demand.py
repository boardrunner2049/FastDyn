"""Compile individual TCG helper variants and reuse verified native objects."""

from collections.abc import Mapping
import fcntl
from functools import lru_cache, partial
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Lock

from . import generate
from .specialize import Specializer


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _stat_key(path):
    state = path.stat()
    return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_ctime_ns


@lru_cache(maxsize=128)
def _file_digest(path, state):
    with path.open("rb") as stream:
        result = hashlib.file_digest(stream, "sha256").hexdigest()
    if _stat_key(path) != state:
        raise ValueError(f"helper specialization input changed while hashing: {path}")
    return result


def _bindings(helper, values):
    constants = {}
    for index, value in values.items() if isinstance(values, Mapping) else values:
        if type(index) not in (int, str) or str(index) in constants:
            raise ValueError(f"invalid or duplicate binding in {helper}: {index}={value}")
        constants[str(index)] = value
    return generate.binding({"helper": helper, "constants": constants})[1]


def _object_name(row):
    symbol, digest = row.get("symbol"), row.get("sha256")
    if (not isinstance(symbol, str) or not re.fullmatch(r"scopt_spec_[A-Za-z_0-9]+", symbol)
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
        return None
    name = f"{symbol}-{digest[:16]}.o"
    return name if row.get("object") == name else None


class OnDemandCatalog:
    """Cache native code by exact input, toolchain, optimization level and argument tuple.

    Each entry uses a separate process lock. Publish its object first and its
    manifest row last, so readers can recover after a failed generation.
    """

    def __init__(self, bitcode, llvm_bin, cache, *, opt_level=3, specializer=None, softfloat=False):
        if opt_level not in (2, 3):
            raise ValueError("opt_level must be 2 or 3")
        self.bitcode = Path(bitcode).absolute()
        self.llvm_bin = Path(llvm_bin).absolute()
        self.opt_level = opt_level
        self.softfloat = softfloat
        if softfloat and specializer is not None:
            raise ValueError("SoftFloat specialization requires the built-in specializer")
        self.cache_hits = self.cache_misses = 0
        self._lock = Lock()
        self._specialize = None

        package = Path(__file__).parent
        inputs = {"bitcode": self.bitcode, "generator": package / "generate.py"}
        for name in ("llvm-config", "opt", "llc", "llvm-nm"):
            inputs[name] = self.llvm_bin / name
        config = inputs["llvm-config"]
        libdir = Path(subprocess.check_output([config, "--libdir"], text=True).strip())
        libraries = subprocess.check_output([config, "--link-shared", "--libnames", "core", "irreader", "ipo",
                                             "passes", "transformutils", "bitwriter"], text=True).split()
        for name in libraries:
            inputs["llvm-library/" + name] = libdir / name
        if specializer is None:
            inputs["transform"] = package / "specialize.py"
            inputs["bridge"] = package / "llvm_bridge.cpp"
        else:
            executable = Path(specializer).absolute()
            inputs["external-specializer"] = executable
            self._specialize = partial(generate.specialize_external, executable)

        self._states = {path: _stat_key(path) for path in inputs.values()}
        hashes = {role: _file_digest(path, self._states[path]) for role, path in inputs.items()}
        self.bitcode_sha256 = hashes["bitcode"]
        settings = {"format": 1, "opt_level": opt_level, "inputs": hashes}
        if softfloat:
            settings["softfloat"] = True
        self.key = _digest(settings)
        self.directory = Path(cache).absolute() / self.key

    def _check_inputs(self):
        for path, state in self._states.items():
            if _stat_key(path) != state:
                raise ValueError(f"helper specialization input changed, reopen the catalog: {path}")

    def _cached(self, entry, helper, bindings):
        try:
            row = json.loads((entry / "row.json").read_bytes())
            if not isinstance(row, dict) or generate.binding(row) != (helper, bindings):
                return None
            if set(row) == {"helper", "constants", "skipped"}:
                reason = row["skipped"]
                return row if isinstance(reason, str) and reason.startswith("specialize: ") else None
            name = _object_name(row)
            if name and "skipped" not in row:
                with (entry / name).open("rb") as obj:
                    if hashlib.file_digest(obj, "sha256").hexdigest() == row["sha256"]:
                        return row
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            pass
        return None

    def get(self, helper, bindings):
        """Return the manifest row for one helper and its proven integer arguments."""
        bindings = _bindings(helper, bindings)
        entry = self.directory / _digest([helper, bindings])
        entry.mkdir(parents=True, exist_ok=True)
        with (entry / ".lock").open("a") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX)
            self._check_inputs()
            row = self._cached(entry, helper, bindings)
            if row is not None:
                with self._lock:
                    self.cache_hits += 1
                return row
            with self._lock:
                self.cache_misses += 1
                if self._specialize is None:
                    self._specialize = Specializer(self.llvm_bin, self.directory, softfloat=self.softfloat).specialize
            with tempfile.TemporaryDirectory(dir=entry) as temp:
                work = Path(temp)
                row = generate.generate_variant(helper, bindings, work, specialize=self._specialize,
                                                bitcode=self.bitcode, output=work, llvm_bin=self.llvm_bin,
                                                opt_level=self.opt_level)
                row["constants"] = {str(i): v for i, v in bindings}
                self._check_inputs()
                if "object" in row:
                    (work / row["object"]).replace(entry / row["object"])
                receipt = work / "row.json"
                receipt.write_text(json.dumps(row) + "\n")
                receipt.replace(entry / "row.json")
            return row

    def materialize(self, row, output_dir):
        """Copy verified native bytes beside a manifest for linking. Return the path or None for a skip."""
        if "skipped" in row:
            return None
        helper, bindings = generate.binding(row)
        entry = self.directory / _digest([helper, bindings])
        name = _object_name(row)
        if not name:
            raise ValueError("invalid cached helper object name or digest")
        data = (entry / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise ValueError(f"cached helper object digest mismatch: {name}")
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output) as temp:
            obj = Path(temp) / name
            obj.write_bytes(data)
            return obj.replace(output / name)
