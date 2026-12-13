#!/usr/bin/env python3
"""Witness the forwarded read branches in the Packet guest's START-to-DONE interval."""
import argparse
import json
from pathlib import Path
import struct
import subprocess

from scopt.formats.sc_records import SC_CODE_OFFSET, read_sc
from scopt.formats.supercache import decode_directory, read_region_directory
from replay import INPUT_ADDRESS, digest, read_launch, save


def changed_branches(candidate, control):
    images = [p.read_bytes() for p in (candidate, control)]
    tables = [decode_directory(read_region_directory(p))['members'] for p in (candidate, control)]
    layout = [[(m['tc_offset'], m['tc_size'], m['guest_vaddr']) for m in table] for table in tables]
    if layout[0] != layout[1]:
        raise ValueError('candidate and control must have identical private member layouts')
    code_base = read_sc(candidate).header.code_address
    probes = []
    for index, (start, size, guest_pc) in enumerate(layout[0]):
        offset = SC_CODE_OFFSET + start
        code, sham = [image[offset:offset + size] for image in images]
        if code == sham:
            continue
        changed = {i for i in range(size) if code[i] != sham[i]}
        jumps = []
        for i in range(size - 4):
            if code[i] != 0xe9 or sham[i] != 0xe9 or not changed.intersection(range(i+1, i+5)):
                continue
            next_pc = start + i + 5
            fast, slow = [next_pc + struct.unpack_from('<i', body, i+1)[0] for body in (code, sham)]
            if not any(dst <= slow < fast < dst + length for dst, length, _ in layout[0]):
                continue
            jumps.append(i)
        if len(jumps) != 2 or any(not any(j < d <= j+4 for j in jumps) for d in changed):
            raise ValueError(f'member {index} differs beyond the two expected read continuations')
        for jump in jumps:
            probes.append(dict(member=index, guest_pc=hex(guest_pc), address=hex(code_base+start+jump),
                               native_bytes=code[jump:jump+5].hex()))
    if not probes:
        raise ValueError('no forwarded continuations in the two artifacts')
    return probes


GDB_SCRIPT = """set pagination off
set confirm off
set debuginfod enabled off
set disable-randomization on
python
import gdb, json, os
from pathlib import Path
out = Path(os.environ['SCOPT_PACKET_PROBE_DIR'])
rows = json.loads((out / 'sites.json').read_text())
marker = gdb.Breakpoint('*qemu_semihosting_console_write', internal=True)
gdb.execute('run')
seen, active, endpoints = b'', {}, []
while gdb.selected_inferior().threads():
    pc = int(gdb.parse_and_eval('$pc'))
    if pc == int(gdb.parse_and_eval('&qemu_semihosting_console_write')):
        n = int(gdb.parse_and_eval('$esi'))
        if 0 < n <= 4096:
            seen += bytes(gdb.selected_inferior().read_memory(int(gdb.parse_and_eval('$rdi')), n))
        if not endpoints and b'START\\n' in seen:
            endpoints.append('START')
            for row in rows:
                addr = int(row['address'], 0)
                data = bytes.fromhex(row['native_bytes'])
                if bytes(gdb.selected_inferior().read_memory(addr, len(data))) != data:
                    raise ValueError(f'installed code differs at {addr:#x}')
                active[addr] = (gdb.Breakpoint(f'*{addr:#x}', internal=True), row)
                row['executed'] = False
        if endpoints == ['START'] and b'DONE\\n' in seen:
            endpoints.append('DONE')
            for bp, row in active.values():
                bp.enabled = False
    elif pc in active and endpoints == ['START']:
        bp, row = active[pc]
        row['executed'] = True
        bp.enabled = False
    else:
        raise ValueError(f'unexpected stop at {pc:#x}')
    gdb.execute('continue')
if endpoints != ['START', 'DONE'] or int(gdb.parse_and_eval('$_exitcode')) != 0:
    raise ValueError('incomplete Packet replay')
(out / 'events.json').write_text(json.dumps(dict(output=seen.decode(), sites=rows), indent=2))
end
"""


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ('launch', 'candidate', 'control', 'input', 'oracle', 'out'):
        p.add_argument('--'+arg, type=Path, required=True)
    p.add_argument('--gdb', default='gdb')
    args = p.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    source = args.input.resolve(strict=True)
    expected = json.loads(args.oracle.read_bytes())[str(source)]
    active = out / 'active.sc'
    launch = read_launch(args.launch, active)
    subprocess.run(['cp', '--sparse=always', '--reflink=auto', args.candidate, active], check=True)
    active.chmod(0o600)
    argv = launch.argv.copy()
    argv[launch.loader] = f'loader,file={source},addr={INPUT_ADDRESS:#x},force-raw=on'
    env = dict(launch.env, SCOPT_PACKET_PROBE_DIR=str(out))
    save(out / 'sites.json', changed_branches(args.candidate, args.control))
    cmdfile = out / 'probe.gdb'
    cmdfile.write_text(GDB_SCRIPT)
    with (out / 'gdb.log').open('w') as log:
        subprocess.run([args.gdb, '-nx', '-q', '-batch', '-x', cmdfile, '--args', *argv],
                       env=env, cwd=launch.cwd, stdout=log, stderr=subprocess.STDOUT,
                       timeout=120, check=True)
    events = json.loads((out / 'events.json').read_bytes())
    if events['output'].splitlines() != ['START', 'DONE', expected]:
        raise ValueError('instrumented guest output differs from stock')
    save(out / 'result.json', dict(candidate=digest(args.candidate), control=digest(args.control),
                                   input=digest(source), sites=events['sites'], output=expected))
    print(f"{sum(r['executed'] for r in events['sites'])}/{len(events['sites'])} continuations executed")


if __name__ == '__main__':
    main()
