import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/prepare_helper_catalog.py"
spec = importlib.util.spec_from_file_location("prepare_helper_catalog", SCRIPT)
catalog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(catalog)


@pytest.mark.parametrize("native_kind", ["clang", "gcc"])
def test_discovers_only_linked_tus_and_resolves_direct_callee(tmp_path, native_kind):
    bindir = os.environ.get("SCOPT_TEST_LLVM_BIN")
    config = shutil.which("llvm-config")
    if not bindir and not config:
        pytest.skip("needs LLVM tools including opt and clang")
    llvm = Path(bindir or config).resolve()
    if not bindir:
        llvm = llvm.parent
    if not all((llvm / tool).is_file() for tool in ("opt", "clang", "llvm-link", "llvm-nm")):
        pytest.skip("needs LLVM tools including opt and clang")
    native = str(llvm / "clang") if native_kind == "clang" else shutil.which("gcc")
    if native is None:
        pytest.skip("GCC is unavailable")
    sources = {
        "root": "extern int selected(int); int helper_example(int x) { return selected(x) + 1; }",
        "dep": "int selected(int x) { return x * 3; }",
        "entry": "extern int helper_example(int); int main(void) { return helper_example(2); }",
        "unlinked": "int helper_example(int x) { return 0; }",
    }
    rows = []
    for name, contents in sources.items():
        (tmp_path / f"{name}.c").write_text(contents)
        rows.append({"file": f"{name}.c", "directory": str(tmp_path), "output": f"{name}.o",
                     "arguments": [native, "-O2", "-c", f"{name}.c", "-o", f"{name}.o"]})
    (tmp_path / "compile_commands.json").write_text(json.dumps(rows))
    (tmp_path / "build.ninja").write_text(
        f"rule cc\n  command = {native} -O2 -c $in -o $out\n"
        "rule archive\n  command = ar rcs $out $in\n"
        f"rule link\n  command = {native} -o $out $in\n" +
        "".join(f"build {name}.o: cc {name}.c\n" for name in sources) +
        "build libdep.a: archive dep.o\nbuild qemu-system-test: link entry.o root.o libdep.a\n")
    subprocess.run(["ninja", "qemu-system-test"], cwd=tmp_path, check=True)
    work = tmp_path / "catalog"
    work.mkdir()
    opts = SimpleNamespace(qemu_build=tmp_path, qemu=tmp_path / "qemu-system-test",
                           target=None, llvm_bin=llvm, callee_depth=1, clang_arg=[])
    receipt = {}
    bitcode = catalog.build_bitcode(opts, {"helper_example"}, work, receipt)
    names = catalog.output([llvm / "llvm-nm", "-g", "--defined-only", bitcode])
    assert " T helper_example" in names and " T selected" in names
    assert set(Path(p).name for p in receipt["discovery"]["modules"]) == {"root.o", "dep.o"}
    row = receipt["discovery"]["modules"][str(tmp_path / "root.o")]
    assert "clang" in row["sidecar_compiler"].lower()
    assert native_kind in row["compiler"].lower()
    native_macros = catalog.compiler_macros(native, ["-O2"], tmp_path)
    flags = [f for f in row["sidecar_argv"][1:] if f.startswith(("-f", "-D", "-U", "--target", "-O"))]
    sidecar_macros = catalog.compiler_macros(llvm / "clang", flags, tmp_path)
    for macro in ("__CET__", "_FORTIFY_SOURCE", "__SIZEOF_POINTER__"):
        assert native_macros.get(macro) == sidecar_macros.get(macro)
    # GCC and Clang assign different numeric values to the same canary-mode macro.
    for macro in ("__SSP__", "__SSP_STRONG__", "__SSP_ALL__"):
        assert (macro in native_macros) == (macro in sidecar_macros)
    assert catalog.stack_clash_enabled(llvm / "clang", flags, tmp_path, True) == row["host_configuration"]["native_stack_clash"]
    with pytest.raises(ValueError, match="ABI disagree"):
        catalog.sidecar_options(native, llvm / "clang", ["-O2"], tmp_path, ["-m32"])

    (tmp_path / "dep.c").write_text("int selected(int x) { return 5; }")
    with pytest.raises(ValueError, match="stale"):
        catalog.build_bitcode(opts, {"helper_example"}, work, {})
