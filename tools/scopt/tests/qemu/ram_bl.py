#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the RAM fast path and cold lookup of a scopt-published direct BL on Cortex-M4."""
import argparse
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile
from typing import NamedTuple

from scopt.formats.sc_records import ScRecord, write_sc
from scopt.link import LinkResultV2, UnitLink, lookup_tails
from scopt.ram_bl import chain_ram_public

from multi_bl import captured_fixture, debug_replay, interrupt_state, run, setup_guest


def data_watchpoint(gdb, symbols):
    assert gdb.command('Z3,20005000,4') == 'OK'
    assert gdb.command('M20000000,4:00000000') == 'OK'
    reply = gdb.command('c')
    assert reply.startswith('T05') and 'rwatch:20005000;' in reply, reply
    regs = gdb.regs()
    assert (regs[15], regs[5], regs[7]) == (symbols['source'], 128, 128), regs
    assert gdb.command('z3,20005000,4') == 'OK'


def unguarded_slot(code, start, slot):
    """Walk the published warm transfer, allowing padding and direct jumps."""
    visited = set()
    while start != slot:
        assert 0 <= start < len(code) and start not in visited, (start, slot)
        visited.add(start)
        if code[start] == 0x90:
            start += 1
        else:
            assert code[start] == 0xe9, (start, code[start:start + 10])
            start += 5 + struct.unpack_from('<i', code, start + 1)[0]
    assert code[slot] == 0xe9


class Transfers(NamedTuple):
    source: int
    hot: int
    cold: int
    helper: int
    destination: int
    r6_offset: int


def publish(capture, scm, control, candidate, symbols, elf, executable, packed):
    source, units, binding = captured_fixture(capture, scm, symbols, elf, executable)
    header = binding.source.header
    # Real hot caches select a subset of captured TBs. The sparse control
    # leaves space after the source. The packed control retains all fully
    # described records, including the immediate neighbour of the source.
    # Build both sides from exactly this input. In particular no descriptor
    # without relocation metadata remains in the packed input snapshot.
    if packed:
        retained = [u for u in units if u.meta_status == 'ok' and u.reloc.relocatable]
    else:
        retained = [u for u in units if u.uid in (source.uid, binding.witness)
                    or symbols['target'] in u.vaddrs]
    write_sc(control, header, [(u.record, u.code + u.search) for u in retained])
    if packed:
        source, retained, binding = captured_fixture(control, scm, symbols, elf, executable)
    link = LinkResultV2(ok=True, header=header, units=tuple(
        UnitLink(u.uid, u.slot, u.tb_offset, u.tb_offset, u.record, u.code + u.search)
        for u in retained))
    stats = chain_ram_public(link, binding)
    assert stats['affected'] == [source.uid], stats
    write_sc(candidate, header, [(u.record, u.body) for u in link.units])
    emitted, = (u for u in link.units if u.uid == source.uid)
    rec = ScRecord.from_bytes(emitted.record)
    assert (rec.tb_offset != source.tb_offset) == packed
    code = emitted.body[:rec.tc_size]
    tail, = lookup_tails(source)
    hot = rec.jmp_insn_offset[0] - 1
    unguarded_slot(code, tail.off, hot)
    cold = tail.end - 4  # CALL RAX returns to the original GOTO_PTR address.
    assert code[cold:tail.end] == b'\xff\xd0\xff\xe0'
    base = header.code_address + rec.tc_offset
    dest, = (u for u in retained if symbols['target'] in u.vaddrs and u.icount == 2
             and (u.key.cflags, u.key.flags, u.key.cs_base)
             == (source.key.cflags, source.key.flags, source.key.cs_base))
    return Transfers(base, base + hot, base + cold, tail.func, header.code_address + dest.tc_offset,
                     binding.lookup.layout.field('regs[6]').off)


def check_transfers(command, env, root, transfers, fresh):
    _, hot, cold, helper, destination, r6_offset = transfers
    # Count actual paths with host hardware breakpoints. The unopened ROM page
    # forces a returning TLB miss after 128 RAM reads have warmed the chain.
    script = root / 'transfers.gdb'
    script.write_text(f'''set pagination off
set confirm off
set print thread-events off
set disable-randomization on
break main
run
set $warm_hits = 0
set $cold_rom = 0
set $bad = 0
hbreak *{hot:#x}
commands
silent
if {hot} + 5 + *(int *)({hot} + 1) == {destination}
set $warm_hits = $warm_hits + 1
end
continue
end
hbreak *{cold:#x}
commands
silent
if $rax != {helper}
set $bad = $bad + 1
end
if *(unsigned int *)((char *)$rbp + {r6_offset}) == {fresh:#x}
set $cold_rom = $cold_rom + 1
end
continue
end
continue
printf "RAM_BL_TRANSFERS %u %u %u\\n", $warm_hits, $cold_rom, $bad
''')
    # setup_guest uses setarch -R; GDB sets the same personality for its child.
    cmd = ['gdb', '-q', '-nx', '-batch', '-x', script, '--args', *command[3:]]
    result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=40)
    log = result.stdout + result.stderr
    match = re.search(r'RAM_BL_TRANSFERS (\d+) (\d+) (\d+)', log)
    assert result.returncode == 0 and match and 'scopt-multi-bl-pass' in log, log
    warm, cold_rom, bad = map(int, match.groups())
    assert warm > 1 and cold_rom == 1 and bad == 0, (warm, cold_rom, bad, log)
    return warm, cold_rom


def exercise(root, capture, scm, command, env, symbols, elf, exe, packed):
    root.mkdir()
    control, candidate = root / 'control.sc', root / 'candidate.sc'
    transfers = publish(capture, scm, control, candidate, symbols, elf, exe, packed)
    irqs = []
    for name, cache in [('control', control), ('candidate', candidate)]:
        trace, stats = root / f'{name}.trace', root / f'{name}.json'
        run(command(cache) + ['-d', 'exec,cpu', '-D', trace], env | {'QEMU_SC_RESTORE_STATS': str(stats)})
        log = trace.read_text()
        irqs.append(interrupt_state(log, symbols['memfault']))
        if cache == candidate:
            assert json.loads(stats.read_bytes())['direct_bl_links_installed'] > 0
            assert f'Linking TBs {transfers.source:#x} index 0 -> {transfers.destination:#x}' in log
    assert irqs[0] == irqs[1] and irqs[0][0] >= 2, irqs
    warm, slow = check_transfers(command(candidate), env, root, transfers, symbols['rom_word'])
    debug_replay(command(candidate), env, root, lambda gdb: data_watchpoint(gdb, symbols))
    print(f'{root.name}: {warm} patched RAM-path exits, {slow} returning cold ROM lookup, CPUID MMIO read, '
          f'MPU data denial, guest read watchpoint, {irqs[0][0]} SysTick interrupts '
          f'(stacked-PC checksum {irqs[0][1]:08x})')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('qemu', type=Path)
    exe = parser.parse_args().qemu.resolve(strict=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        elf, symbols, command, env = setup_guest(root, Path(__file__).with_suffix('.S'), exe)
        capture, scm = root / 'capture.sc', root / 'capture.scm'
        run(command(capture), env | {'QEMU_SC_CAPTURE': str(scm)})
        for name, packed in [('in-place', False), ('relocated', True)]:
            exercise(root / name, capture, scm, command, env, symbols, elf, exe, packed)


if __name__ == '__main__':
    main()
