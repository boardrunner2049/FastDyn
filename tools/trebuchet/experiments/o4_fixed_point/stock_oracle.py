#!/usr/bin/env python3
"""Independently read the workload result words from a stock QEMU execution."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'lib'))
from freertos_board import CPU, INPUT_ADDRESS, MACHINE
from result_schema import WORKLOADS, expected_values
from stock import connect_gdb, symbols


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def report_words(qemu, elf, case, workload):
    markers = ['vComputeReport1']
    if workload == 'compute':
        markers.extend(['vComputeReport2', 'vComputeReport3', 'vComputeReport4'])
    addresses = symbols(str(elf))
    words = []
    with tempfile.TemporaryDirectory() as directory:
        sock = Path(directory) / 'gdb.sock'
        command = [qemu, '-M', MACHINE, '-cpu', CPU, '-kernel', elf, '-display', 'none',
                   '-monitor', 'none', '-serial', 'none',
                   '-device', f'loader,file={case},addr={INPUT_ADDRESS:#x},force-raw=on',
                   '-S', '-gdb', f'unix:{sock},server=on,wait=off']
        with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as proc:
            gdb = None
            try:
                gdb = connect_gdb(str(sock), proc, time.monotonic_ns() + 10_000_000_000)
                gdb.s.settimeout(120)
                for marker in [*markers, 'vComputeDone']:
                    pc = addresses[marker]
                    if gdb.cmd(f'Z1,{pc:x},2') != 'OK' or not gdb.cmd('c').startswith(('T05', 'S05')):
                        raise ValueError(f'{workload} did not stop at {marker}')
                    regs = struct.unpack_from('<16I', bytes.fromhex(gdb.cmd('g')))
                    if regs[15] & ~1 != pc or gdb.cmd(f'z1,{pc:x},2') != 'OK':
                        raise ValueError(f'{workload}: wrong PC or failed breakpoint removal at {marker}')
                    if marker != 'vComputeDone':
                        words.extend(regs[:4])
            finally:
                if gdb:
                    gdb.s.close()
                proc.kill()
    return words


def collect(args):
    results = {}
    for name in args.workload or WORKLOADS:
        elf = args.corpus / name / 'fw/O0/RTOSDemo.out'
        cases = {}
        for number in range(1, 4):
            path = args.corpus / 'inputs' / args.split / name / f'{args.split}-{number}.bin'
            words = report_words(args.qemu, elf, path, name)
            cases[str(number)] = {'sha256': digest(path), 'words': words}
        results[name] = {'firmware_sha256': digest(elf), 'inputs': cases}
    return {
        'qemu': subprocess.check_output([args.qemu, '--version'], text=True).splitlines()[0],
        'qemu_sha256': digest(args.qemu), 'cpu': CPU, 'machine': MACHINE, 'split': args.split,
        'method': 'untimed guest breakpoint at each result marker and completion marker',
        'matches_fastdyn': None, 'workloads': results}


def check(doc, comparisons):
    checked = set()
    for output_file in comparisons:
        reference = json.loads(output_file.read_text())
        manifest = json.loads(output_file.with_name('manifest.json').read_text())
        if manifest['input_split'] != doc['split']:
            raise ValueError(f'{output_file}: input split mismatch')
        for name, outputs in reference.items():
            observed = doc['workloads'][name]
            inputs = manifest['workloads'][name]
            if inputs['firmware_sha256'] != observed['firmware_sha256']:
                raise ValueError(f'{name}: firmware mismatch')
            for number, lines in outputs.items():
                case = observed['inputs'][number]
                if case['sha256'] != inputs['inputs'][number]:
                    raise ValueError(f'{name}/{number}: input mismatch')
                if case['words'] != expected_values(lines, name):
                    raise ValueError(f'{name}/{number}: stock QEMU result differs from FastDyn')
                checked.add((name, number))
    required = {(name, number) for name, record in doc['workloads'].items() for number in record['inputs']}
    if required != checked:
        raise ValueError(f'missing stock comparisons: {sorted(required - checked)}')
    doc['matches_fastdyn'] = True
    doc['verified_cases'] = len(checked)
    doc['comparison_sha256'] = [
        {'outputs': digest(out), 'manifest': digest(out.with_name('manifest.json'))}
        for out in comparisons]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--corpus', type=Path, help='firmware and inputs prepared by Trebuchet')
    source.add_argument('--saved', type=Path, help='already collected stock observations')
    parser.add_argument('--qemu', type=Path, default=Path('/usr/bin/qemu-system-arm'))
    parser.add_argument('--split', choices=('train', 'heldout', 'final'), default='final')
    parser.add_argument('--workload', action='append', choices=WORKLOADS)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--compare', type=Path, action='append',
                        help='compare.py outputs.json with its sibling manifest.json')
    args = parser.parse_args()
    if args.saved and not args.compare:
        parser.error('--saved requires --compare')
    doc = json.loads(args.saved.read_text()) if args.saved else collect(args)
    if args.compare:
        check(doc, args.compare)
    args.out.write_text(json.dumps(doc, indent=2) + '\n')


if __name__ == '__main__':
    main()
