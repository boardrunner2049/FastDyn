import pytest

from scopt.formats.sealed_firmware import parse_trace, range_argument


def test_parse_complete_sealed_trace() -> None:
    trace = "\n".join((
        "scopt-sealed-coverage-v1 110 800400 ff000000",
        "range 100 104",
        "tb 100 a00 ffffffffffffffff 110 800400 ff000000 2 1",
        "tb 102 a02 ffffffffffffffff 110 800400 ff000000 2 1",
        "end",
    ))
    parsed = parse_trace(trace)
    assert parsed["ranges"] == ((0x100, 0x104),)
    assert len(parsed["rows"]) == 2
    assert range_argument(parsed["ranges"]) == "100-104"


@pytest.mark.parametrize("mutation", ("missing", "duplicate", "context", "multi"))
def test_parse_rejects_incomplete_or_inconsistent_trace(mutation: str) -> None:
    rows = [
        "tb 100 a00 ffffffffffffffff 110 800400 ff000000 2 1",
        "tb 102 a02 ffffffffffffffff 110 800400 ff000000 2 1",
    ]
    if mutation == "missing":
        rows.pop()
    elif mutation == "duplicate":
        rows[1] = rows[0]
    elif mutation == "context":
        rows[1] = rows[1].replace("800400", "800401")
    else:
        rows[1] = rows[1][:-1] + "2"
    trace = "\n".join(("scopt-sealed-coverage-v1 110 800400 ff000000",
                        "range 100 104", *rows, "end"))
    with pytest.raises(ValueError):
        parse_trace(trace)


def _arm_elf(tmp_path, code, mem_size):
    import struct

    ident = b'\x7fELF' + bytes((1, 1, 1)) + bytes(9)
    header = struct.pack('<16sHHIIIIIHHHHHH', ident, 2, 40, 1, 0x1001,
                         52, 0, 0, 52, 32, 1, 40, 0, 0)
    phdr = struct.pack('<8I', 1, 84, 0x1000, 0x1000, len(code), mem_size, 5, 2)
    elf = tmp_path / 'firmware.elf'
    elf.write_bytes(header + phdr + code)
    return elf


def test_last_executable_halfword_can_end_in_elf_zero_fill(tmp_path):
    from scopt.formats.sealed_firmware import executable_ranges

    assert executable_ranges(_arm_elf(tmp_path, bytes(3), 4)) == ((0x1000, 0x1004),)
    with pytest.raises(ValueError, match='halfword aligned'):
        executable_ranges(_arm_elf(tmp_path, bytes(3), 3))


def test_it_coverage_advances_past_wide_instruction(tmp_path):
    from scopt.formats.sealed_firmware import _it_entries

    code = bytes.fromhex('14bf 00f0 00f8 0123 7047')
    assert _it_entries(_arm_elf(tmp_path, code, len(code))) == {(0x1002, 0x14), (0x1006, 8)}


@pytest.mark.parametrize('icount', (False, True))
def test_prepare_records_the_actual_cache_and_runtime(tmp_path, monkeypatch, icount):
    import json
    import runpy
    import subprocess
    import sys
    from pathlib import Path
    from scopt.formats import sealed_firmware as sealed

    script = Path(__file__).resolve().parents[2] / 'scripts' / 'prepare_sealed_firmware.py'
    out = tmp_path / 'capture'
    cache = out / 'cache' / 'custom.sc'
    config = tmp_path / 'machine.toml'
    config.write_text('[[CPU.cpu0]]\nbinary="program.elf"\ncpu="cortex-m4"\n')
    chosen = {}
    monkeypatch.setattr(sealed, 'executable_ranges', lambda _: ((0x1000, 0x1004),))

    def launch(command, *, env, check):
        assert check and '--no-oracle' in command
        chosen.update(env)
        (out / 'prep.json').write_text(json.dumps({'sc': str(cache)}))

    def verify(elf, trace, actual_cache, qemu):
        assert actual_cache == cache
        return {'context': {'flags': 16, 'cs_base': 0x800400},
                'contract': {'sealed_runtime': 'icount' if icount else 'legacy'}}

    monkeypatch.setattr(subprocess, 'run', launch)
    monkeypatch.setattr(sealed, 'verify', verify)
    options = ['--icount', '--canonical-context', '0x10:0x800400'] if icount else ['--trust-user-no-recovery']
    monkeypatch.setattr(sys, 'argv', [str(script), '--qemu', 'qemu', '--config', str(config),
                                     '--out', str(out), '--input', 'seed', *options])
    runpy.run_path(str(script), run_name='__main__')
    assert chosen['QEMU_SCOPT_SEALED_RANGES'] == '1000-1004'
    for option in ('QEMU_SCOPT_SEALED_THUMB_IT', 'QEMU_SCOPT_SEALED_CONTEXT_PAGES'):
        assert (chosen.get(option) == '1') == icount
    assert chosen.get('QEMU_SCOPT_SEALED_CONTEXT') == ('10:800400' if icount else None)
    receipt = json.loads((out / 'sealed-firmware.json').read_text())
    assert receipt['commands']['replay_env']['QEMU_SC_SEALED'] == ('icount' if icount else '1')


@pytest.mark.parametrize('value', ('1:2:3', 'nothex:0', '100000000:0', '0:-1'))
def test_prepare_rejects_invalid_canonical_context(value):
    import argparse
    import runpy
    from pathlib import Path

    script = Path(__file__).resolve().parents[2] / 'scripts' / 'prepare_sealed_firmware.py'
    parse = runpy.run_path(str(script))['canonical_context']
    with pytest.raises(argparse.ArgumentTypeError):
        parse(value)


@pytest.mark.parametrize('case', ('complete', 'missing_conditional', 'missing_handler', 'duplicate_scope'))
def test_verify_icount_supplemental_coverage(tmp_path, monkeypatch, case):
    from types import SimpleNamespace
    from scopt.formats import sealed_firmware as sealed

    elf = _arm_elf(tmp_path, bytes.fromhex('14bf 0123 0223'), 6)
    cache = tmp_path / 'sample.sc'
    cache.touch()
    trace = tmp_path / 'coverage.trace'
    mode, handler, cflags = 0x800400, 0x800409, 0xff002000
    pcs = (0x1000, 0x1002, 0x1004)
    lines = ['scopt-sealed-coverage-v1 10 800400 ff002000', 'context-pages', 'thumb-it', 'range 1000 1006']
    records = []
    states = {pcs[0]: (0,), pcs[1]: (0, 0x14), pcs[2]: (0, 8)}
    for pc in pcs:
        lines.append(f'tb {pc:x} {pc + 0x2000:x} ffffffffffffffff 10 800400 ff002000 2 1')
        for base in (mode, handler):
            for it in states[pc]:
                if case == 'missing_conditional' and pc == pcs[2] and base == mode and it == 8:
                    continue
                if case == 'missing_handler' and pc == pcs[1] and base == handler and it == 0:
                    continue
                records.append(SimpleNamespace(pc=pc, flags=0x10, page_addr0=pc + 0x2000,
                               page_addr1=(1 << 64) - 1, cs_base=base | (it << 24),
                               cflags=cflags, guest_size=2, icount=1))
    trace.write_text('\n'.join(lines + ['end']) + '\n')
    pages = tmp_path / 'coverage.trace.pages'
    pages.write_text('1000 1006 10 800409 ff002000\n' * (2 if case == 'duplicate_scope' else 1))
    monkeypatch.setattr(sealed, 'read_sc', lambda *_a, **_k: SimpleNamespace(records=records))
    if case == 'complete':
        contract = sealed.verify(elf, trace, cache, elf)
        assert contract['contract']['fault_recovery']
        assert contract['coverage']['verified_it_entries'] == 2
        assert contract['coverage']['verified_context_page_entries'] == 5
        assert 'context_pages' in contract['identities']
    else:
        with pytest.raises(ValueError, match='IT singleton|context page'):
            sealed.verify(elf, trace, cache, elf)
