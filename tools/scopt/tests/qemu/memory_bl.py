#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise a shared TB exit after two returning Cortex-M4 memory helpers."""
import argparse
from dataclasses import replace
from pathlib import Path
import re
import subprocess
import tempfile

from scopt.formats.enums import SiteKind
from scopt.formats.sc_records import ScRecord, read_sc, write_sc
from scopt.link import B3Plan, LinkResultV2, UnitLink, lookup_tails
from scopt.memory_bl import (_bind_memory_layout, _refusal, chain_branch_public, chain_conditional_public,
                             chain_fallthrough_public, chain_fp_public, chain_memory_public, chain_spill_public)
from scopt.memory_bl_contract import reviewed_elf_helpers, reviewed_fp_helpers
from scopt.memory_specialization import specialize_cache
from scopt.multi_bl import _guest_transfer

from multi_bl import captured_fixture, debug_replay, interrupt_state, run, setup_guest
from ram_bl import unguarded_slot


def check_conditional_refusals(source, binding, tail):
    guest = _guest_transfer(source, binding.image, binding.source.header.target_page_bits,
                            single=False, kind='conditional')
    assert guest is not None
    def problem(unit):
        return _refusal(unit, tail, binding, guest, link_register=False, conditional=True)
    assert problem(source) is None
    record = ScRecord.from_bytes(source.record)
    field, reset = record.jmp_insn_offset[1], record.jmp_reset_offset[1]
    false_reset = record.replace(jmp_reset_offset=(record.jmp_reset_offset[0], reset + 1))
    assert problem(replace(source, record=false_reset.to_bytes(fix_checksum=True))) == 'unproved_alternate_exit'
    split, = (s for s in source.sites if s.kind == SiteKind.LABEL_JCC and s.insn_idx == guest.index)
    for offset in (split.field_off, field, reset + 3, source.body_end - 21, source.body_end - 16):
        code = bytearray(source.code)
        code[offset] ^= 1
        assert problem(replace(source, code=bytes(code))) == 'unproved_alternate_exit'
    stripped = tuple(s for s in source.sites if s is not split)
    assert problem(replace(source, sites=stripped)) == 'unproved_alternate_exit'


def check_fp_refusals(source, binding, tail, *, spills=False):
    from scopt.decode.x86 import decoder
    from scopt.fp_bl import _status_register

    guest = _guest_transfer(source, binding.image, binding.source.header.target_page_bits,
                            single=False, kind='fp_call')
    assert guest is not None

    def problem(unit, environment=binding):
        return _refusal(unit, tail, environment, guest, fp=True, spills=spills)

    if spills:
        assert _refusal(source, tail, binding, guest, fp=True) == 'unproved_native_effect'
        ops = tuple(decoder().disasm(source.code[:source.body_end], 0))
        stack = [(op.mnemonic, op.op_str) for op in ops if '[rsp' in op.op_str]
        assert stack == [('mov', 'dword ptr [rsp + 0x80], eax'), ('mov', 'ebx, dword ptr [rsp + 0x80]')]
    assert problem(source) is None
    assert problem(source, replace(binding, fp_helpers={})) == 'unproved_fp_helper'
    calls = [s for s in source.sites if s.kind == SiteKind.HELPER_CALL and s.value in binding.fp_helpers]
    assert len(calls) == 4
    site = calls[0]
    wrong_owner = tuple(replace(s, insn_idx=guest.index) if s == site else s for s in source.sites)
    assert problem(replace(source, sites=wrong_owner)) == 'unproved_fp_helper'
    for change in (dict(module='other'), dict(symbol='other'), dict(func=site.value + 1)):
        helpers = tuple(replace(h, **change) if h.id == site.aux else h for h in source.bindings.helpers)
        assert problem(replace(source, bindings=replace(source.bindings, helpers=helpers))) == 'unproved_fp_helper'
    # Same helper and same pooled address, but the status pointer now names
    # the wrong CPU field. Other instructions and displacement width stay valid.
    ops = list(decoder().disasm(source.code[:site.insn_off], 0))
    register = _status_register(binding.fp_helpers[site.value])
    lea = next(op for op in reversed(ops) if op.mnemonic == 'lea' and op.operands[0].reg == register)
    changed = bytearray(source.code)
    changed[lea.address + lea.disp_offset] ^= 4
    assert problem(replace(source, code=bytes(changed))) == 'unproved_fp_helper'
    changed = bytearray(source.code)
    changed[site.field_off] ^= 8
    assert problem(replace(source, code=bytes(changed))) == 'unproved_fp_helper'


def publish(capture, scm, control, candidate, syms, elf, exe, *, transfer="call", preserve_layout=False):
    conditional = transfer == 'conditional'
    counts = {'conditional': 5, 'fp': 8, 'fp-convert': 8, 'fp-specialized': 9, 'fp-spills': 10}
    source, units, multi = captured_fixture(capture, scm, syms, elf, exe,
                                            source_icount=11 if preserve_layout else counts.get(transfer, 4))
    # setup_guest owns the launch: a literal Cortex-M4 machine with no plugin.
    # Its ELF and CPU layout still go through the production build binding.
    fp = reviewed_fp_helpers(exe, multi.lookup) if transfer.startswith('fp') else None
    specialization = specialize_cache(multi.source, multi.lookup.cpu_model, multi.lookup.layout)
    binding = _bind_memory_layout(multi, exe, reviewed_elf_helpers(exe, multi.lookup), fp_helpers=fp,
                                  specialization=specialization)
    fp_entry = None
    if transfer == 'fp-specialized':
        variant = 'scopt_spec_helper_vfp_divs_a0_i32_3f800000'
        entry, = (h.func for h in source.bindings.helpers if h.symbol == variant and fp.get(h.func) == variant)
        call, = (s.insn_off for s in source.sites if s.kind == SiteKind.HELPER_CALL and s.value == entry)
        fp_entry = entry, call + 6  # Return PC of the captured indirect CALL through its RIP-relative pool.
    binding = replace(binding, preserve_layout=preserve_layout, chain_spills=transfer == 'fp-spills')
    header = binding.source.header
    destinations = {syms['target']}
    if conditional:
        destinations.add(syms['alternate'])
    retained = [u for u in units if u.uid in (source.uid, binding.witness) or destinations.intersection(u.vaddrs)]
    if preserve_layout:
        neighbor = min((u for u in units if u.tb_offset > source.tb_offset), key=lambda u: u.tb_offset)
        if neighbor not in retained:
            retained.append(neighbor)
        retained.sort(key=lambda u: u.slot)
    write_sc(control, header, [(u.record, u.code + u.search) for u in retained])
    link = LinkResultV2(ok=True, header=header, units=tuple(
        UnitLink(u.uid, u.slot, u.tb_offset, u.tb_offset, u.record, u.code + u.search) for u in retained))
    passes = {"call": chain_memory_public, "branch": chain_branch_public,
              "fallthrough": chain_fallthrough_public, "conditional": chain_conditional_public, "fp": chain_fp_public,
              "fp-convert": chain_fp_public, "fp-specialized": chain_fp_public, "fp-spills": chain_spill_public}
    stats = passes[transfer](link, binding)
    assert stats['affected'] == [source.uid], stats
    write_sc(candidate, header, [(u.record, u.body) for u in link.units])
    emitted, = (u for u in link.units if u.uid == source.uid)
    rec = ScRecord.from_bytes(emitted.record)
    tail, = lookup_tails(source)
    if preserve_layout:
        assert rec.tc_offset == source.tc_offset and stats['preserved_layouts'] == {'shared_icount_exit': 1}, stats
        assert rec.end_offset <= neighbor.tb_offset and not stats['relocated_public_sites']
        from scopt.canon import sha256_id
        from scopt.validate import package_b3

        packaged = package_b3(binding.source, B3Plan(force_semantic_table=True), candidate.parent / 'publication',
                              candidate_id=sha256_id(b'packed memory BL fixture'), memory_bl=binding)
        assert packaged.status == 'published', packaged.reason
        receipt = packaged.chain_memory_bl
        assert source.uid in receipt['affected'] and receipt['stats']['preserve_memory_bl_layout']
        assert receipt['stats']['preserved_layouts']['shared_icount_exit'] >= 1
        committed = read_sc(Path(packaged.artifact_dir) / 'cache.sc', strict=True)
        slot = committed.unit_ids().index(source.uid)
        assert committed.records[slot] == rec and committed.bodies[slot] == emitted.body
    if conditional or fp:
        if conditional:
            check_conditional_refusals(source, binding, tail)
        else:
            check_fp_refusals(source, binding, tail, spills=transfer == 'fp-spills')
            if fp_entry:
                missing = {address: name for address, name in fp.items() if address != fp_entry[0]}
                guest = _guest_transfer(source, binding.image, header.target_page_bits, single=False, kind='fp_call')
                assert _refusal(source, tail, replace(binding, fp_helpers=missing), guest, fp=True) == 'unproved_fp_helper'
        from scopt.canon import sha256_id
        from scopt.validate import package_b3

        selected = replace(binding, chain_calls=False, chain_conditional_branches=conditional)
        package = package_b3(binding.source, B3Plan(force_semantic_table=True), candidate.parent / 'publication',
                             candidate_id=sha256_id(transfer.encode()), memory_bl=selected)
        assert package.status == 'published', package.reason
        receipt = package.chain_conditional_b if conditional else package.chain_fp_bl
        if transfer == 'fp-spills':
            assert source.uid not in package.chain_fp_bl['affected']
            receipt = package.chain_spill_bl
        assert source.uid in receipt['affected']
        assert package.chain_memory_bl is None and package.chain_direct_b is None and package.chain_page_fallthrough is None
        artifact = read_sc(Path(package.artifact_dir) / 'cache.sc', strict=True)
        row = artifact.unit_ids().index(source.uid)
        restored = artifact.records[row]
        assert restored.checksum_ok and restored.jmp_insn_offset[0] != 0xffff
        assert (restored.jmp_insn_offset[1] != 0xffff) == conditional
    code = emitted.body[:rec.tc_size]
    hot = rec.jmp_insn_offset[0] - 1
    unguarded_slot(code, tail.off, hot)
    base = header.code_address + rec.tc_offset
    slow = [base + s.insn_off for s in source.sites if s.kind == SiteKind.LDST_RET_JMP]
    assert len(slow) == (3 if transfer == 'fp-spills' else 2)
    dest, = (u for u in retained if syms['target'] in u.vaddrs and u.icount == 2
             and (u.key.cflags, u.key.flags, u.key.cs_base)
             == (source.key.cflags, source.key.flags, source.key.cs_base))
    other = None
    if conditional:
        original = ScRecord.from_bytes(source.record)
        field = rec.jmp_insn_offset[1]
        assert (field, rec.jmp_reset_offset[1]) == (original.jmp_insn_offset[1], original.jmp_reset_offset[1])
        alternate, = (u for u in retained if syms['alternate'] in u.vaddrs and u.icount == 5 and
                       (u.key.cflags, u.key.flags, u.key.cs_base) ==
                       (source.key.cflags, source.key.flags, source.key.cs_base))
        other = base + field - 1, header.code_address + alternate.tc_offset
    compact = None
    if preserve_layout:
        reset = rec.jmp_reset_offset[0]
        common = reset + 15 + int.from_bytes(code[reset + 11:reset + 15], 'little', signed=True)
        assert code[common+7:common+12] == bytes.fromhex('7d020c03e9')
        compact = base + common + 11, header.code_address + source.tb_offset
    return (base + hot, *slow[:2], header.code_address + dest.tc_offset, binding.lookup.layout.field('regs[6]').off,
            other, compact, (fp_entry[0], base + fp_entry[1]) if fp_entry else None)


def check_paths(cmd, env, root, transfers):
    hot, load_return, store_return, dest, r6off, other, compact, fp_entry = transfers
    armed = f'{hot} + 5 + *(int *)({hot} + 1) == {dest}'
    code = ['set pagination off', 'set confirm off', 'set print thread-events off',
            'set disable-randomization on', 'break main', 'run', 'set $warm = 0', 'set $dual = 0',
            'set $reads = 0', 'set $writes = 0', 'set $resets = 0', 'set $alternate = 0']
    if compact:
        end, descriptor = compact
        code += ['set $expired = 0', 'set $ordinary = 0', f'hbreak *{end:#x}', 'commands', 'silent',
                 f'if $rax == {descriptor + 3}', 'set $expired = $expired+1', 'else',
                 f'if $rax != {descriptor}', 'quit 5', 'end', 'set $ordinary = $ordinary+1',
                 'end', 'continue', 'end']
    if fp_entry:
        function, return_pc = fp_entry
        code += ['set $specialized = 0', f'hbreak *{function:#x}', 'commands', 'silent',
                 f'if *(unsigned long *)$rsp == {return_pc} && ({armed})', 'set $specialized = $specialized+1',
                 'end', 'continue', 'end']
    if other:
        jump, expected = other
        code += [f'hbreak *{jump:#x}', 'commands', 'silent', f'if {jump} + 5 + *(int *)({jump} + 1) == {expected}',
                 'set $alternate = $alternate+1', 'end', 'continue', 'end']
    # r6 is the store address. Exactly one caller iteration rewrites RAM code.
    rewrite = f'*(unsigned int *)((char *)$rbp + {r6off}) == 0x20010000'
    for addr, variable in [(load_return, 'reads'), (store_return, 'writes')]:
        code += [f'hbreak *{addr:#x}', 'commands', 'silent', f'if {rewrite}', f'set ${variable} = ${variable}+1',
                 'end', 'continue', 'end']
    code += [f'hbreak *{hot:#x}', 'commands', 'silent', f'if {armed}', 'set $warm = $warm+1',
             f'if {rewrite}', 'set $dual = $dual+1', 'end', 'else', 'set $resets = $resets+1',
             'end', 'continue', 'end', 'continue',
             'printf "MEMORY_BL %u %u %u %u %u %u\\n", $warm, $dual, $reads, $writes, $resets, $alternate']
    if compact:
        code += ['printf "PACKED_RETURNS %u %u\\n", $ordinary, $expired']
    if fp_entry:
        code += ['printf "SPECIALIZED_ARMED %u\\n", $specialized']
    path = root / 'transfers.gdb'
    path.write_text('\n'.join(code) + '\n')
    result = subprocess.run(['gdb', '-q', '-nx', '-batch', '-x', path, '--args', *cmd[3:]],
                            env=env, capture_output=True, text=True, timeout=40)
    log = result.stdout + result.stderr
    match = re.search(r'MEMORY_BL (\d+) (\d+) (\d+) (\d+) (\d+) (\d+)', log)
    assert result.returncode == 0 and match and 'scopt-multi-bl-pass' in log, log
    warm, dual, reads, writes, resets, alternate = map(int, match.groups())
    assert warm > 1 and resets > 0 and (dual, reads, writes) == (1, 1, 1), (match.groups(), log)
    if fp_entry:
        observed = re.search(r'SPECIALIZED_ARMED (\d+)', log)
        assert observed and int(observed[1]) >= warm, log
        print(f'{observed[1]} calls into the specialized ELF entry from the armed native caller')
    if compact:
        shared = re.search(r'PACKED_RETURNS (\d+) (\d+)', log)
        assert shared and all(int(n) > 0 for n in shared.groups()), log
        print(f'Packed source dispatched {shared[1]} normal and {shared[2]} expired icount returns')
    if other:
        assert warm >= 50 and alternate >= 50, (warm, alternate, log)
    return warm, resets, alternate


def write_watchpoint(gdb, syms):
    assert gdb.command('Z2,20005000,4') == 'OK'
    assert gdb.command('M20000000,4:00000000') == 'OK'
    reply = gdb.command('c')
    assert reply.startswith('T05') and 'watch:20005000;' in reply, reply
    regs = gdb.regs()
    assert (regs[15], regs[5], regs[7]) == (syms['access'], 128, 128), regs
    assert gdb.command('z2,20005000,4') == 'OK'


def check_dispatch_view(command, env, root, exe):
    # On a stopped vCPU, put its actual soft-MMU fill pointer in the state of
    # a pending map update. QEMU's I/O FlatView has no firmware ROM. Leave
    # the AddressSpace's published map pointing at the real Cortex-M4 flash.
    # Both maps stay alive. Restore before executing another guest insn.
    cmd = command(root / 'map-probe.sc')
    script = root / 'map-probe.gdb'
    script.write_text('''set pagination off
set confirm off
set print thread-events off
set disable-randomization on
break *fw_bl_rom
run
set $owner = (CPUState *)$rdi
set $slots = (void **)$owner->cpu_ases
set $real = $slots[2]
set $orig = $owner->as->current_map
set $other = ((AddressSpace *)&address_space_io)->current_map->dispatch
if $slots[0] != $owner || $slots[1] != $owner->as || $real != $orig->dispatch || $real == $other
  quit 8
end
set $slots[2] = $other
disable 1
finish
set $admitted = $rax & 0xff
set $slots[2] = $real
printf "STALE_DISPATCH %u\\n", $admitted
continue
''')
    result = subprocess.run(['gdb', '-q', '-nx', '-batch', '-x', script, '--args', *cmd[3:]],
                            env=env | {'QEMU_SCOPT_SEALED_TRACE': str(root / 'map-probe.coverage')},
                            capture_output=True, text=True, timeout=40)
    log = result.stdout + result.stderr
    # The earlier frozen reference reproduces the reason it is disallowed
    # for broad release. The corrected binary reads the active vCPU map.
    fixed = ' tcg_cpu_dispatch_flatview\n' in subprocess.check_output(['nm', exe], text=True)
    assert result.returncode == 0 and f'STALE_DISPATCH {int(not fixed)}\n' in log and 'scopt-multi-bl-pass' in log, log


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('qemu', type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--direct-branch', dest='transfer', action='store_const', const='branch',
                       help='Exercise B.W with a changing live LR.')
    modes.add_argument('--page-fallthrough', dest='transfer', action='store_const', const='fallthrough',
                       help='Exercise a sequential exit across a guest page with a changing LR.')
    modes.add_argument('--conditional-branch', dest='transfer', action='store_const', const='conditional',
                       help='Exercise both paths of a conditional branch with a changing LR.')
    modes.add_argument('--fp-helpers', dest='transfer', action='store_const', const='fp',
                       help='Preserve four scalar VFP helpers and FPSCR exception flags when chaining a call.')
    modes.add_argument('--fp-specialized', dest='transfer', action='store_const', const='fp-specialized',
                       help='Exercise an actual LLVM-specialized scalar helper in the captured caller.')
    modes.add_argument('--fp-spills', dest='transfer', action='store_const', const='fp-spills',
                       help='Exercise a real TCG spill and reload across a returning guest store.')
    modes.add_argument('--fp-conversions', dest='transfer', action='store_const', const='fp-convert',
                       help='Exercise signed and unsigned float/integer conversion helpers.')
    parser.set_defaults(transfer='call')
    parser.add_argument('--preserve-layout', action='store_true',
                        help='Pack the real icount and memory exits into the original source record.')
    args = parser.parse_args()
    if args.preserve_layout and args.transfer != 'call':
        parser.error('--preserve-layout requires --transfer call')
    exe = args.qemu.resolve(strict=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        options = ()
        if args.transfer.startswith('fp'):
            options = ('--defsym', 'FP_CALL=1')
        elif args.transfer != 'call':
            options = ('--defsym', 'DIRECT_BRANCH=1')
        if args.transfer == 'fp-specialized':
            options += ('--defsym', 'FP_SPECIALIZED=1')
        if args.transfer == 'fp-spills':
            options += ('--defsym', 'FP_SPILLS=1')
        if args.transfer == 'fp-convert':
            options += ('--defsym', 'FP_CONVERT=1')
        if args.preserve_layout:
            options += ('--defsym', 'PRESERVE_MEMORY_LAYOUT=1')
        if args.transfer == 'fallthrough':
            options += ('--defsym', 'PAGE_FALLTHROUGH=1')
        if args.transfer == 'conditional':
            options += ('--defsym', 'CONDITIONAL_BRANCH=1')
        elf, syms, command, env = setup_guest(root, Path(__file__).with_suffix('.S'), exe, assembler_options=options)
        if args.transfer == 'fp-specialized':
            env['QEMU_TCG_HELPER_SPECIALIZE'] = 'on'
        capture, scm = root / 'capture.sc', root / 'capture.scm'
        run(command(capture), env | {'QEMU_SC_CAPTURE': str(scm)})
        # This legacy fixture deliberately activates the MPU. The new
        # SuperCache specialization must refuse it before examining sites.
        from scopt.importer.import_cache import import_snapshot

        snapshot = import_snapshot(sc=str(capture), scms=[str(scm)], firmware=elf).snapshot
        history = snapshot.execution_history or {}
        if history.get('status') == 'complete' and history.get('observed', 0) & 1:
            try:
                specialize_cache(snapshot, 'cortex-m4', None)
            except ValueError as error:
                assert 'mpu' in str(error), error
            else:
                raise AssertionError('cache with MPU history was admitted')
            print('Passed global MPU-history rejection; use memory_specialization.py for clean-cache replay')
            return
        control, candidate = root / 'control.sc', root / 'candidate.sc'
        transfers = publish(capture, scm, control, candidate, syms, elf, exe,
                            transfer=args.transfer, preserve_layout=args.preserve_layout)
        clocks = []
        for cache in (control, candidate):
            trace = cache.with_suffix('.trace')
            run(command(cache) + ['-d', 'exec,cpu', '-D', trace], env)
            log = trace.read_text()
            clocks.append(interrupt_state(log, syms['memfault']))
            # cpu_io_recompile rewinds to the store, then asks the dispatcher
            # for exactly one icount instruction with MEMI_ONLY and NOIRQ.
            flags = re.findall(rf'Trace \d+: [^\n]*\[\w+/{syms["access"]:016x}/\w+/(\w+)\]', log)
            assert sum(int(f, 16) & 0x00ffffff == 0x013001 for f in flags) == 1, flags
        assert clocks[0] == clocks[1] and clocks[0][0] >= 2, clocks
        warm, resets, alternate = check_paths(command(candidate), env, root, transfers)
        debug_replay(command(candidate), env, root, lambda gdb: write_watchpoint(gdb, syms))
        check_dispatch_view(command, env, root, exe)
        print(f'{warm} linked exits and {resets} dispatcher exits; two returning helpers in one linked caller; '
              f'RAM code invalidation, MMIO write, MPU write denial, data watchpoint, '
              f'{clocks[0][0]} SysTick interrupts (stacked-PC checksum {clocks[0][1]:08x})')
        if args.transfer == 'conditional':
            print(f'{alternate} linked exits through the original same-page slot')


if __name__ == '__main__':
    main()
