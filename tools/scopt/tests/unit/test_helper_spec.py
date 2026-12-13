from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from scopt.formats.enums import RunInfoFlag
from scopt.helper_spec import CATALOG_SYMBOL, HELPER_SPEC_ENV, check_capture_mode, resolve_helper_spec


@pytest.fixture
def backend(tmp_path):
    cc = shutil.which("cc")
    if not cc:
        pytest.skip("ELF capability fixture needs a C compiler")

    def build(declaration: str) -> Path:
        source = tmp_path / "backend.c"
        binary = tmp_path / "qemu-system-arm"
        source.write_text(f"{declaration}\nint main(void) {{ return 0; }}\n")
        subprocess.run([cc, "-o", str(binary), str(source)], check=True)
        return binary

    return build


def test_default_o4_and_explicit_override_use_the_linked_object(backend):
    binary = backend(f"const unsigned {CATALOG_SYMBOL}[] = {{ 4 }};")
    for mode in (None, True, "on"):
        selected = resolve_helper_spec(mode, is_o4=True, qemu=binary)
        assert selected.env == {HELPER_SPEC_ENV: "on"}
        check_capture_mode(selected, SimpleNamespace(flags=RunInfoFlag.HELPER_SPECIALIZATION))
        with pytest.raises(ValueError, match="translated with it off"):
            check_capture_mode(selected, SimpleNamespace(flags=RunInfoFlag.ICOUNT_ENABLED))
    for mode in (False, "off"):
        selected = resolve_helper_spec(mode, is_o4=True, qemu=binary)
        assert selected.env == {HELPER_SPEC_ENV: "off"}
        with pytest.raises(ValueError, match="translated with it on"):
            check_capture_mode(selected, SimpleNamespace(flags=RunInfoFlag.HELPER_SPECIALIZATION))
    assert not resolve_helper_spec(None, is_o4=False, qemu=binary).enabled


@pytest.mark.parametrize("declaration", ["", f"void {CATALOG_SYMBOL}(void) {{}}",
                                         f"__attribute__((weak)) int {CATALOG_SYMBOL};"])
def test_generic_backend_falls_back_and_explicit_on_is_refused(backend, declaration):
    binary = backend(declaration)
    fallback = resolve_helper_spec(None, is_o4=True, qemu=binary)
    assert fallback.to_json() == {"enabled": False, "reason": "qemu_has_no_linked_helper_catalog"}
    with pytest.raises(ValueError, match="requires a QEMU with the linked"):
        resolve_helper_spec(True, is_o4=True, qemu=binary)


@pytest.mark.parametrize(("additional", "expected"), [
    (["-O4"], "on"),
    (["-O4-emu"], "on"),
    (["-O4", "--no-helper-spec"], "off"),
    (["--helper-spec"], "on"),
])
def test_prepare_passes_selected_mode_to_native_capture(tmp_path, backend, monkeypatch, additional, expected):
    from click.testing import CliRunner

    from scopt.commands.prepare import prepare_cmd
    from scopt.run import prepare as capture

    executable = backend(f"const unsigned {CATALOG_SYMBOL}[] = {{1}};")
    cfg = tmp_path / "run.toml"
    cfg.write_text(f'[Machine]\nsupercache="native.sc"\nsupercache_flat=false\nqemu_path="{executable}"\n')
    out = tmp_path / "capture"
    out.mkdir()
    cache = out / "native.sc"
    monkeypatch.setattr(capture, "create_run_dir", lambda *a, **kw: SimpleNamespace(
        cache=cache, manifest=None, qemu="/unused-explicit-backend"))
    monkeypatch.setattr(capture, "read_sc", lambda path: SimpleNamespace(
        header=SimpleNamespace(record_count=1), valid_slots=[0]))

    def launch(run_dir, *, extra_env, **kw):
        assert extra_env[HELPER_SPEC_ENV] == expected
        cache.write_bytes(b"fixture")
        Path(extra_env["QEMU_SC_CAPTURE"]).write_bytes(b"capture")
        log = out / "qemu.log"
        log.write_text(capture.CAPTURE_BANNER)
        return {"stdout_log": str(log), "exit_code": 0, "timed_out": False,
                "qemu": str(executable), "qemu_sha256": "fixture"}

    monkeypatch.setattr(capture, "launch", launch)
    result = CliRunner().invoke(prepare_cmd, ["-c", str(cfg), "--out", str(out), "--no-oracle", *additional])
    assert result.exit_code == 0, result.output or str(result.exception)

def test_prepare_hardware_target_explains_elf_output_before_capture(tmp_path):
    from click.testing import CliRunner
    from scopt.commands.prepare import prepare_cmd

    config = tmp_path / "firmware.toml"
    config.touch()
    out = tmp_path / "prep"
    result = CliRunner().invoke(prepare_cmd, ["-c", str(config), "--out", str(out), "-O4-hw"])
    assert result.exit_code == 2 and "FirmBOLT" in result.output and "firmware ELF" in result.output
    assert not out.exists()
