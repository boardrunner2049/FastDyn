"""Deepen selected ARM SoftFloat variants while preserving the rest of an O4 catalog."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile

from .generate import binding
from .link_catalog import link_catalog
from .on_demand import OnDemandCatalog
from .prepare import CatalogOptions, build_bitcode, sha, verify_bitcode


# These lowering boundaries have been checked in the matched sidecar and guest.
CALLEES = {
    "helper_vfp_divs": ("float32_div", "scopt_soft_f32_div"),
    "helper_vfp_subs": ("float32_sub", "scopt_soft_f32_addsub"),
    "helper_vfp_adds": ("float32_add", "scopt_soft_f32_addsub"),
    "helper_vfp_muls": ("float32_mul", "scopt_soft_f32_mul"),
    "helper_vfp_cmps": ("float32_compare_quiet", None),
    "helper_vfp_cmpes": ("float32_compare", None),
}


def _rank(catalog, profile, helpers, limit):
    if limit < 1:
        raise ValueError("SoftFloat selection limit must be positive")
    weights = {}
    for line in profile.splitlines():
        if line.strip():
            row = json.loads(line)
            key = binding(row)
            weight = row.get("site_calls", 0)
            if type(weight) is not int or weight < 0:
                raise ValueError("invalid site_calls in SoftFloat candidate profile")
            weights[key] = weights.get(key, 0) + weight
    selected = []
    for index, row in enumerate(catalog["variants"]):
        if ("object" in row and row["helper"] in CALLEES and
                (not helpers or row["helper"] in helpers) and binding(row) in weights):
            selected.append((weights[binding(row)], binding(row), index))
    selected.sort(key=lambda item: (-item[0], item[1]))
    return selected[:limit]


def _checked_object(source, dest, row):
    name = row["object"]
    if Path(name).name != name or not name.endswith(".o"):
        raise ValueError(f"invalid base object name: {name}")
    path = dest / name
    shutil.copyfile(source / name, path)
    if sha(path) != row["sha256"]:
        raise ValueError(f"base catalog object failed its SHA-256 check: {name}")


def _functions(qemu):
    with qemu.open("rb") as stream:
        table = ELFFile(stream).get_section_by_name(".symtab")
        if table is None:
            raise ValueError("QEMU needs function symbols for SoftFloat specialization")
        return {s.name for s in table.iter_symbols() if s["st_info"]["type"] == "STT_FUNC"
                and s["st_size"] and s["st_shndx"] != "SHN_UNDEF"}


def _redirect(llvm, module, work):
    config = llvm / "llvm-config"
    flags = subprocess.check_output([config, "--cxxflags", "--ldflags", "--link-shared",
                                    "--libs", "core", "irreader", "bitwriter", "--system-libs"], text=True)
    libdir = subprocess.check_output([config, "--libdir"], text=True).strip()
    verifier = work / "softfloat-forward"
    subprocess.run([*shlex.split(os.environ.get("CXX", "c++")),
                    Path(__file__).with_name("softfloat_forward.cpp"), *shlex.split(flags), "-Xlinker", "-rpath",
                    "-Xlinker", libdir, "-o", verifier], check=True)
    checked = work / "softfloat-checked.bc"
    subprocess.run([verifier, module, checked], check=True)
    return checked


def prepare_softfloat(manifest, candidates, helpers, limit, **options):
    args = CatalogOptions(training=(), **options)
    if helpers and set(helpers) - CALLEES.keys():
        raise ValueError("unknown ARM SoftFloat helper selection")
    dest = args.output
    if dest.exists():
        raise ValueError(f"output already exists: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    source = args.qemu_source
    if source is None and args.qemu_build:
        meta = json.loads((args.qemu_build / "meson-info/meson-info.json").read_bytes())
        source = Path(meta["directories"]["source"])
    if not source or not (source / "scripts/tcg-helper-specialization-registry.py").is_file():
        raise ValueError("provide the matching QEMU source with helper catalog support")
    qemu_sha = sha(args.qemu)
    base_data = manifest.read_bytes()
    profile = candidates.read_bytes()
    catalog = json.loads(base_data)
    ranked = _rank(catalog, profile, helpers, limit)
    if not ranked:
        raise ValueError("no eligible base variant matches the candidate profile and selection")
    native = _functions(args.qemu)
    receipt = {"schema": "scopt.softfloat-callees/1", "base_manifest_sha256": hashlib.sha256(base_data).hexdigest(),
               "profile_sha256": hashlib.sha256(profile).hexdigest(), "qemu_sha256": qemu_sha, "forms": []}
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        work = Path(temp)
        result = work / "output"
        variants = result / "variants"
        variants.mkdir(parents=True)
        for row in catalog["variants"]:
            if "object" in row:
                _checked_object(manifest.parent, variants, row)
        if "tb_state_getters" in catalog:
            _checked_object(manifest.parent, variants, catalog["tb_state_getters"])
        module = args.bitcode
        if module:
            verify_bitcode(module, args.bitcode_provenance, qemu_sha)
        else:
            roots = {key[0] for _, key, _ in ranked}
            module = build_bitcode(args, roots, work, receipt)
        receipt["module_sha256"] = sha(module)
        checked = _redirect(args.llvm_bin, module, work)
        cache_home = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        cache = OnDemandCatalog(checked, args.llvm_bin, args.cache_dir or cache_home / "scopt/helper-spec",
                                softfloat=True)
        for weight, (helper, bindings), index in ranked:
            base = catalog["variants"][index]
            if helper not in native or CALLEES[helper][0] not in native:
                raise ValueError(f"QEMU lacks the original floating-point helper or callee for {helper}")
            row = cache.get(helper, bindings)
            record = {"symbol": base["symbol"], "profile_calls": weight, "base_sha256": base["sha256"]}
            receipt["forms"].append(record)
            if reason := row.get("skipped"):
                record["retained_base"] = reason
                continue
            if row["symbol"] != base["symbol"]:
                raise ValueError("generated helper changed the registry symbol")
            obj = cache.materialize(row, variants)
            imports = subprocess.check_output([args.llvm_bin / "llvm-nm", "--undefined-only",
                                               "--format=just-symbols", obj], text=True).split()
            ordinary, forwarder = CALLEES[helper]
            if ordinary in imports or (forwarder and (forwarder not in imports or forwarder not in native)):
                record["retained_base"] = "the matched module or QEMU lacks the required SoftFloat boundary"
                continue
            if not forwarder and "float32_do_compare" not in _functions(obj):
                record["retained_base"] = "the native object lacks the verified private comparison"
                continue
            catalog["variants"][index] = {**base, **row}
            record["selected_sha256"] = row["sha256"]
        catalog["softfloat_callees"] = {"base_manifest_sha256": receipt["base_manifest_sha256"],
                                        "module_sha256": receipt["module_sha256"]}
        # Ship only the objects referenced by the composed manifest.
        keep = {row["object"] for row in catalog["variants"] if "object" in row}
        if "tb_state_getters" in catalog:
            keep.add(catalog["tb_state_getters"]["object"])
        for obj in variants.glob("*.o"):
            if obj.name not in keep:
                obj.unlink()
        composed = variants / "variants.json"
        composed.write_text(json.dumps(catalog, indent=2) + "\n")
        link_catalog(composed, source, result / "helper-catalog.o", args.cc)
        if sha(args.qemu) != qemu_sha or sha(module) != receipt["module_sha256"]:
            raise ValueError("QEMU or the LLVM module changed during preparation")
        receipt.update(cache_key=cache.key, cache_hits=cache.cache_hits, cache_misses=cache.cache_misses,
                       catalog_sha256=sha(result / "helper-catalog.o"))
        (result / "softfloat.json").write_text(json.dumps(receipt, indent=2) + "\n")
        if dest.exists():
            raise ValueError(f"output already exists: {dest}")
        result.rename(dest)
    return receipt
