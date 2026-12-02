#!/usr/bin/env python3
"""Prepare an O3 native helper catalog from original scopt training snapshots."""

import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

TOOLS = Path(__file__).resolve().parents[1] / "experiments" / "llvm-helper-specialization"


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


def emit_module(obj, row, work, llvm, args, receipt):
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


def build_specializer(llvm, work):
    config = llvm / "llvm-config"
    cflags = shlex.split(output([config, "--cxxflags"]))
    libs = shlex.split(output([config, "--ldflags", "--link-shared", "--libs",
                               "core", "irreader", "ipo", "passes", "transformutils", "bitwriter"]))
    target = work / "specialize"
    subprocess.run([os.environ.get("CXX", "c++"), *cflags, TOOLS / "specialize.cpp",
                    *libs, "-o", target], check=True)
    return target


def prepare(args):
    backend_sha = sha(args.qemu)
    if args.callee_depth < 0 or (args.limit is not None and args.limit < 1):
        raise ValueError("callee depth must be nonnegative and tuple limit must be positive")
    if bool(args.bitcode) != bool(args.bitcode_provenance):
        raise ValueError("--bitcode and its --bitcode-provenance must be supplied together")
    if args.bitcode:
        origin = json.loads(args.bitcode_provenance.read_bytes())
        expected = (origin.get("module_sha256") or origin.get("bitcode_sha256")
                    or (origin.get("bitcode") or {}).get("sha256", ""))
        if (origin.get("qemu_sha256", "").removeprefix("sha256:") != backend_sha
                or expected.removeprefix("sha256:") != sha(args.bitcode)):
            raise ValueError("supplied bitcode or QEMU differs from the configured build's provenance")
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
    facts = work / "site-facts.jsonl"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(TOOLS.parents[1]), env.get("PYTHONPATH"))))
    with facts.open("wb") as combined:
        for index, (snapshot, profile) in enumerate(args.training):
            destination = work / f"training-{index + 1}"
            subprocess.run([sys.executable, TOOLS / "collect.py", "--snapshot", snapshot, "--profile", profile,
                            "--qemu", args.qemu, "--out", destination], env=env, check=True)
            summary = json.loads((destination / "summary.json").read_bytes())
            identity = summary["snapshot_id"], summary["helper_profile_sha256"]
            if identity in seen:
                raise ValueError(f"duplicate training snapshot/profile pair {identity}")
            seen.add(identity)
            receipt["training"].append(summary)
            with (destination / "site-facts.jsonl").open("rb") as stream:
                for line in stream:
                    row = json.loads(line)
                    roots.add(row["helper"])
                    row["snapshot_id"] = summary["snapshot_id"]
                    combined.write((json.dumps(row, separators=(",", ":")) + "\n").encode())
    if not roots:
        raise ValueError("no proven constant helper argument at a profiled training site")
    module = args.bitcode or build_bitcode(args, roots, work, receipt)
    receipt["bitcode"] = {"path": str(module), "sha256": sha(module),
                          "source": "supplied" if args.bitcode else "compile_database"}
    if args.bitcode_provenance:
        receipt["bitcode"]["provenance_sha256"] = sha(args.bitcode_provenance)
    tool = args.specializer or build_specializer(args.llvm_bin, work)
    variants = work / "variants"
    subprocess.run([sys.executable, TOOLS / "generate.py", "--site-facts", facts, "--bitcode", module,
                    "--specializer", tool, "--llvm-bin", args.llvm_bin, "--opt-level", "3", "--output", variants,
                    *(["--limit", str(args.limit)] if args.limit else [])], check=True)
    manifest = variants / "variants.json"
    if sha(args.qemu) != backend_sha or sha(module) != receipt["bitcode"]["sha256"]:
        raise ValueError("QEMU executable or input bitcode changed during helper generation")
    bundle = work / "helper-catalog.o"
    subprocess.run([sys.executable, TOOLS / "link_catalog.py", "--qemu-source", source, "--manifest", manifest,
                    "--output", bundle, "--cc", args.cc], check=True)
    receipt.update(catalog_sha256=sha(bundle), variants_sha256=sha(manifest))
    (work / "preparation.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(f"QEMU catalog object: {bundle}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--training", nargs=2, action="append", required=True, metavar=("SNAPSHOT", "PROFILE"),
                    help="original imported snapshot and exact helper-site profile, repeatable")
    ap.add_argument("--qemu", type=Path, required=True, help="unstripped executable that produced all training captures")
    kind = ap.add_mutually_exclusive_group(required=True)
    kind.add_argument("--qemu-build", type=Path, help="matching, up-to-date Meson/Ninja QEMU build")
    kind.add_argument("--bitcode", type=Path, help="linked sidecar LLVM bitcode from the exact configured QEMU")
    ap.add_argument("--bitcode-provenance", type=Path,
                    help="matching build receipt with qemu_sha256 and module_sha256 or bitcode_sha256")
    ap.add_argument("--qemu-source", type=Path, help="QEMU registry generator source tree, default from Meson")
    ap.add_argument("--target", help="Ninja executable target, defaults to the training QEMU filename")
    ap.add_argument("--llvm-bin", required=True, type=Path, help="LLVM bin directory, including llvm-config and Clang")
    ap.add_argument("--specializer", type=Path, help="prebuilt specialize.cpp executable, built automatically by default")
    ap.add_argument("--clang-arg", action="append", default=[], help="explicit sidecar compiler flag (repeatable)")
    ap.add_argument("--callee-depth", type=int, default=1, help="direct LLVM call graph levels to resolve (default 1)")
    ap.add_argument("--limit", type=int, help="generate up to N tuples ranked by measured helper calls")
    ap.add_argument("--cc", default=os.environ.get("CC", "cc"), help="native compiler for the relocatable registry")
    ap.add_argument("--output", required=True, type=Path, help="new output directory")
    args = ap.parse_args()
    for name in ("output", "qemu", "qemu_source", "qemu_build", "llvm_bin", "bitcode", "bitcode_provenance",
                 "specializer"):
        path = getattr(args, name)
        if path:
            setattr(args, name, path.resolve())
    prepare(args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"prepare_helper_catalog: {exc}")
