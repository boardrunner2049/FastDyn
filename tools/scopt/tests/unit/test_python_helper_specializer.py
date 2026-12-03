"""Check the offline helper specializer against LLVM's actual IR."""

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scopt.helper_spec import specialize

SCOPT_ROOT = Path(__file__).resolve().parents[2]

IR = """
@state = internal global i32 0
@literal = private unnamed_addr constant [3 x i32] [i32 7, i32 112, i32 11]

define internal i32 @scale(i8 %x) {
  %n = zext i8 %x to i32
  %v = mul i32 %n, 3
  ret i32 %v
}
define fastcc i32 @helper_math(i32 %base, i8 zeroext %factor) {
  %scaled = call i32 @scale(i8 %factor)
  %sum = add i32 %base, %scaled
  ret i32 %sum
}

declare ptr @llvm.returnaddress(i32 immarg)
define dso_local ptr @observe_frame(i32 %unused) {
  %address = call ptr @llvm.returnaddress(i32 0)
  ret ptr %address
}
define ptr @helper_pc(i32 %x) {
  %pc = call ptr @observe_frame(i32 %x)
  ret ptr %pc
}

define dso_local i32 @helper_walk(i32 %x) {
  %done = icmp eq i32 %x, 0
  br i1 %done, label %end, label %recurse
recurse:
  %prev = sub i32 %x, 1
  %result = call i32 @helper_walk(i32 %prev)
  ret i32 %result
end:
  ret i32 0
}

define i32 @helper_store(ptr %p, i32 %x) {
  store volatile i32 %x, ptr @state
  ret i32 %x
}
define i32 @helper_lookup(i64 %index, i32 %offset) {
  %p = getelementptr [3 x i32], ptr @literal, i64 0, i64 %index
  %v = load i32, ptr %p
  %result = add i32 %offset, %v
  ret i32 %result
}
"""


@pytest.fixture(scope="module")
def llvm():
    override = os.environ.get("SCOPT_TEST_LLVM_BIN")
    config = shutil.which("llvm-config-20") or shutil.which("llvm-config")
    if not override and not config:
        pytest.skip("needs LLVM 20 development tools")
    bindir = Path(override) if override else Path(config).resolve().parent
    version = subprocess.check_output([bindir / "llvm-config", "--version"], text=True)
    if version.split(".", 1)[0] != "20":
        pytest.skip(f"needs LLVM 20, found {version.strip()}")
    return bindir


@pytest.fixture(scope="module")
def tool(llvm, tmp_path_factory):
    return specialize.Specializer(llvm, tmp_path_factory.mktemp("llvm-bridge"))


def test_cli_binding_syntax():
    for value in ("8", "0x8", "0b1000", "010"):
        assert specialize.parse_binding(f"1={value}") == (1, 8)
    for text in ("1", "x=8", "1=08", "1=+8", "1=1_0"):
        with pytest.raises(specialize.UnsupportedVariant):
            specialize.parse_binding(text)


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "helpers.ll"
    path.write_text(IR)
    return path


def disassemble(llvm, output):
    return subprocess.check_output([llvm / "llvm-dis", output, "-o", "-"], text=True)


def test_preserves_abi_and_folds_callee_for_each_binding(tool, llvm, source, tmp_path):
    output = tmp_path / "variant.bc"
    for factor in (10, 20):
        symbol = tool.specialize(source, output, "helper_math", [(1, factor), (0, 3)])
        assert symbol == f"scopt_spec_helper_math_a0_i32_3_a1_i8_{factor:x}"
        ir = disassemble(llvm, output)
        assert f"define fastcc i32 @{symbol}(i32 %base, i8 zeroext %factor)" in ir
        assert f"ret i32 {3 + 3 * factor}" in ir
        assert "call i32 @scale" not in ir


@pytest.mark.parametrize(("helper", "call"), [
    ("helper_pc", "call ptr @observe_frame(i32 2)"),
    ("helper_walk", "call i32 @helper_walk(i32 1)"),
])
def test_preserves_generic_call_boundaries(tool, llvm, source, tmp_path, helper, call):
    output = tmp_path / "variant.bc"
    tool.specialize(source, output, helper, [(0, 2)])
    assert call in disassemble(llvm, output)


def test_copies_address_insignificant_private_literal(tool, llvm, source, tmp_path):
    output = tmp_path / "variant.bc"
    tool.specialize(source, output, "helper_lookup", [(1, 4)])
    ir = disassemble(llvm, output)
    assert "@literal = private unnamed_addr constant [3 x i32] [i32 7, i32 112, i32 11]" in ir


@pytest.mark.parametrize(("helper", "bindings", "reason"), [
    ("helper_store", [(1, 4)], "non-exportable reference: state"),
    ("helper_store", [(0, 0)], "scalar integer argument"),
    ("helper_math", [(1, 256)], "scalar integer argument"),
    ("helper_math", [(0, 1), (0, 2)], "duplicate binding"),
    ("helper_math", [(2, 1)], "binding"),
    ("helper_math", [(2**32, 1)], "binding"),
])
def test_rejects_unsupported_candidates(tool, source, tmp_path, helper, bindings, reason):
    output = tmp_path / "variant.bc"
    with pytest.raises(specialize.UnsupportedVariant, match=reason):
        tool.specialize(source, output, helper, bindings)
    assert not output.exists()


def test_cli_distinguishes_unsupported_candidate_from_unreadable_module(llvm, source, tmp_path):
    output = tmp_path / "variant.bc"
    for module, status in [(source, 1), (tmp_path / "missing.bc", 2)]:
        result = subprocess.run(
            [sys.executable, "-m", specialize.__name__, "--llvm-bin", llvm, module, output, "helper_unknown", "0=1"],
            cwd=SCOPT_ROOT, capture_output=True, text=True,
        )
        assert result.returncode == status, result.stderr
        assert result.stderr.strip()
        assert not output.exists()


def test_cli_specializes_hex_binding(llvm, source, tmp_path):
    output = tmp_path / "result.bc"
    symbol = subprocess.check_output([
        sys.executable, "-m", specialize.__name__, "--llvm-bin", llvm, source, output, "helper_math", "1=0x0a", "0=3",
    ], cwd=SCOPT_ROOT, text=True).strip()
    assert symbol == "scopt_spec_helper_math_a0_i32_3_a1_i8_a"
    assert "ret i32 33" in disassemble(llvm, output)


def test_softfloat_copies_only_direct_private_comparison(llvm, tool, tmp_path):
    source = tmp_path / "softfloat.ll"
    output = tmp_path / "compiled.bc"
    common = """
define internal i32 @float32_do_compare(i32 %a, i32 %b) noinline nounwind {
  %value = sub i32 %a, %b
  ret i32 %value
}
define dso_local i32 @float32_compare(i32 %a, i32 %b) {
  %r = call i32 @float32_do_compare(i32 %a, i32 %b)
  ret i32 %r
}
define dso_local i32 @helper_vfp_cmpes(i32 %a, i32 %b) {
  %r = call i32 @float32_compare(i32 %a, i32 %b)
  ret i32 %r
}
"""
    source.write_text(common)
    with pytest.raises(specialize.UnsupportedVariant, match="non-exportable reference"):
        tool.specialize(source, output, "helper_vfp_cmpes", [(1, 0)])
    deep = specialize.Specializer(llvm, tmp_path, softfloat=True)
    deep.specialize(source, output, "helper_vfp_cmpes", [(1, 0)])
    ir = subprocess.check_output([llvm / "llvm-dis", output, "-o", "-"], text=True)
    assert "define internal i32 @float32_do_compare" in ir

    source.write_text(common + "@observable = global ptr @float32_do_compare\n")
    with pytest.raises(specialize.UnsupportedVariant, match="non-exportable reference"):
        deep.specialize(source, output, "helper_vfp_cmpes", [(1, 0)])
    source.write_text("@state = internal global i32 0\n" + common.replace(
        "%value = sub", "store volatile i32 %a, ptr @state\n  %value = sub"))
    with pytest.raises(specialize.UnsupportedVariant, match="state"):
        deep.specialize(source, output, "helper_vfp_cmpes", [(1, 0)])


def test_softfloat_forwarder_must_preserve_all_operands(llvm, tmp_path):
    from scopt.helper_spec.softfloat import _redirect

    source = tmp_path / "forward.ll"
    data = """
define internal fastcc i32 @soft_f32_div(i32 %a, i32 %b, ptr %s) noinline nounwind {
  ret i32 %a
}
define hidden i32 @scopt_soft_f32_div(i32 %a, i32 %b, ptr %s) noinline nounwind section ".scopt_softfloat_forward" {
  %r = tail call fastcc i32 @soft_f32_div(i32 %a, i32 %b, ptr %s)
  ret i32 %r
}
define dso_local i32 @float32_div(i32 %a, i32 %b, ptr %s) nounwind {
  %r = call fastcc i32 @soft_f32_div(i32 %a, i32 %b, ptr %s)
  ret i32 %r
}
"""
    source.write_text(data)
    output = _redirect(llvm, source, tmp_path)
    ir = subprocess.check_output([llvm / "llvm-dis", output, "-o", "-"], text=True)
    assert "call i32 @scopt_soft_f32_div(i32 %a, i32 %b, ptr %s)" in ir
    source.write_text(data.replace("tail call fastcc i32 @soft_f32_div(i32 %a, i32 %b",
                                   "tail call fastcc i32 @soft_f32_div(i32 %b, i32 %a"))
    with pytest.raises(subprocess.CalledProcessError):
        _redirect(llvm, source, tmp_path)
    source.write_text(data.replace("define hidden i32 @scopt_soft_f32_div(i32 %a",
                                   "define hidden i32 @scopt_soft_f32_div(i32 inreg %a"))
    with pytest.raises(subprocess.CalledProcessError):
        _redirect(llvm, source, tmp_path)
