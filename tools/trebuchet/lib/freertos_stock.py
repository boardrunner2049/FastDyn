"""Measure stock and sealed O4 throughput on FreeRTOS semihosting fixtures."""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import statistics
import subprocess
import tempfile
import time
import tomllib

from scopt.o4 import matches_o4_receipt
from scopt.run.toml_rewrite import normalized_config_sha256

from freertos_board import CPU, EXTERNAL_IRQS, FASTDYN_MACHINE, INPUT_ADDRESS, MACHINE, PROPERTIES, SYSCLK_HZ


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(Path(path).read_bytes())


def digest(path):
    with Path(path).open('rb') as stream:
        return 'sha256:' + hashlib.file_digest(stream, 'sha256').hexdigest()


def qualification(spec, qemu_hash):
    cfg = tomllib.loads(Path(spec['capture_config']).read_text())
    receipt = read(spec['optimization'])
    artifact = Path(receipt['artifact_dir'])
    sidecar = read(artifact / 'cache.sc.scopt.json')
    runtime = read(artifact / 'runtime_identity.json')
    bundle = read(artifact / 'bundle.json')
    props = cfg['Machine'].get('properties', {})
    cpu = cfg['CPU']['cpu0'][0]
    require(cpu['machine'] == FASTDYN_MACHINE and cpu['cpu'] == CPU and
            props == PROPERTIES,
            'training did not select the benchmark clock and interrupt count; recapture on the corrected board')
    require(runtime['normalized_config_sha256'] == normalized_config_sha256(cfg) and
            runtime['qemu_sha256'] == qemu_hash and runtime['runtime_identity_id'] == sidecar['runtime_identity_id'],
            'capture config or QEMU identity differs from the published artifact')
    require(bundle['image_hash'] == digest(spec['optimized_elf']) and bundle['bundle_id'] == sidecar['bundle_id'],
            'optimized firmware does not match the scopt artifact')
    require(receipt['status'] == 'published' and not receipt.get('downgraded') and
            receipt['artifact_id'] == 'sha256:' + artifact.name and
            matches_o4_receipt(receipt['o4'], 'sealed') and
            receipt['o4']['helper_spec']['enabled'] and sidecar.get('x_helper_spec') is True,
            'expected published O4 with helper specialization')
    if receipt['o4'].get('lowering') == 'public-tbs':
        return artifact / 'cache.sc', sidecar['x_ext_artifact_id8']
    require(any(p['pass'] == 'firmware-inline' and p['stats'].get('whopr_partitions') == 4
                for p in receipt['passes']), 'expected four WHOPR partitions in the legacy artifact')
    return artifact / 'cache.sc', sidecar['x_firmware_artifact_id8']


def qemu_args(qemu, elf, input_path, *, optimized, cache=None):
    if optimized:
        board = ['-M', f'{FASTDYN_MACHINE},memory-backend=ram0,num-irq={EXTERNAL_IRQS},sysclk-hz={SYSCLK_HZ}',
                 '-m', '8M', '-object', 'memory-backend-ram,id=ram0,size=8M',
                 '-global', 'cortexm-soc.ram_baseaddr0=0x20000000', '-object', 'memory-backend-ram,id=input,size=1M',
                 '-global', 'cortexm-soc.ram_backend1=input', '-global', f'cortexm-soc.ram_baseaddr1={INPUT_ADDRESS:#x}']
    else:
        board = ['-M', MACHINE]
    accelerator = 'tcg,thread=single,tb-size=32'
    if cache is not None:
        accelerator += f',supercache={cache}'
    return [qemu, *board, '-cpu', CPU, '-kernel', elf, '-nographic', '-monitor', 'none', '-serial', 'none',
            '-semihosting', '-accel', accelerator, '-device', f'loader,file={input_path},addr={INPUT_ADDRESS:#x},force-raw=on']


def verify_hardware(args, env):
    commands = [{'execute': 'qmp_capabilities'}, {'execute': 'human-monitor-command',
                 'arguments': {'command-line': 'info qtree'}}, {'execute': 'quit'}]
    result = subprocess.run([*args, '-S', '-qmp', 'stdio'], env=env,
                            input=''.join(json.dumps(c) + '\n' for c in commands),
                            capture_output=True, text=True, timeout=20, check=True)
    replies = [json.loads(line).get('return') for line in result.stdout.splitlines() if line.startswith('{')]
    tree = next((r for r in replies if isinstance(r, str)), '')
    devices = re.split(r'(?m)^\s*dev: ', tree)
    timer = next((part for part in devices if part.startswith('armv7m_systick,')), '')
    nvic = next((part for part in devices if part.startswith('armv7m_nvic,')), '')
    freq = re.search(r'clock-in "cpuclk" freq_hz=([\d.]+)\s*([kMG]?)Hz', timer)
    irqs = re.search(r'num-irq = (\d+)', nvic)
    require(freq and irqs, 'QEMU did not expose its realized SysTick clock and NVIC')
    hz = round(float(freq[1]) * {'': 1, 'k': 1000, 'M': 10**6, 'G': 10**9}[freq[2]])
    external = int(irqs[1]) - 16  # QEMU adds the 16 architectural exception slots at realization.
    require((hz, external) == (SYSCLK_HZ, EXTERNAL_IRQS), f'unexpected realized hardware: {hz} Hz, {external} IRQs')
    return {'systick_hz': hz, 'external_irqs': external}


def trial(argv, env, expected):
    # The wrapper bounds firmware hangs, including cases that emit no markers.
    cmd = ['timeout', '--kill-after=2s', '60s', 'setarch', os.uname().machine, '-R', *argv]
    marks = []
    words = []
    tail = []
    with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        for line in proc.stdout:
            now = time.monotonic_ns()
            line = line.strip()
            if line in (b'START', b'DONE'):
                marks.append((line, now))
            if re.fullmatch(rb'[0-9a-fA-F]{128}', line):
                words.append(line.decode().lower())
            tail = (tail + [line])[-6:]
        require(proc.wait() == 0 and [m[0] for m in marks] == [b'START', b'DONE'] and
                words == [expected.lower()], f'guest failed marker or result check: {tail!r}')
    return marks[1][1] - marks[0][1]


def estimate(block_logs):
    center = statistics.mean(block_logs)
    half = 2.364624252 * statistics.stdev(block_logs) / math.sqrt(8)
    return [100 * math.expm1(x) for x in (center, center - half, center + half)]


def run(manifest, output, core):
    data = read(manifest)
    root = manifest.resolve().parent
    workloads = data['workloads']
    require(workloads, 'supply one or more workloads')
    qemu = {k: str((root / data[f'{k}_qemu']).resolve(strict=True)) for k in ('stock', 'fastdyn')}
    hashes = {k: digest(v) for k, v in qemu.items()}
    env = {k: v for k, v in os.environ.items() if not k.startswith(('QEMU_SC', 'QEMU_TCG_', 'QEMU_TB_'))}
    treatment = dict(env, QEMU_TCG_HELPER_SPECIALIZE='on', QEMU_SC_SEALED='1',
                     QEMU_SC_TRUSTED='1', QEMU_SC_IMMUTABLE_FIRMWARE='1')
    artifacts = {}
    hardware = {}
    qualification_runs = []
    images_and_inputs = {}
    for name, spec in workloads.items():
        for key in ('original_elf', 'optimized_elf', 'capture_config', 'optimization'):
            spec[key] = (root / spec[key]).resolve(strict=True)
        inputs = spec['inputs']
        require(len(inputs) == 3 and len({case['id'] for case in inputs}) == 3, 'expected three distinct final input IDs')
        for case in inputs:
            case['path'] = (root / case['path']).resolve(strict=True)
            require(re.fullmatch('[0-9a-fA-F]{128}', case['expected']), 'expected 16 result words')
        input_hashes = [digest(case['path']) for case in inputs]
        require(len(set(input_hashes)) == len(inputs), f'{name}: repeated final input bytes')
        images_and_inputs[name] = {'original_elf': digest(spec['original_elf']), 'optimized_elf': digest(spec['optimized_elf']),
                                   'inputs': [{'id': case['id'], 'sha256': h} for case, h in zip(inputs, input_hashes, strict=True)]}
        artifacts[name] = qualification(spec, hashes['fastdyn'])
    os.sched_setaffinity(0, {core})
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='freertos-stock-') as scratch, (output/'pairs.csv').open('x') as stream:
        work = Path(scratch)
        cache = work/'active.sc'
        stats = work/'restore.json'
        def sample(name, case, arm, diagnostic=False):
            fast = arm == 'fastdyn'
            spec = workloads[name]
            settings = treatment.copy() if fast else env
            if fast:
                subprocess.run(['cp', '--reflink=auto', '--sparse=always', artifacts[name][0], cache], check=True)
                if diagnostic:
                    stats.unlink(missing_ok=True)
                    settings['QEMU_SC_V7_STATS'] = str(stats)
                    semantic = work/'semantic.json'
                    semantic.unlink(missing_ok=True)
                    settings['QEMU_SC_V6_STATS'] = str(semantic)
            args = qemu_args(qemu[arm], spec['optimized_elf' if fast else 'original_elf'], case['path'],
                             optimized=fast, cache=cache if fast else None)
            if arm not in hardware:
                # Qualification runs outside timing and starts with CPUs paused.
                probe = qemu_args(qemu[arm], spec['optimized_elf' if fast else 'original_elf'], case['path'], optimized=fast)
                hardware[arm] = verify_hardware(probe, settings)
            ns = trial(args, settings, case['expected'])
            if fast and diagnostic:
                st = read(stats)
                require(st['sealed_runtime'] == 'legacy' and st['immutable_firmware']
                        and st['guest_hash_checks'] == 0, 'expected immutable sealed execution')
                if st['loaded']:
                    require(st['artifact_id8'] == artifacts[name][1] and st['mode'] == 'trusted'
                            and st['user_trusted_input'] and st['trusted_region_activations'] > 0,
                            'sealed execution did not activate the expected region artifact')
                    counters = st
                else:
                    counters = read(semantic)
                    require(counters['loaded'] and counters['sealed_activation'] and counters['activations'] > 0
                            and counters['artifact_id8'] == artifacts[name][1],
                            'sealed execution did not activate the expected public artifact')
                qualification_runs.append({'workload': name, 'input_id': case['id'],
                                           'sealed_runtime': st['sealed_runtime'],
                                           'artifact_id8': counters['artifact_id8'],
                                           'regions_loaded': st['regions_loaded']})
            return ns
        pairs = [(n, i) for n in workloads for i in range(3)]
        for name, i in pairs:
            for arm in qemu:
                sample(name, workloads[name]['inputs'][i], arm, diagnostic=True)
        writer = csv.writer(stream, lineterminator='\n')
        writer.writerow(['workload', 'block', 'final_input', 'first', 'stock_ns', 'o4_ns'])
        logs = {n: [] for n in workloads}
        for b in range(8):
            order = pairs.copy()
            random.Random(42814 + b).shuffle(order)
            block = {n: [] for n in workloads}
            for name, i in order:
                arms = list(qemu)
                if (b + i + list(workloads).index(name)) % 2:
                    arms.reverse()
                case = workloads[name]['inputs'][i]
                ns = {a: sample(name, case, a) for a in arms}
                writer.writerow([name, b + 1, case['id'], arms[0], ns['stock'], ns['fastdyn']])
                block[name].append(math.log(ns['stock'] / ns['fastdyn']))
            for n in workloads:
                logs[n].append(statistics.mean(block[n]))
            stream.flush()
            print(f'Completed timing block {b + 1}/8', flush=True)
    gains = {n: estimate(values) for n, values in logs.items()}
    gains['equal_weight_geomean'] = estimate([statistics.mean(b) for b in zip(*logs.values(), strict=True)])
    result = {'throughput_pct_and_95ci': gains, 'hardware': hardware, 'qemu_sha256': hashes,
              'images_and_inputs': images_and_inputs, 'qualification': qualification_runs,
              'artifact_ids': {n: read(s['optimization'])['artifact_id'] for n, s in workloads.items()}, 'cpu': core}
    (output/'summary.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(gains))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--cpu', required=True, type=int)
    args = parser.parse_args()
    run(args.manifest, args.output, args.cpu)
