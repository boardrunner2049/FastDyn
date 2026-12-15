import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from click.testing import CliRunner
import pytest

from scopt.cli import load_commands
from scopt.helper_spec import prepare as catalog


def test_helper_catalog_cli(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CC", "test-cc")
    configurations = []
    monkeypatch.setattr(catalog, "prepare", configurations.append)
    args = ["helper-catalog", "--qemu", "qemu", "--llvm-bin", "llvm", "--output", "catalog",
            "--training", "copter", "copter.json", "--training", "rtos", "rtos.json"]
    runner = CliRunner()

    result = runner.invoke(load_commands(), args + ["--qemu-build", "build", "--bitcode", "module.bc"])
    assert result.exit_code == 2
    assert "exactly one of --qemu-build and --bitcode" in result.output
    result = runner.invoke(load_commands(), args + ["--bitcode", "module.bc"])
    assert result.exit_code == 2
    assert "--bitcode-provenance" in result.output
    assert not configurations

    result = runner.invoke(load_commands(), args + ["--qemu-build", "build", "--clang-arg=-m64", "--limit", "2"])
    assert result.exit_code == 0, result.output
    assert configurations == [catalog.CatalogOptions(
        training=((tmp_path / "copter", tmp_path / "copter.json"), (tmp_path / "rtos", tmp_path / "rtos.json")),
        qemu=tmp_path / "qemu", llvm_bin=tmp_path / "llvm", output=tmp_path / "catalog",
        qemu_build=tmp_path / "build", clang_arg=("-m64",), limit=2, cc="test-cc",
    )]


def test_source_checkout_launcher_outside_repository(tmp_path):
    script = Path(__file__).resolve().parents[2] / "scripts/prepare_helper_catalog.py"
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    result = subprocess.run([sys.executable, script, "-h"], cwd=tmp_path, env=env,
                            text=True, capture_output=True, check=True)
    assert "--training SNAPSHOT PROFILE" in result.stdout
    assert "--bitcode-provenance" in result.stdout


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
    opts = catalog.CatalogOptions(qemu_build=tmp_path, qemu=tmp_path / "qemu-system-test",
                                  llvm_bin=llvm, output=work, training=())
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


def test_passive_objects_follow_emulator_code_and_precede_libraries(tmp_path, monkeypatch):
    from scopt.helper_spec.link_catalog import link_executable

    row = {"output": "qemu-system-arm", "directory": str(tmp_path),
           "command": "cc -o qemu-system-arm cpu-exec.o main.o -Wl,--start-group libqemu.a -Wl,--end-group"}
    hflags = "../target/arm/tcg/hflags.c"
    (tmp_path / "compile_commands.json").write_text(json.dumps([{
        "file": hflags, "directory": str(tmp_path),
        "arguments": ["cc", "-DCONFIG_SOFTMMU", "-c", hflags, "-o", "hflags.o"],
    }]))
    bundle = tmp_path / "helper-catalog.o"
    bundle.touch()
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: json.dumps([row]).encode())
    commands = []

    def record(command, **kwargs):
        commands.append(command)
        Path(command[command.index("-o") + 1]).touch()

    monkeypatch.setattr(subprocess, "run", record)
    assert link_executable(tmp_path, bundle).is_file()
    link = commands[-1]
    objects = link[link.index("main.o") + 1:link.index("-Wl,--start-group")]
    assert [Path(obj).name for obj in objects] == ["arm_lookup.o", "arm_apsr.o", "helper-catalog.o"]
    assert link.index("cpu-exec.o") < link.index("main.o")


@pytest.mark.parametrize("linker", [None, "gold"], ids=["default", "gold"])
def test_catalog_and_functions_survive_final_section_gc(tmp_path, linker):
    import hashlib
    from elftools.elf.elffile import ELFFile
    from scopt.helper_spec import resolve_helper_spec
    from scopt.helper_spec.link_catalog import SECTION, link_catalog

    cc = "cc"
    if linker:
        if not shutil.which(f"ld.{linker}"):
            pytest.skip(f"{linker} is unavailable")
        driver = tmp_path / "link-driver"
        driver.write_text(f'#!/bin/sh\nexec cc -fuse-ld={linker} "$@"\n')
        driver.chmod(0o755)
        cc = str(driver)
    symbol = "scopt_spec_helper_example_a1_i32_2"
    source = tmp_path / "helpers.c"
    source.write_text(f"int {symbol}(int x) {{ return x + 2; }}\n"
                      "int unused_function(int x) { return x - 1; }\n")
    obj = source.with_suffix(".o")
    subprocess.run(["cc", "-fPIC", "-ffunction-sections", "-c", source, "-o", obj], check=True)
    row = {"symbol": symbol, "helper": "helper_example", "constants": {"1": 2}}
    sites = ['a "quoted" site\\with spaces']
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"selected_sites": sites, "variants": [
        dict(row, object=obj.name, sha256=hashlib.sha256(obj.read_bytes()).hexdigest())
    ]}))
    bundle = tmp_path / "catalog.o"
    link_catalog(manifest, None, bundle, cc)
    main = tmp_path / "main.c"
    main.write_text("int main(void) { return 0; }\n")

    linked = tmp_path / "linked"
    subprocess.run([cc, "-fPIE", "-pie", "-Wl,--gc-sections", main, bundle, "-o", linked],
                   check=True)
    assert resolve_helper_spec(True, is_o4=True, qemu=linked).enabled
    with linked.open("rb") as stream:
        elf = ELFFile(stream)
        section = elf.get_section_by_name(SECTION)
        assert json.loads(section.data().rstrip(b"\0")) == {
            "version": 1, "variants": [row], "selected_sites": sites,
        }
        symtab = elf.get_section_by_name(".symtab")
        entry, = symtab.get_symbol_by_name(symbol)
        assert elf.get_section(entry["st_shndx"])["sh_flags"] & 4  # SHF_EXECINSTR
        assert not symtab.get_symbol_by_name("unused_function")
