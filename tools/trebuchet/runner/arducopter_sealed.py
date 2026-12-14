"""Inputs and qualification for the Courbet sealed-icount O4 training path."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tomllib

from scopt.formats.sealed_firmware import MANIFEST_SCHEMA, range_argument, sha256_file
from scopt.o4 import matches_o4_receipt


SCRIPTS = Path(__file__).resolve().parents[2] / "scopt/scripts"


def fingerprint(inputs):
    encoded = json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def content_identity(path):
    return {"size": path.stat().st_size, "sha256": sha256_file(path).removeprefix("sha256:")}


def staged_config(source, cache):
    """Accept either the ordinary runner input or the producer's qualified TOML."""
    if "supercache" not in tomllib.loads(source)["Machine"]:
        return source.replace("[Machine]", "[Machine]\nsupercache = " + json.dumps(str(cache)) +
                              "\nsupercache_flat = false")
    # Change a single cache-path assignment. The subsequent parsed comparison
    # against the original producer TOML verifies every other config setting.
    source, n = re.subn(r"(?m)^([ \t]*supercache[ \t]*=[ \t]*)[^\n]+",
                        lambda m: m[1] + json.dumps(str(cache)), source)
    if n != 1 or tomllib.loads(source)["Machine"]["supercache"] != str(cache):
        raise ValueError("expected one [Machine].supercache assignment in the producer TOML")
    return source


@dataclass(frozen=True)
class SealedProducer:
    cache: Path
    coverage: Path
    trace: Path
    config: Path
    sidecar: Path

    def prepare(self, staged, qemu, elf, plugin):
        certificate = json.loads(self.coverage.read_bytes())
        contract = certificate.get("contract", {})
        if (certificate.get("schema") != MANIFEST_SCHEMA
                or certificate.get("coverage", {}).get("complete") is not True
                or contract.get("sealed_runtime") != "icount"
                or contract.get("jit_fallback") is not False
                or contract.get("interrupt_poll_at_tb_entry") is not True
                or contract.get("user_verified_immutable_firmware") is not True):
            raise ValueError("expected complete sealed-icount producer coverage with interrupt polling")
        identities = certificate["identities"]
        inputs = {"qemu": qemu, "firmware": elf, "trace": self.trace}
        if "context_pages" in identities:
            inputs["context_pages"] = Path(str(self.trace) + ".pages")
        for name, path in inputs.items():
            if sha256_file(path) != identities[name]:
                raise ValueError(f"{name} differs from the sealed coverage certificate")
        # The layer tool checks the certificate's cache SHA and the complete
        # descriptor/arena boundary when creating both the seed and the layer.
        manifest = json.loads(self.sidecar.read_bytes())
        values = manifest["inputs"]
        if manifest.get("version") != 1 or manifest.get("fingerprint") != fingerprint(values):
            raise ValueError("invalid producer FastDyn sidecar fingerprint")
        native = values["native_files"]
        for name, path in (("qemu", qemu), ("firmware", elf), ("plugin", plugin)):
            st = path.stat()
            if native.get(name) != {"path": str(path), "size": st.st_size, "mtime_ns": st.st_mtime_ns}:
                raise ValueError(f"{name} differs from the producer FastDyn sidecar")
        reference = tomllib.loads(self.config.read_text())
        target = tomllib.loads(staged.read_text())
        if not reference["Machine"].get("supercache") or reference["Machine"].get("supercache_flat", False):
            raise ValueError("expected the producer's non-flat SuperCache TOML")
        reference["Machine"]["supercache"] = target["Machine"]["supercache"]
        if reference != target:
            raise ValueError("the producer and training TOML differ beyond the cache path")
        config_identity = values["content_files"]["fastdyn_config"]
        if config_identity != content_identity(self.config):
            raise ValueError("producer TOML fingerprint differs from its FastDyn sidecar")
        values["content_files"]["fastdyn_config"] = content_identity(staged)
        manifest["fingerprint"] = fingerprint(values)
        ranges = [(r["start"], r["end"]) for r in certificate["ranges"]]
        env = {"QEMU_SCOPT_SEALED_RANGES": range_argument(ranges),
               "QEMU_SCOPT_SEALED_TRACE": str(self.trace.resolve())}
        return manifest, env

    def layer(self, mode, output, hot=None):
        args = [sys.executable, SCRIPTS / "layer_sealed_firmware.py", mode,
                "--cache", self.cache, "--coverage", self.coverage, "--out", output]
        if hot is not None:
            args.extend(["--hot", hot])
        subprocess.run(args, check=True)

    def extract_capture(self, active, cold, warm, output):
        # All native bytes retain their addresses. Only public SCM slot numbers
        # change, so preserve the raw captures and verify their rebinding first.
        extracted = output / "extracted.sc"
        self.layer("extract-hot", extracted, active)
        rebound = output / "rebound"
        subprocess.run([sys.executable, SCRIPTS / "rebind_hot_scm.py", "--seeded-sc", active,
                        "--hot-sc", extracted, "--capture", cold, "--capture", warm,
                        "--out-dir", rebound], check=True)
        extracted.replace(active)
        return rebound / cold.name, rebound / warm.name


def verify_qualification(optimization, runtime_stats, semantic_stats=None):
    if not matches_o4_receipt(optimization.get("o4", {}), "irq"):
        raise ValueError("expected O4 publication for the IRQ runtime")
    if optimization["o4"].get("lowering") == "public-tbs":
        if (runtime_stats.get("sealed_runtime") != "icount" or runtime_stats.get("regions_loaded") != 0
                or runtime_stats.get("immutable_firmware") is not True or runtime_stats.get("guest_hash_checks") != 0
                or not semantic_stats or not semantic_stats.get("loaded") or not semantic_stats.get("sealed")
                or not semantic_stats.get("activations")):
            raise ValueError("the sealed-icount mission did not activate the public O4 cache")
        return
    if not any(p["pass"] == "firmware-inline" and p["stats"].get("whopr_partitions") == 4
               for p in optimization["passes"]):
        raise ValueError("expected firmware-inline with four WHOPR partitions")
    if (runtime_stats.get("sealed_runtime") != "icount" or runtime_stats.get("loaded") is not True
            or not runtime_stats.get("regions_loaded") or runtime_stats.get("mode") != "safe"
            or runtime_stats.get("immutable_firmware") is not True or runtime_stats.get("guest_hash_checks") != 0):
        raise ValueError("the sealed-icount mission did not load the safe O4 regions with immutable firmware")


def add_arguments(parser):
    parser.add_argument("--sealed-icount", action="store_true",
                        help="Layer IRQ-capable O4 on a verified sealed-icount firmware cache and qualify the mission.")
    for name, help_text in (("cache", "frozen producer SuperCache"),
                            ("coverage", "verified sealed-icount coverage JSON"),
                            ("trace", "coverage trace, alongside its .pages file when applicable"),
                            ("config", "TOML used by the sealed producer"),
                            ("sidecar", "FastDyn fingerprint JSON; defaults to <producer-cache>.fastdyn.json")):
        parser.add_argument("--producer-" + name, type=Path, help=help_text)


def arguments(parser, args):
    required = ("cache", "coverage", "trace", "config")
    supplied = {name: getattr(args, "producer_" + name) for name in (*required, "sidecar")}
    if not args.sealed_icount:
        if any(supplied.values()):
            parser.error("producer arguments require --sealed-icount")
        return None
    if not args.immutable_firmware:
        parser.error("--sealed-icount requires an immutable firmware image")
    missing = ["--producer-" + n for n in required if supplied[n] is None]
    if missing:
        parser.error("--sealed-icount requires " + ", ".join(missing))
    supplied["sidecar"] = supplied["sidecar"] or Path(str(supplied["cache"]) + ".fastdyn.json")
    return SealedProducer(**{k: v.resolve(strict=True) for k, v in supplied.items()})
