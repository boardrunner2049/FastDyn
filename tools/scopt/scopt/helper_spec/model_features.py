"""Build LLVM-specialized ARM helpers from the exact configured CPU definitions."""

from contextlib import contextmanager
from pathlib import Path
import json
import os
import shlex
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection

from ..analysis.envlayout import _print_ints
from . import M3_REBUILD
from .prepare import compile_rows, definitions, emit_module, linked_objects, output, sha


VARIANT = "scopt_spec_helper_cpsr_write_a2_i32_f0000000"
REBUILD = "scopt_model_rebuild_hflags"
CONTRACT = "tcg_register_arm_helper_model_v1"
MODEL_TYPE = "cortex-m4-arm-cpu"
MODEL_FEATURES = 0x150102C2E8
MODULES = {"hflags": ("arm_rebuild_hflags", "target/arm/tcg/hflags.c"),
           "helper": ("fp_exception_el", "target/arm/helper.c")}
RUNTIME_CALLEES = {
    "debug": ("arm_singlestep_active", "target/arm/debug_helper.c"),
    "v7m": ("arm_v7m_mmu_idx_for_secstate", "target/arm/tcg/m_helper.c"),
    "nvic": ("armv7m_nvic_neg_prio_requested", "hw/intc/armv7m_nvic.c"),
}
# These QEMU routines read architectural state using their ordinary native
# ABI. Assertion functions retain their QEMU diagnostics and never return.
NATIVE_CALLEES = {
    "__assert_fail", "access_secure_reg", "g_assertion_message_expr", "aa64_va_parameter_tbi", "aa64_va_parameter_tbid",
    "aa64_va_parameter_tcma", "arm_hcr_el2_eff", "arm_sctlr", "arm_security_space",
    "arm_security_space_below_el3", "arm_singlestep_active", "arm_v7m_mmu_idx_for_secstate",
    "el_is_in_host", "sme_exception_el", "stage_1_mmu_idx", "sve_exception_el",
    "sve_vqm1_for_el", "sve_vqm1_for_el_sm",
}


def _run(*argv):
    subprocess.run(argv, check=True)


def _check_tail(path):
    """Only redirect the existing final rel32 jump in this single public wrapper."""
    with path.open("rb") as stream:
        elf = ELFFile(stream)
        if elf["e_machine"] != "EM_X86_64" or elf["e_type"] != "ET_REL":
            raise ValueError("model specialization requires an x86-64 relocatable helper")
        table = elf.get_section_by_name(".symtab")
        entries = table.get_symbol_by_name(VARIANT) or []
        if (len(entries) != 1 or entries[0]["st_info"]["type"] != "STT_FUNC"
                or entries[0]["st_info"]["bind"] != "STB_GLOBAL"
                or not isinstance(entries[0]["st_shndx"], int)):
            raise ValueError("missing native NZCV wrapper")
        entry = entries[0]
        end = entry["st_value"] + entry["st_size"]
        code = elf.get_section(entry["st_shndx"]).data()
        targets = []
        for section in elf.iter_sections():
            if isinstance(section, RelocationSection):
                symbols = elf.get_section(section["sh_link"])
                for relocation in section.iter_relocations():
                    if symbols.get_symbol(relocation["r_info_sym"]).name == "arm_rebuild_hflags":
                        targets.append((section["sh_info"], relocation["r_offset"],
                                        relocation["r_info_type"], relocation.entry.get("r_addend")))
        if (entry["st_size"] < 5 or end > len(code) or code[end - 5] != 0xE9 or
                targets not in ([(entry["st_shndx"], end - 4, 4, -4)],
                                [(entry["st_shndx"], end - 4, 2, -4)])):
            raise ValueError("the wrapper lacks a unique direct tail jump to arm_rebuild_hflags")


def _build_transformer(llvm, work):
    config = llvm / "llvm-config"
    flags = shlex.split(output([config, "--cxxflags", "--ldflags", "--link-shared", "--libs",
                                "core", "irreader", "bitwriter", "--system-libs"]))
    libdir = output([config, "--libdir"]).strip()
    transformer = work / "model-features"
    _run(*shlex.split(os.environ.get("CXX", "c++")), Path(__file__).with_suffix(".cpp"),
         *flags, "-Wl,-rpath," + libdir, "-o", transformer)
    return transformer


def rebuild_modules(callees):
    return MODULES | RUNTIME_CALLEES if callees in {"runtime", "all"} else MODULES


def build_rebuild(llvm, modules, offset, mask, work, *, callees=None, m32=False):
    """Extract same-build definitions, fold only the bound field and optimize together."""
    transformer = _build_transformer(llvm, work)
    prepared = []
    for kind in rebuild_modules(callees):
        # Promote local argument spill slots before verifying the GEP base against env.
        promoted = work / f"{kind}-ssa.bc"
        _run(llvm / "opt", "-passes=mem2reg,verify", modules[kind], "-o", promoted)
        selected = work / f"{kind}-features.bc"
        mode = "hflags-secure" if kind == "hflags" and callees in {"secure-reg", "all"} else kind
        if m32 and kind == "hflags":
            mode = "hflags-m32"
        _run(transformer, mode, promoted, selected, hex(offset), hex(mask))
        prepared.append(selected)
    combined = work / "rebuild.bc"
    _run(llvm / "llvm-link", *prepared, "-o", combined)
    if callees:
        _run(transformer, "audit-callees", combined)
    return _compile_clone(llvm, transformer, REBUILD, combined, NATIVE_CALLEES, work)


def _compile_clone(llvm, transformer, symbol, combined, allowed, work):
    optimized = work / f"{symbol}-O3.bc"
    reachable = work / f"{symbol}-reachable.bc"
    _run(llvm / "opt", "-passes=internalize,globaldce,verify",
         "-internalize-public-api-list=" + symbol, combined, "-o", reachable)
    _run(transformer, "audit", reachable)
    _run(llvm / "opt", "-passes=internalize,globaldce,default<O3>,strip-dead-prototypes,verify",
         "-internalize-public-api-list=" + symbol, combined, "-o", optimized)
    obj = work / f"{symbol}.o"
    _run(llvm / "llc", "-O=3", "-relocation-model=pic", "-filetype=obj", optimized, "-o", obj)
    names = output([llvm / "llvm-nm", "--extern-only", "--defined-only", "--format=just-symbols", obj])
    with obj.open("rb") as stream:
        elf = ELFFile(stream)
        writable = any(section["sh_size"] and int(section["sh_flags"]) & 1 for section in elf.iter_sections())
    dependencies = output([llvm / "llvm-nm", "--undefined-only", "--format=just-symbols", obj]).splitlines()
    unreviewed = set(dependencies) - allowed
    if unreviewed:
        raise ValueError(f"LLVM model rebuild references unreviewed native callees: {sorted(unreviewed)}")
    if names.splitlines() != [symbol] or writable:
        raise ValueError("LLVM model object retained a public definition or writable storage")
    return obj


def bind_model_object(llvm, cc, wrapper, rebuild, offset, work):
    _check_tail(wrapper)
    # Rename this wrapper's undefined relocation only. Other users of QEMU's
    # arm_rebuild_hflags symbol in the same executable keep their original target.
    redirected = work / "wrapper.o"
    _run(llvm / "llvm-objcopy", "--redefine-sym", "arm_rebuild_hflags=" + REBUILD, wrapper, redirected)
    source = work / "model-contract.c"
    source.write_text(
        '#include <stdint.h>\n'
        f'extern void {CONTRACT}(const char *, uint64_t, uint64_t);\n'
        'static void __attribute__((constructor)) register_model(void)\n'
        '{\n'
        f'    {CONTRACT}("{MODEL_TYPE}", UINT64_C({MODEL_FEATURES}), UINT64_C({offset}));\n'
        '}\n')
    registration = work / "model-contract.o"
    # The constructor travels inside the variant, even if the manifest is
    # handed to another supported registry linker. An older QEMU cannot link it.
    _run(cc, "-O2", "-fPIC", "-c", source, "-o", registration)
    obj = work / "model-variant.o"
    _run(cc, "-nostdlib", "-r", redirected, rebuild, registration, "-o", obj)
    _run(llvm / "llvm-objcopy", "--localize-symbol=" + REBUILD, obj)
    if CONTRACT not in output([llvm / "llvm-nm", "--undefined-only", "--format=just-symbols", obj]).splitlines():
        raise ValueError("model helper lacks its cold runtime admission reference")
    return obj


def _configured_modules(args, source, work, receipts, *, required=MODULES):
    build = args.qemu_build
    target = args.target or args.qemu.name
    if sha(build / target) != sha(args.qemu) or "no work to do." not in output(["ninja", "-n", target], cwd=build):
        raise ValueError("model helper requires the current configured capture executable")
    database = compile_rows(build)
    objects = definitions(linked_objects(build, target, database))
    modules = {}
    for kind, (symbol, filename) in required.items():
        matches = objects.get(symbol, set())
        if len(matches) != 1:
            raise ValueError(f"expected one QEMU object defining {symbol}")
        obj = next(iter(matches))
        directory, _, path = database[obj]
        if (directory / path).resolve() != (source / filename).resolve():
            raise ValueError(f"unexpected native translation unit for {symbol}")
        modules[kind] = emit_module(obj, database[obj], work, args.llvm_bin, args, receipts, frontend=True)
    return modules


def _attested_modules(args, source, receipts, *, required=MODULES):
    # These additional fields use the same trusted build receipt as the normal
    # --bitcode path. Source and native input objects remain available for audit.
    provenance = args.bitcode_provenance
    origin = json.loads(provenance.read_bytes())
    if origin.get("qemu_sha256", "").removeprefix("sha256:") != sha(args.qemu):
        raise ValueError("model IR provenance belongs to a different capture executable")
    rows = origin.get("arm_model_modules")
    if not isinstance(rows, dict) or not required.keys() <= rows.keys():
        raise ValueError("missing required arm_model_modules in --bitcode-provenance")
    modules = {}
    for kind, (_, filename) in required.items():
        row = rows[kind]
        expected = ("frontend", "frontend_sha256", "native_object", "native_object_sha256", "source_sha256")
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k] for k in expected):
            raise ValueError(f"incomplete {kind} model IR provenance")
        module = provenance.parent / row["frontend"]
        native = provenance.parent / row["native_object"]
        if (sha(module) != row["frontend_sha256"] or sha(native) != row["native_object_sha256"]
                or sha(source / filename) != row["source_sha256"]):
            raise ValueError(f"{kind} frontend IR, native object or QEMU source digest mismatch")
        receipts[kind] = row
        modules[kind] = module
    return modules


@contextmanager
def model_modules(args, source, required, work, receipts):
    modules = (_configured_modules(args, source, work, receipts, required=required) if args.qemu_build
               else _attested_modules(args, source, receipts, required=required))
    yield modules
    if args.qemu_build:
        target = args.target or args.qemu.name
        if ("no work to do." not in output(["ninja", "-n", target], cwd=args.qemu_build)
                or sha(args.qemu_build / target) != sha(args.qemu)):
            raise ValueError("QEMU build changed during model helper generation")
    else:
        final = {}
        if _attested_modules(args, source, final, required=required) != modules or final != receipts:
            raise ValueError("model IR provenance changed during compilation")


def build_m3_variant(args, source, directory):
    """Build the complete M-profile helper. The registry binds the CPU before translation."""
    size, offset = _print_ints(args.qemu, ["sizeof(((CPUARMState*)0)->features)", "&((CPUARMState*)0)->features"])
    if size != 8 or offset <= 0 or offset % 8:
        raise ValueError("QEMU debug types lack the required ARM feature word")
    mask = 0x140102C2E8
    symbol = f"scopt_spec_{M3_REBUILD}_model_cortex_m3"
    required = rebuild_modules("all") | {"hflags": (M3_REBUILD, MODULES["hflags"][1])}
    receipts = {}
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        work = Path(temp)
        with model_modules(args, source, required, work, receipts) as modules:
            obj = build_rebuild(args.llvm_bin, modules, offset, mask, work, callees="all", m32=True)
            renamed = work / "variant.o"
            _run(args.llvm_bin / "llvm-objcopy", "--redefine-sym", f"{REBUILD}={symbol}", obj, renamed)
        digest = sha(renamed)
        name = f"{symbol}-{digest[:16]}.o"
        renamed.replace(directory / name)
    contract = {"model": "cortex-m3", "qom_type": "cortex-m3-arm-cpu", "features": hex(mask),
                "features_offset": offset, "admission": CONTRACT}
    return ({"helper": M3_REBUILD, "constants": {}, "symbol": symbol, "object": name,
             "sha256": digest, "model_features": contract},
            {**contract, "modules": receipts, "applied": True, "object_sha256": digest})


def specialize_model(args, source, manifest):
    catalog = json.loads(manifest.read_bytes())
    rows = [r for r in catalog["variants"] if r.get("symbol") == VARIANT]
    if not rows:
        return {"model": args.helper_model, "applied": False, "reason": "nzcv_variant_not_selected"}
    if len(rows) != 1 or rows[0]["helper"] != "helper_cpsr_write" or rows[0]["constants"] != {"2": 0xf0000000}:
        raise ValueError("unexpected NZCV variant binding")
    row = rows[0]
    wrapper = manifest.parent / row["object"]
    if sha(wrapper) != row["sha256"]:
        raise ValueError("generic NZCV variant differs from its catalog digest")
    _check_tail(wrapper)

    size, offset = _print_ints(args.qemu, ["sizeof(((CPUARMState*)0)->features)", "&((CPUARMState*)0)->features"])
    if size != 8 or offset < 0 or offset % 8:
        raise ValueError("QEMU debug types lack the required 64-bit ARM feature field")
    receipts = {}
    callees = args.helper_model_callees
    required = rebuild_modules(callees)
    with tempfile.TemporaryDirectory(dir=manifest.parent) as temp:
        work = Path(temp)
        with model_modules(args, source, required, work, receipts) as modules:
            rebuild = build_rebuild(args.llvm_bin, modules, offset, MODEL_FEATURES, work, callees=callees)
            model = bind_model_object(args.llvm_bin, args.cc, wrapper, rebuild, offset, work)
        contract = {"model": args.helper_model, "qom_type": MODEL_TYPE, "features": hex(MODEL_FEATURES),
                    "features_offset": offset, "admission": CONTRACT, "base_object_sha256": row["sha256"],
                    "rebuild_sha256": sha(rebuild), "applied": True}
        if callees:
            contract["callee_group"] = callees
        digest = sha(model)
        name = f"{VARIANT}-{digest[:16]}.o"
        model.replace(manifest.parent / name)
        row.update(object=name, sha256=digest, model_features=contract)
        completed = work / "catalog.json"
        completed.write_text(json.dumps(catalog, indent=2) + "\n")
        completed.replace(manifest)
    return {**contract, "modules": receipts, "object_sha256": digest}


GETTER_REGISTRATION = "tcg_register_arm_tb_getters_v1"
GETTERS = {"getter-live": "scopt_arm_tb_state_live", "getter-model": "scopt_arm_tb_state_model"}


def build_getters(llvm, cc, hflags, offset, work):
    """Build two call-compatible getters from the same configured translation unit."""
    transformer = _build_transformer(llvm, work)
    promoted = work / "getter-ssa.bc"
    _run(llvm / "opt", "-passes=mem2reg,verify", hflags, "-o", promoted)
    clones = {}
    for kind, symbol in GETTERS.items():
        selected = work / f"{kind}.bc"
        _run(transformer, kind, promoted, selected, hex(offset), hex(MODEL_FEATURES))
        # Any remaining call out of this configured getter needs a fresh review.
        clones[kind] = _compile_clone(llvm, transformer, symbol, selected, set(), work)

    registration = work / "getter-registration.c"
    registration.write_text(
        '#include <stdint.h>\nstruct CPUState;\nstruct TCGTBCPUState;\n'
        'typedef struct TCGTBCPUState (*Getter)(struct CPUState *);\n'
        f'extern void {GETTER_REGISTRATION}(const char *, uint64_t, uint64_t, Getter, Getter);\n'
        + ''.join(f'extern __attribute__((visibility("hidden"))) struct TCGTBCPUState {symbol}(struct CPUState *);\n'
                  for symbol in GETTERS.values())
        + 'static void __attribute__((constructor)) register_getters(void)\n{\n'
        f'    {GETTER_REGISTRATION}("{MODEL_TYPE}", UINT64_C({MODEL_FEATURES}),'
        f' UINT64_C({offset}), {GETTERS["getter-live"]}, {GETTERS["getter-model"]});\n}}\n')
    registry = work / "getter-registration.o"
    _run(cc, "-O2", "-fPIC", "-c", registration, "-o", registry)
    bundle = work / "getters.o"
    _run(cc, "-nostdlib", "-r", registry, *clones.values(), "-o", bundle)
    _run(llvm / "llvm-objcopy", *("--localize-symbol=" + sym for sym in GETTERS.values()), bundle)
    undefined = output([llvm / "llvm-nm", "--undefined-only", "--format=just-symbols", bundle])
    if undefined.splitlines() != [GETTER_REGISTRATION]:
        raise ValueError("TB getter bundle lacks its unique cold registration")
    return bundle, {kind: sha(obj) for kind, obj in clones.items()}


def prepare_tb_getters(args, source, manifest):
    required = {"hflags": ("arm_get_tb_cpu_state", "target/arm/tcg/hflags.c")}
    size, offset = _print_ints(args.qemu, ["sizeof(((CPUARMState*)0)->features)", "&((CPUARMState*)0)->features"])
    if size != 8 or offset < 0 or offset % 8:
        raise ValueError("QEMU debug types lack the required ARM feature word")
    receipts = {}
    with tempfile.TemporaryDirectory(dir=manifest.parent) as temp:
        work = Path(temp)
        with model_modules(args, source, required, work, receipts) as modules:
            obj, clones = build_getters(args.llvm_bin, args.cc, modules["hflags"], offset, work)
        digest = sha(obj)
        record = {"model": args.tb_state_model, "qom_type": MODEL_TYPE,
                  "features": hex(MODEL_FEATURES), "features_offset": offset,
                  "registration": GETTER_REGISTRATION, "clones": clones,
                  "object": f"arm-tb-getters-{digest[:16]}.o", "sha256": digest}
        obj.replace(manifest.parent / record["object"])
        catalog = json.loads(manifest.read_bytes())
        catalog["tb_state_getters"] = record
        updated = work / "manifest.json"
        updated.write_text(json.dumps(catalog, indent=2) + "\n")
        updated.replace(manifest)
    return {**record, "modules": receipts}
