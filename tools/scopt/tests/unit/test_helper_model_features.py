"""Check model binding, LLVM field identity and the native variant's cold contract."""

import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from scopt.helper_spec import model_features as model


@pytest.fixture(scope="module")
def llvm():
    override = os.environ.get("SCOPT_TEST_LLVM_BIN")
    config = shutil.which("llvm-config-20") or shutil.which("llvm-config")
    if not (override or config):
        pytest.skip("needs LLVM 20 development tools")
    return Path(override) if override else Path(config).resolve().parent


FEATURE = """
target triple = "x86_64-linux-gnu"
target datalayout = "e-m:e-p:64:64-i64:64-n8:16:32:64-S128"
%struct.CPUArchState = type { i64, i64, i32 }
define internal i32 @arm_feature(ptr %env, i32 %bit) {
  %p = getelementptr %struct.CPUArchState, ptr %env, i32 0, i32 1
  %v = load i64, ptr %p, align 8
  %shift = zext i32 %bit to i64
  %sh = lshr i64 %v, %shift
  %b = trunc i64 %sh to i1
  %r = zext i1 %b to i32
  ret i32 %r
}
"""


@pytest.fixture(scope="module")
def built(llvm, tmp_path_factory):
    work = tmp_path_factory.mktemp("helper-model")
    hflags, helper = work / "hflags.ll", work / "helper.ll"
    hflags.write_text(FEATURE + """
declare i32 @fp_exception_el(ptr)
define void @arm_rebuild_hflags(ptr %env) {
  %bit = call i32 @arm_feature(ptr %env, i32 3)
  %live = call i32 @fp_exception_el(ptr %env)
  %sum = add i32 %bit, %live
  %p = getelementptr %struct.CPUArchState, ptr %env, i32 0, i32 2
  store i32 %sum, ptr %p
  ret void
}
""")
    helper.write_text(FEATURE + """
define i32 @arm_mmu_idx_el(ptr %env) {
  %v = call i32 @arm_feature(ptr %env, i32 1)
  ret i32 %v
}
define i32 @fp_exception_el(ptr %env) {
  %v = load i32, ptr %env
  %f = call i32 @arm_mmu_idx_el(ptr %env)
  %sum = add i32 %v, %f
  ret i32 %sum
}
""")
    rebuild = model.build_rebuild(llvm, {"hflags": hflags, "helper": helper},
                                  8, model.MODEL_FEATURES, work)
    return work, rebuild


def test_private_rebuild_preserves_live_state_and_requires_admission(llvm, built):
    work, rebuild = built
    alias = model.VARIANT
    assembly = work / "wrapper.S"
    assembly.write_text(f".text\n.globl {alias}\n.type {alias}, @function\n{alias}:\n"
                        f"jmp arm_rebuild_hflags\n.size {alias}, .-{alias}\n"
                        '.section .note.GNU-stack,"",@progbits\n')
    wrapper = work / "raw.o"
    subprocess.run(["cc", "-c", assembly, "-o", wrapper], check=True)
    obj = model.bind_model_object(llvm, "cc", wrapper, rebuild, 8, work)
    main = work / "test.c"
    # The stand-in CPU realization verifies the transmitted contract.
    main.write_text(f"""
#include <assert.h>
#include <stdint.h>
#include <string.h>
struct State {{ uint64_t live, features; unsigned result; }};
static int admitted;
void {model.CONTRACT}(const char *name, uint64_t mask, uint64_t off) {{
    admitted = !strcmp(name, "{model.MODEL_TYPE}") && mask == {model.MODEL_FEATURES}ULL && off == 8;
}}
extern void {alias}(struct State*);
int main(void) {{
    struct State state = {{3, 0, 0xffffffff}};
    assert(admitted);
    {alias}(&state);
    assert(state.result == 4);
    state.live = 98;
    {alias}(&state);
    assert(state.result == 99);
}}
""")
    exe = work / "test"
    subprocess.run(["cc", main, obj, "-o", exe], check=True)
    subprocess.run([exe], check=True)
    exports = subprocess.check_output([llvm / "llvm-nm", "--extern-only", "--defined-only",
                                       "--format=just-symbols", obj], text=True).splitlines()
    assert exports == [alias]


@pytest.mark.parametrize("offset,change", [
    (16, None), (8, "load volatile i64"), (8, "getelementptr i64"),
])
def test_transform_rejects_wrong_field_or_volatile_load(built, tmp_path, offset, change):
    work, _ = built
    ir = FEATURE + "define void @arm_rebuild_hflags(ptr %p) { ret void }\n"
    if change == "load volatile i64":
        ir = ir.replace("load i64", change)
    elif change:
        ir = ir.replace("getelementptr %struct.CPUArchState, ptr %env, i32 0, i32 1",
                        "getelementptr i64, ptr %env, i32 1")
    path = tmp_path / "input.ll"
    path.write_text(ir)
    result = subprocess.run([work / "model-features", "hflags", path, tmp_path / "bad.bc",
                             str(offset), "7"], capture_output=True, text=True)
    assert result.returncode != 0
    assert "configured env->features field" in result.stderr


def test_absent_selected_site_skips_the_model_build(tmp_path):
    manifest = tmp_path / "catalog.json"
    manifest.write_text(json.dumps({"variants": []}))
    result = model.specialize_model(SimpleNamespace(helper_model="cortex-m4"), None, manifest)
    assert result["reason"] == "nzcv_variant_not_selected"


def test_rejects_an_extra_call_to_rebuild(tmp_path):
    alias = model.VARIANT
    assembly = tmp_path / "extra.S"
    assembly.write_text(f".text\n.globl {alias}\n.type {alias},@function\n{alias}:\n"
                        f"call arm_rebuild_hflags\njmp arm_rebuild_hflags\n.size {alias},.-{alias}\n")
    obj = tmp_path / "extra.o"
    subprocess.run(["cc", "-c", assembly, "-o", obj], check=True)
    with pytest.raises(ValueError, match="unique direct tail jump"):
        model._check_tail(obj)


@pytest.mark.parametrize("bad", ("source_sha256", "native_object_sha256", "frontend_sha256"))
def test_provenance_checks_both_model_translation_units(tmp_path, bad):
    receipt = tmp_path / "input.json"
    qemu = tmp_path / "qemu"
    qemu.write_bytes(b"qemu")
    rows = {}
    for kind, (_, filename) in model.MODULES.items():
        src = tmp_path / filename
        src.parent.mkdir(exist_ok=True, parents=True)
        src.write_bytes(kind.encode())
        digest = model.sha(src)
        rows[kind] = {"frontend": filename, "frontend_sha256": digest, "native_object": filename,
                      "native_object_sha256": digest, "source_sha256": digest}
    args = SimpleNamespace(bitcode_provenance=receipt, qemu=qemu)
    for broken in (False, True):
        if broken:
            rows["helper"][bad] = "00" * 32
        receipt.write_text(json.dumps({"qemu_sha256": model.sha(qemu), "arm_model_modules": rows}))
        if broken:
            with pytest.raises(ValueError, match="digest mismatch"):
                model._attested_modules(args, tmp_path, {})
        else:
            assert set(model._attested_modules(args, tmp_path, {})) == {"helper", "hflags"}


def test_rejects_a_frame_observing_rebuild(built, tmp_path):
    work, _ = built
    bad = tmp_path / "frame.ll"
    bad.write_text("declare ptr @llvm.returnaddress(i32 immarg)\n"
                   "define ptr @rebuild() { %v = call ptr @llvm.returnaddress(i32 0)\nret ptr %v }\n")
    result = subprocess.run([work / "model-features", "audit", bad], capture_output=True, text=True)
    assert result.returncode and "observes its host call frame" in result.stderr


def test_tb_getters_keep_live_state_and_fold_only_in_selected_clone(llvm, tmp_path):
    ir = tmp_path / "getter.ll"
    ir.write_text(FEATURE + """
%struct.TCGTBCPUState = type { i64, i32, i32, i64 }
define void @arm_get_tb_cpu_state(ptr sret(%struct.TCGTBCPUState) %result, ptr %env) {
  %f = call i32 @arm_feature(ptr %env, i32 3)
  %pc = load i64, ptr %env
  store i64 %pc, ptr %result
  %ptr = getelementptr %struct.TCGTBCPUState, ptr %result, i32 0, i32 1
  store i32 %f, ptr %ptr
  ret void
}
""")
    bundle, clones = model.build_getters(llvm, "cc", ir, 8, tmp_path)
    assert clones["getter-model"] != clones["getter-live"]
    source = tmp_path / "check.c"
    source.write_text(f"""
#include <stdint.h>
#include <string.h>
#include <assert.h>
typedef struct {{ uint64_t pc; uint32_t flags, cflags; uint64_t cs_base; }} Key;
typedef struct {{ uint64_t pc, features; }} State;
typedef Key (*Getter)(State *);
static Getter live, folded;
void {model.GETTER_REGISTRATION}(const char *type, uint64_t mask, uint64_t offset,
                                 Getter a, Getter b) {{
    assert(!strcmp(type, "{model.MODEL_TYPE}") && mask == {model.MODEL_FEATURES}ULL && offset == 8);
    live = a; folded = b;
}}
int main(void) {{
    State env = {{12, 8}};
    assert(live && folded && live != folded);
    assert(live(&env).pc == 12 && live(&env).flags == 1 && folded(&env).flags == 1);
    env.pc = 40; env.features = 0;
    assert(live(&env).pc == 40 && live(&env).flags == 0);
    assert(folded(&env).pc == 40 && folded(&env).flags == 1);
}}
""")
    exe = tmp_path / "getter-test"
    subprocess.run(["cc", source, bundle, "-o", exe], check=True)
    subprocess.run([exe], check=True)


@pytest.mark.parametrize("signature", ["ptr %result, ptr %env", "ptr sret(i64) %result, ptr %env", ""])
def test_getter_rejects_wrong_return_abi(built, tmp_path, signature):
    work, _ = built
    ir = tmp_path / "wrong.ll"
    ir.write_text(FEATURE + f"define void @arm_get_tb_cpu_state({signature}) {{ ret void }}\n")
    result = subprocess.run([work / "model-features", "getter-model", ir,
                             tmp_path / "bad.bc", "8", "8"], capture_output=True, text=True)
    assert result.returncode and "unexpected ARM TB state getter" in result.stderr


@pytest.mark.parametrize("borrowed", [False, True], ids=["admitted-cpu", "another-cpu"])
def test_folded_debug_feature_must_use_the_incoming_cpu(built, tmp_path, borrowed):
    work, _ = built
    source = tmp_path / "debug.ll"
    state = "%other" if borrowed else "%env"
    source.write_text(FEATURE + f"""
define i1 @arm_singlestep_active(ptr %env) {{
  %other = load ptr, ptr %env
  %v = call i32 @arm_feature(ptr {state}, i32 3)
  %enabled = icmp ne i32 %v, 0
  ret i1 %enabled
}}
""")
    run = subprocess.run([work / "model-features", "debug", source, tmp_path / "debug.bc",
                          "8", hex(model.MODEL_FEATURES)], capture_output=True, text=True)
    if borrowed:
        assert run.returncode and "incoming CPU" in run.stderr
    else:
        assert run.returncode == 0, run.stderr


def test_nvic_callee_retains_the_owning_cpus_feature_field(built, llvm, tmp_path):
    work, _ = built
    source = tmp_path / "nvic.ll"
    source.write_text(FEATURE + """
define i1 @armv7m_nvic_neg_prio_requested(ptr %nvic, i1 %secure) {
  %cpu = load ptr, ptr %nvic
  %bit = call i32 @arm_feature(ptr %cpu, i32 3)
  %set = icmp ne i32 %bit, 0
  ret i1 %set
}
""")
    selected = tmp_path / "nvic.bc"
    subprocess.run([work / "model-features", "nvic", source, selected, "8", "0"], check=True)
    ir = subprocess.check_output([llvm / "opt", "-passes=default<O3>", "-S", selected, "-o", "-"], text=True)
    assert "load ptr" in ir and "load i64" in ir and "ret i1 false" not in ir


def test_linked_model_rejects_call_with_an_unbound_cpu(built, tmp_path):
    work, _ = built
    source = tmp_path / "linked.ll"
    source.write_text("""
define i1 @access_secure_reg(ptr %env) { ret i1 false }
define internal void @intermediate(ptr %env) {
  %key = call i1 @access_secure_reg(ptr %env)
  ret void
}
define void @scopt_model_rebuild_hflags(ptr %env) {
  %other = load ptr, ptr %env
  call void @intermediate(ptr %other)
  ret void
}
""")
    run = subprocess.run([work / "model-features", "audit-callees", source], capture_output=True, text=True)
    assert run.returncode and "different CPU" in run.stderr


def test_runtime_group_requires_all_five_attested_modules(tmp_path):
    firmware = tmp_path / "qemu"
    firmware.write_bytes(b"capture")
    provenance = tmp_path / "input.json"
    provenance.write_text(json.dumps({"qemu_sha256": model.sha(firmware),
                                      "arm_model_modules": {"hflags": {}, "helper": {}}}))
    args = SimpleNamespace(bitcode_provenance=provenance, qemu=firmware)
    with pytest.raises(ValueError, match="missing required arm_model_modules"):
        model._attested_modules(args, tmp_path, {}, required=model.rebuild_modules("all"))


def test_empty_binding_requires_named_model_and_helper():
    from scopt.helper_spec.generate import binding

    row = {"helper": model.M3_REBUILD, "constants": {}, "model": "cortex-m3"}
    assert binding(row, model_enabled=True) == (model.M3_REBUILD, ())
    with pytest.raises(ValueError, match="nonempty constant binding"):
        binding(row)
    for invalid in ({"model": None}, {"model": "cortex-m4"}, {"helper": "helper_other"}):
        with pytest.raises(ValueError, match="nonempty constant binding"):
            binding(row | invalid, model_enabled=True)


def test_model_only_registry_requires_exact_cold_contract(tmp_path):
    from scopt.helper_spec.link_catalog import link_catalog

    root = Path(__file__).resolve().parents[4]
    qemu = Path(os.getenv("SCOPT_QEMU_SRC", root / "third_party/common/qemu"))
    if not (qemu / "scripts/tcg-helper-specialization-registry.py").exists():
        pytest.skip("needs the pinned QEMU registry generator")
    symbol = f"scopt_spec_{model.M3_REBUILD}_model_cortex_m3"
    obj = tmp_path / "variant.o"
    subprocess.run(["cc", "-x", "c", "-c", "-", "-o", obj],
                   input=f"void {symbol}(void *cpu) {{}}", text=True, check=True)
    row = {"helper": model.M3_REBUILD, "symbol": symbol, "object": obj.name,
           "sha256": model.sha(obj), "constants": {}}
    contract = {"model": "cortex-m3", "qom_type": "cortex-m3-arm-cpu",
                "features": "0x140102c2e8", "features_offset": 8, "admission": model.CONTRACT}
    manifest = tmp_path / "variants.json"
    bundle = tmp_path / "catalog.o"
    manifest.write_text(json.dumps({"variants": [row | {"model_features": contract}]}))
    link_catalog(manifest, qemu, bundle, "cc")
    assert model.CONTRACT in subprocess.check_output(["nm", "-u", bundle], text=True).split()
    for mismatch in ({}, contract | {"features": "0x0"}, contract | {"features_offset": 9},
                     contract | {"qom_type": "cortex-m4-arm-cpu"}, contract | {"admission": None}):
        manifest.write_text(json.dumps({"variants": [row | {"model_features": mismatch}]}))
        with pytest.raises(subprocess.CalledProcessError):
            link_catalog(manifest, qemu, bundle, "cc")
