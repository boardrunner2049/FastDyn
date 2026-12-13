"""Prepare an O3 native helper catalog from original scopt training snapshots."""

from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
from itertools import zip_longest
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess

from .collect import collect
from .generate import generate_catalog
from .link_catalog import link_catalog
from .on_demand import OnDemandCatalog
from .sites import select_facts


@dataclass(frozen=True, kw_only=True)
class CatalogOptions:
    training: tuple[tuple[Path, Path | None], ...]
    qemu: Path
    llvm_bin: Path
    output: Path
    qemu_build: Path | None = None
    bitcode: Path | None = None
    bitcode_provenance: Path | None = None
    qemu_source: Path | None = None
    target: str | None = None
    specializer: Path | None = None
    clang_arg: tuple[str, ...] = ()
    callee_depth: int = 1
    limit: int | None = None
    cc: str = "cc"
    cache_dir: Path | None = None
    helpers: tuple[str, ...] = ()
    sites: tuple[str, ...] = ()
    interactive: bool = False
    helper_model: str | None = None
    tb_state_model: str | None = None
    helper_model_callees: str | None = None

    def __post_init__(self):
        if bool(self.qemu_build) == bool(self.bitcode):
            raise ValueError("supply exactly one of --qemu-build and --bitcode")
        if bool(self.bitcode) != bool(self.bitcode_provenance):
            raise ValueError("--bitcode and its --bitcode-provenance must be supplied together")
        if self.tb_state_model and self.tb_state_model != "cortex-m4":
            raise ValueError("unsupported --tb-state-model")
        if self.helper_model and self.helper_model not in {"cortex-m4", "cortex-m3"}:
            raise ValueError("unsupported --helper-model")
        if self.tb_state_model and self.helper_model and self.tb_state_model != self.helper_model:
            raise ValueError("TB getter and helper models must match")
        groups = {"cortex-m4": {"runtime", "secure-reg", "all"}, "cortex-m3": {"all"}}
        if self.helper_model_callees is not None and self.helper_model_callees not in groups.get(self.helper_model, ()):
            raise ValueError("--helper-model-callees requires a supported callee group for the selected --helper-model")
        if self.callee_depth < 0 or (self.limit is not None and self.limit < 1):
            raise ValueError("callee depth must be nonnegative and tuple limit must be positive")


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def output(argv, *, cwd=None):
    return subprocess.check_output(argv, text=True, cwd=cwd)


def compile_rows(build):
    """Index compile DB entries by their actual native object, never by basename."""
    rows = {}
    for row in json.loads((build / "compile_commands.json").read_bytes()):
        directory = Path(row["directory"])
        args = row.get("arguments") or shlex.split(row["command"])
        obj = row.get("output") or args[args.index("-o") + 1]
        key = (directory / obj).resolve()
        if key in rows and rows[key] != (directory, args, row["file"]):
            raise ValueError(f"ambiguous compilation for {key}")
        rows[key] = directory, args, row["file"]
    return rows


def linked_objects(build, target, rows):
    """Walk the Ninja link edges through project archives to their object files."""
    pending = [target]
    visited = set()
    objects = set()
    while pending:
        name = pending.pop()
        if name in visited:
            continue
        visited.add(name)
        listing = output(["ninja", "-t", "query", name], cwd=build)
        for line in listing.split("  outputs:", 1)[0].splitlines()[2:]:
            item = line.strip()
            if item.startswith("|| "):
                continue
            item = item.removeprefix("| ")
            path = (build / item).resolve()
            if path in rows:
                objects.add(path)
            elif item.endswith(".a") and path.is_relative_to(build):
                pending.append(item)
    if not objects:
        raise ValueError(f"no compile-database objects in the link for {target}")
    return sorted(objects)


def definitions(objects):
    found = defaultdict(set)
    for first in range(0, len(objects), 128):
        listing = output(["nm", "-A", "-P", "-g", "--defined-only", *objects[first:first + 128]])
        for line in listing.splitlines():
            obj, sep, symbol = line.partition(": ")
            fields = symbol.split()
            if sep and len(fields) >= 2 and fields[1] in {"T", "W"}:
                found[fields[0]].add(Path(obj))
    return found


def compiler_macros(compiler, flags, cwd):
    listing = output([compiler, *flags, "-dM", "-E", "-x", "c", os.devnull], cwd=cwd)
    return dict(re.findall(r"^#define (\w+) (.*)$", listing, re.MULTILINE))


def stack_clash_enabled(compiler, flags, cwd, clang):
    argv = [compiler, *flags, "-x", "c", "-c", os.devnull, "-o", os.devnull]
    if clang:
        # Clang puts the effective option on its frontend invocation.
        trace = subprocess.run([*argv, "-###"], cwd=cwd, text=True,
                               stderr=subprocess.PIPE, check=True).stderr
        return '"-fstack-clash-protection"' in trace
    listing = output([*argv, "-Q", "--help=common"], cwd=cwd)
    flag = re.search(r"^\s*-fstack-clash-protection\s+\[(enabled|disabled)\]", listing, re.MULTILINE)
    if flag is None:
        raise ValueError(f"cannot determine stack-clash policy of {compiler}")
    return flag[1] == "enabled"


def sidecar_options(compiler, clang, flags, cwd, extra):
    """Match the native host ABI and the driver's effective distribution defaults."""
    native = compiler_macros(compiler, flags, cwd)
    triple = output([compiler, "-dumpmachine"], cwd=cwd).strip()
    options = [] if any(f in ("--target", "-target") or f.startswith(("--target=", "-target="))
                        for f in flags) else ["--target=" + triple]
    # GCC-specific warning names in QEMU's compile database do not affect codegen.
    options.extend(["-Wno-error", "-Wno-unknown-warning-option"])
    sidecar_flags = [*flags, *options, *extra]
    sidecar = compiler_macros(clang, sidecar_flags, cwd)
    abi = ("__x86_64__", "__linux__", "__ILP32__", "__LP64__", "__BYTE_ORDER__", "__CHAR_BIT__",
           "__SIZEOF_SHORT__", "__SIZEOF_INT__", "__SIZEOF_LONG__", "__SIZEOF_LONG_LONG__",
           "__SIZEOF_POINTER__", "__SIZEOF_LONG_DOUBLE__", "__LDBL_MANT_DIG__")
    mismatches = [name for name in abi if native.get(name) != sidecar.get(name)]
    if mismatches:
        raise ValueError(f"native and Clang host ABI disagree on {', '.join(mismatches)}")
    hardening = []
    if native.get("__CET__") != sidecar.get("__CET__"):
        cet = {None: "none", "0": "none", "1": "branch", "2": "return", "3": "full"}
        hardening.append("-fcf-protection=" + cet[native.get("__CET__")])
    if native.get("_FORTIFY_SOURCE") != sidecar.get("_FORTIFY_SOURCE"):
        hardening.append("-U_FORTIFY_SOURCE")
        if "_FORTIFY_SOURCE" in native:
            hardening.append("-D_FORTIFY_SOURCE=" + native["_FORTIFY_SOURCE"])
    protectors = (("__SSP_ALL__", "-fstack-protector-all"), ("__SSP_STRONG__", "-fstack-protector-strong"),
                  ("__SSP__", "-fstack-protector"))
    native_ssp = next((flag for macro, flag in protectors if macro in native), "-fno-stack-protector")
    sidecar_ssp = next((flag for macro, flag in protectors if macro in sidecar), "-fno-stack-protector")
    if native_ssp != sidecar_ssp:
        hardening.append(native_ssp)
    clash = stack_clash_enabled(compiler, flags, cwd, "__clang__" in native)
    if clash != stack_clash_enabled(clang, sidecar_flags, cwd, True):
        hardening.append("-fstack-clash-protection" if clash else "-fno-stack-clash-protection")
    return [*options, *hardening], {"native_driver_target": triple, "abi": {k: native.get(k) for k in abi},
                                   "native_cet": native.get("__CET__"), "native_fortify": native.get("_FORTIFY_SOURCE"),
                                   "native_stack_protector": native_ssp, "native_stack_clash": clash,
                                   "mirrored_flags": hardening}


def emit_module(obj, row, work, llvm, args, receipt, *, frontend=False):
    cwd, native, source = row
    source = (cwd / source).resolve()
    if source.suffix != ".c":
        raise ValueError(f"cannot generate C bitcode from {source}. Supply configured --bitcode instead.")
    i = 0
    while Path(native[i]).name in {"ccache", "sccache"}:
        i += 1
    compiler = native[i]
    version = output([compiler, "--version"], cwd=cwd).splitlines()[0]
    sidecar_version = output([llvm / "clang", "--version"]).splitlines()[0]
    opts = []
    remaining = iter(native[i + 1:])
    for flag in remaining:
        if flag in {"-o", "-MQ", "-MF", "-MT", "-MJ"}:
            next(remaining)
        elif flag not in {"-MD", "-MMD", "-MP", "-Werror"}:
            if flag.startswith(("@", "-save-temps", "-Wp,-M", "-fplugin", "-specs=")):
                raise ValueError(f"unsupported configured compiler option {flag}. Supply matched --bitcode.")
            opts.append(flag)
    dest = work / f"{len(receipt):04d}-{obj.stem}.bc"
    probe = [flag for flag in opts if flag != "-c" and
             (flag.startswith("-") or (cwd / flag).resolve() != source)]
    detected, host = sidecar_options(compiler, llvm / "clang", probe, cwd, args.clang_arg)
    argv = [str(llvm / "clang"), *opts, *detected, *args.clang_arg, "-emit-llvm", "-o", str(dest)]
    if frontend:
        argv.extend(["-Xclang", "-disable-llvm-passes"])
    before = sha(obj), sha(source)
    subprocess.run(argv, cwd=cwd, check=True)
    if before != (sha(obj), sha(source)):
        raise ValueError(f"QEMU build changed during sidecar compilation of {source}")
    receipt[str(obj)] = {"object_sha256": before[0], "source": str(source),
                         "source_sha256": before[1], "compiler": version, "sidecar_compiler": sidecar_version,
                         "host_configuration": host, "cwd": str(cwd),
                         "native_argv": native, "sidecar_argv": argv, "bitcode_sha256": sha(dest)}
    return dest


def callees(module, llvm):
    run = subprocess.run([llvm / "opt", "-passes=print-callgraph", "-disable-output", module],
                         text=True, stderr=subprocess.PIPE, check=True)
    edges = defaultdict(set)
    source = None
    for line in run.stderr.splitlines():
        if line.startswith("Call graph node"):
            node = re.match(r"Call graph node for function: '([^']+)'", line)
            source = node.group(1) if node else None
        elif source and (call := re.search(r" calls function '([^']+)'$", line)):
            edges[source].add(call.group(1))
    return edges


def build_bitcode(args, roots, work, receipt):
    build, llvm = args.qemu_build, args.llvm_bin
    target = args.target or args.qemu.name
    if sha(build / target) != sha(args.qemu):
        raise ValueError("Meson target differs from the capture ELF. Supply its actual build or matched --bitcode.")
    dry_run = output(["ninja", "-n", target], cwd=build)
    if "no work to do." not in dry_run:
        raise ValueError("QEMU build is stale. Finish the configured build and recapture using its executable.")
    db = compile_rows(build)
    objects = linked_objects(build, target, db)
    native = definitions(objects)
    manifest = receipt["discovery"] = {
        "target": target, "build": str(build), "compile_database_sha256": sha(build / "compile_commands.json"),
        "link_objects": len(objects), "roots": sorted(roots), "modules": {}, "unresolved": {}}
    compiled = {}
    frontier = set(roots)
    reached = set()
    module = work / "qemu-helpers.bc"
    for depth in range(args.callee_depth + 1):
        selected = set()
        for name in sorted(frontier - reached):
            matches = native.get(name, set())
            if len(matches) == 1:
                selected.update(matches)
            elif not name.startswith("llvm."):
                manifest["unresolved"][name] = [str(p) for p in sorted(matches)]
                if name in roots:
                    raise ValueError(f"expected one linked object defining profiled helper {name}, found {matches}")
        for obj in sorted(selected - compiled.keys()):
            compiled[obj] = emit_module(obj, db[obj], work, llvm, args, manifest["modules"])
        if not compiled:
            raise ValueError("no helpers have matching native translation units")
        subprocess.run([llvm / "llvm-link", *compiled.values(), "-o", module], check=True)
        if depth == args.callee_depth:
            break
        graph = callees(module, llvm)
        reached.update(frontier)
        frontier = {callee for root in frontier for callee in graph[root]} - reached
        if not frontier:
            break
    subprocess.run([llvm / "opt", "-passes=verify", "-disable-output", module], check=True)
    if "no work to do." not in output(["ninja", "-n", target], cwd=build):
        raise ValueError("QEMU build changed while the sidecar bitcode was being prepared")
    return module


def merge_profiles(directories, filename, output, snapshot_id):
    """Combine execution counts from the same snapshot while keeping one row per site."""
    roots = set()
    with ExitStack() as stack:
        streams = [stack.enter_context((directory / filename).open("rb")) for directory in directories]
        if filename == "all-sites.jsonl" and len(streams) == 1:
            shutil.copyfileobj(streams[0], output)
            return roots
        for lines in zip_longest(*streams):
            if None in lines:
                raise ValueError(f"site inventory differs between profiles for {snapshot_id}")
            row, *others = (json.loads(line) for line in lines)
            for other in others:
                left, right = row.get("site_calls"), other.pop("site_calls", None)
                if other != {k: v for k, v in row.items() if k != "site_calls"}:
                    raise ValueError(f"site evidence differs between profiles for {snapshot_id}")
                if right is not None:
                    row["site_calls"] = (left or 0) + right
            if filename == "site-facts.jsonl":
                roots.add(row["helper"])
                row["snapshot_id"] = snapshot_id
            output.write((json.dumps(row, separators=(",", ":")) + "\n").encode())
    return roots


def verify_bitcode(bitcode, provenance, backend_sha):
    origin = json.loads(provenance.read_bytes())
    expected = (origin.get("module_sha256") or origin.get("bitcode_sha256")
                or (origin.get("bitcode") or {}).get("sha256", ""))
    if (origin.get("qemu_sha256", "").removeprefix("sha256:") != backend_sha
            or expected.removeprefix("sha256:") != sha(bitcode)):
        raise ValueError("supplied bitcode or QEMU differs from the configured build's provenance")


def prepare(args: CatalogOptions):
    backend_sha = sha(args.qemu)
    if args.bitcode:
        verify_bitcode(args.bitcode, args.bitcode_provenance, backend_sha)
    source = args.qemu_source
    if source is None and args.qemu_build:
        info = json.loads((args.qemu_build / "meson-info/meson-info.json").read_bytes())
        source = Path(info["directories"]["source"])
    if not source or not (source / "scripts/tcg-helper-specialization-registry.py").is_file():
        raise ValueError("supply --qemu-source pointing to a QEMU tree with helper catalog support")
    work = args.output
    work.mkdir(parents=True, exist_ok=False)
    receipt = {"schema": "scopt.helper-catalog-preparation/1", "qemu": str(args.qemu),
               "qemu_sha256": backend_sha, "llvm": output([args.llvm_bin / "llvm-config", "--version"]).strip(),
               "training": [], "callee_depth": args.callee_depth}
    roots = set()
    seen = set()
    inputs = defaultdict(list)
    facts = work / "site-facts.jsonl"
    inventory = work / "all-sites.jsonl"
    for index, (snapshot, profile) in enumerate(args.training):
        destination = work / f"training-{index + 1}"
        collect(snapshot, profile, args.qemu, destination, inventory=True, helper_model=args.helper_model)
        summary = json.loads((destination / "summary.json").read_bytes())
        identity = summary["snapshot_id"], summary["helper_profile_sha256"]
        if identity in seen:
            raise ValueError(f"duplicate training snapshot/profile pair {identity}")
        seen.add(identity)
        inputs[summary["snapshot_id"]].append(destination)
        receipt["training"].append(summary)
    with facts.open("wb") as combined, inventory.open("wb") as all_sites:
        for snapshot_id, directories in inputs.items():
            roots.update(merge_profiles(directories, "site-facts.jsonl", combined, snapshot_id))
            merge_profiles(directories, "all-sites.jsonl", all_sites, snapshot_id)
    # The configured IR must have the same identity whether we request one
    # native variant or the full catalog, so both can share compiled objects.
    module_roots = roots
    selectors = None
    if args.helpers or args.sites or args.interactive:
        selected = work / "selected-site-facts.jsonl"
        roots, selectors = select_facts(inventory, facts, args.helpers, args.sites, args.interactive, selected)
        facts = selected
    if not roots:
        raise ValueError(f"no eligible helper bindings in the selected calls. See {inventory}")
    module = args.bitcode or build_bitcode(args, module_roots, work, receipt)
    receipt["bitcode"] = {"path": str(module), "sha256": sha(module),
                          "source": "supplied" if args.bitcode else "compile_database"}
    if args.bitcode_provenance:
        receipt["bitcode"]["provenance_sha256"] = sha(args.bitcode_provenance)
    variants = work / "variants"
    manifest = variants / "variants.json"
    cache_dir = args.cache_dir
    if cache_dir is None:
        cache_home = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
        cache_dir = Path(cache_home) / "scopt" / "helper-spec"
    cache = OnDemandCatalog(module, args.llvm_bin, cache_dir, opt_level=3, specializer=args.specializer)
    build_model = None
    if args.helper_model == "cortex-m3":
        from .model_features import build_m3_variant
        receipt["helper_model"] = {"model": args.helper_model, "applied": False, "reason": "helper_not_selected"}

        def build_model(directory):
            variant, record = build_m3_variant(args, source, directory)
            receipt["helper_model"] = record
            return variant

    status = generate_catalog(site_facts=facts, bitcode=module, llvm_bin=args.llvm_bin, opt_level=3,
                              output=variants, cache=cache, limit=args.limit, selected_sites=selectors, build_model=build_model)
    receipt["specializer_cache"] = {"key": cache.key, "hits": cache.cache_hits, "misses": cache.cache_misses}
    if status:
        raise ValueError(f"no eligible helper variants were generated. See {manifest}")
    if args.helper_model == "cortex-m4":
        from .model_features import specialize_model
        receipt["helper_model"] = specialize_model(args, source, manifest)
    if args.tb_state_model:
        from .model_features import prepare_tb_getters
        receipt["tb_state_model"] = prepare_tb_getters(args, source, manifest)
    bundle = work / "helper-catalog.o"
    link_catalog(manifest, source, bundle, args.cc)
    if sha(args.qemu) != backend_sha or sha(module) != receipt["bitcode"]["sha256"]:
        raise ValueError("QEMU executable or input bitcode changed during helper generation")
    receipt.update(catalog_sha256=sha(bundle), variants_sha256=sha(manifest))
    (work / "preparation.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(f"QEMU catalog object: {bundle}")
