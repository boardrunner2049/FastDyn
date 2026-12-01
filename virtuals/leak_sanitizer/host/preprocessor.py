"""Prepare the validated single-core FreeRTOS queue root profile and worker."""
from __future__ import annotations

import hashlib
import json
import os
import select
import socket
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

from .completion import reconcile
from fastdyn.paths import repo_root as project_root
from fastdyn.machine import VirtualInstruction
from fastdyn.virtual_preprocessing import (
    ConfigurationHelp, RunDefinition, RunPrepareResult, VirtualPreparationError,
    register_run_preprocessor, register_virtual, VirtualDefinition,
)


def integer(s, key, default, low, high):
    value = s.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise VirtualPreparationError(f'leak_sanitizer.{key} must be in [{low}, {high}]')
    return value


def validate_machine_profile(ctx):
    if ctx.architecture != 'arm' or ctx.machine != 'cortexm' or ctx.cpu != 'cortex-m4' or ctx.cpu_count != 1:
        raise VirtualPreparationError('freertos_queue_v1 requires a single Cortex-M4 CPU')
    if len(ctx.memory_banks) != 1:
        raise VirtualPreparationError('freertos_queue_v1 requires exactly one private SRAM bank')
    bank, = ctx.memory_banks
    if bank.name != 'main' or bank.kind != 'sram' or bank.backend != 'ram' or bank.shared is not False:
        raise VirtualPreparationError('freertos_queue_v1 requires anonymous private SRAM (backend="ram", share=false)')
    try:
        exact_layout = int(str(bank.base), 0) == 0x20000000 and bank.size_bytes == 192 * 1024
        reset_vector = int(str(ctx.initial_vector or 0), 0)
    except (TypeError, ValueError) as error:
        raise VirtualPreparationError('invalid SRAM layout or reset vector') from error
    if not exact_layout or reset_vector != 0x08000000:
        raise VirtualPreparationError('freertos_queue_v1 requires 192 KiB at 0x20000000 and vector at 0x08000000')
    if ctx.device_ranges != ((0x40000000, 0x5fffffff),) or ctx.device_models != {'classic'}:
        raise VirtualPreparationError('freertos_queue_v1 requires classic peripheral coverage at 0x40000000..0x5fffffff')
    unsupported = ctx.capabilities - {'core', 'supercache'}
    if unsupported:
        raise VirtualPreparationError(f'unverified writer or execution capability: {sorted(unsupported)}')


def prepare(ctx):
    settings = dict(ctx.settings)
    fixed = dict(checkpoint='heap_boundary', root_profile='freertos_queue_v1', worker_count=1,
                 snapshot_slots=2, queue_policy='block', pointer_scan_stride=1,
                 retain_one_past=True, save_finding_snapshots=True)
    for key, value in fixed.items():
        if settings.get(key, value) != value:
            raise VirtualPreparationError(f'leak_sanitizer supports only {key}={value!r}')
    allowed = set(fixed) | {'enabled', 'analysis_mode', 'snapshot_bytes', 'scan_bytes',
                           'worker_timeout_seconds', 'save_all_snapshots', 'worker_cpu'}
    if set(settings) - allowed:
        raise VirtualPreparationError(f'unknown leak_sanitizer settings: {set(settings) - allowed}')
    settings = {**fixed, **settings}
    mode = settings.setdefault('analysis_mode', 'async')
    if mode not in ('async', 'sync', 'capture_only'):
        raise VirtualPreparationError('analysis_mode must be async, sync, or capture_only')
    settings['snapshot_bytes'] = integer(settings, 'snapshot_bytes', 1 << 20, 1024, 64 << 20)
    settings['scan_bytes'] = integer(settings, 'scan_bytes', 4 << 20, 1024, 512 << 20)
    settings['worker_timeout_seconds'] = integer(settings, 'worker_timeout_seconds', 30, 1, 300)
    settings.setdefault('save_all_snapshots', False)
    if type(settings['save_all_snapshots']) is not bool:
        raise VirtualPreparationError('save_all_snapshots must be boolean')
    heap = ctx.plugins.get('heap_sanitizer', {})
    validate_machine_profile(ctx)
    if (not heap.get('enabled') or heap.get('allocator_model') != 'freertos'
            or heap.get('finish_at') != 'vTaskDelay'):
        raise VirtualPreparationError('leak_sanitizer requires the guarded FreeRTOS queue profile')
    if any(v.get('enabled', True) for k, v in ctx.plugins.items()
           if k not in ('heap_sanitizer', 'leak_sanitizer')):
        raise VirtualPreparationError('unverified companion plugin root/writer coverage')
    dwarf = ctx.analysis.dwarf
    if dwarf.address_size != 4 or dwarf.byteorder != 'little':
        raise VirtualPreparationError('root profile requires 32-bit little-endian firmware')

    def global_(name):
        item = dwarf.global_variable(name)
        if item is None or item.type.size is None:
            raise VirtualPreparationError(f'missing complete DWARF global {name}')
        return item.address, item.type.size

    def member(type_name, field):
        for die in dwarf.dies():
            attr = die.attributes.get('DW_AT_name')
            if attr and attr.value == type_name.encode() and die.tag == 'DW_TAG_structure_type':
                for item in dwarf.members(die):
                    if item.name == field:
                        return item.offset
        raise VirtualPreparationError(f'missing DWARF member {type_name}.{field}')

    list_size = global_('xDelayedTaskList1')[1]
    list_end = member('xLIST', 'xListEnd')
    offsets = [member('xLIST', 'uxNumberOfItems'), list_end,
               member('xMINI_LIST_ITEM', 'pxNext'), member('xLIST_ITEM', 'pxNext'),
               member('xLIST_ITEM', 'pvOwner'), member('tskTaskControlBlock', 'pxStack'),
               member('tskTaskControlBlock', 'pxTopOfStack')]
    ready, ready_size = global_('pxReadyTasksLists')
    if ready_size % list_size:
        raise VirtualPreparationError('invalid scheduler list array')
    lists = [ready + i for i in range(0, ready_size, list_size)]
    lists += [global_(name)[0] for name in ('xDelayedTaskList1', 'xDelayedTaskList2', 'xPendingReadyList')]
    for optional in ('xSuspendedTaskList', 'xTasksWaitingTermination'):
        if dwarf.global_variable(optional):
            raise VirtualPreparationError(f'root profile does not support {optional}')
    excluded = [global_('ucHeap')]
    roots = []
    for section in ctx.analysis.elf.iter_sections():
        if section['sh_flags'] & 3 == 3 and section['sh_size']:
            lo, hi = section['sh_addr'], section['sh_addr'] + section['sh_size']
            if not 0x20000000 <= lo < hi <= 0x20030000:
                raise VirtualPreparationError('unexpected writable image section')
            parts = [(lo, hi)]
            for base, size in excluded:
                parts = [(a, b) for start, end in parts
                         for a, b in ((start, min(end, base)), (max(start, base + size), end)) if a < b]
            roots.extend((start, end - start) for start, end in parts)
    vector = ctx.analysis.elf.get_section_by_name('.isr_vector')
    if vector is None or int.from_bytes(vector.data()[:4], 'little') != 0x20030000:
        raise VirtualPreparationError('unexpected initial exception stack')
    bss_end = max(a + n for a, n in roots)
    activation_pc = ctx.analysis.symbols.lookup('vTaskStartScheduler').code_address
    manifest = ctx.plugin_artifact_path('manifest.json')
    plan = ctx.plugin_artifact_path('plan.txt')
    directory = manifest.parent
    for old in ('worker.json', 'worker-error.json', 'capture.json', 'results.jsonl'):
        (directory / old).unlink(missing_ok=True)
    revisions = {}
    for name, path in (('fastdyn', project_root()), ('qemu', project_root() / 'third_party/common/qemu')):
        revisions[name] = subprocess.check_output(['git', '-C', str(path), 'rev-parse', 'HEAD'], text=True).strip()
        revisions[name + '_dirty'] = bool(subprocess.check_output(['git', '-C', str(path), 'diff', '--name-only'], text=True).strip())
    address = 'fastdyn-leak-' + uuid4().hex
    data = dict(settings=settings, firmware_sha256=hashlib.sha256(ctx.binary.read_bytes()).hexdigest(),
                configuration_sha256=hashlib.sha256(json.dumps(dict(heap=heap, leak=settings), sort_keys=True).encode()).hexdigest(),
                configuration_hash_scope='heap_and_leak_tables',
                revisions=revisions, placement=heap['placement'], input_id=heap.get('input_id', 'queue-32-per-task'),
                required_providers=['cpu_registers', 'globals_excluding_heap',
                    'all_task_contexts_and_stacks', 'exception_stack', 'cpu_only_devices_no_references'],
                root_profile=fixed['root_profile'], pointer_model='flat-u32-le-direct-interior-end-byte-stride',
                expected_checkpoints=heap.get('finish_hits', 1), reset='fresh_process',
                roots=roots, exclusions=excluded, task_lists=lists, task_offsets=offsets,
                current_task_address=global_('pxCurrentTCB')[0],
                task_count_address=global_('uxCurrentNumberOfTasks')[0],
                memory_bank=dict(base=0x20000000, size=192 * 1024, backend='ram', shared=False),
                devices='classic GPIO/clock only; no DMA or retained guest pointers',
                optimized_paths=sorted(ctx.capabilities), socket=address, status='pending')
    publish_manifest(manifest, data)
    plan.write_text(f'{address} {settings["snapshot_bytes"]} {("async", "sync", "capture_only").index(mode)} '
                    f'{settings["worker_timeout_seconds"] * 1000} {data["expected_checkpoints"]}\n'
                    f'{bss_end} 537067520 {global_("uxCurrentNumberOfTasks")[0]} '
                    f'{global_("pxCurrentTCB")[0]}\n' + ' '.join(map(str, offsets)) + '\n'
                    + f'{len(roots)}\n' + ''.join(f'{a} {n}\n' for a, n in roots)
                    + f'{len(lists)}\n' + ''.join(f'{a}\n' for a in lists))
    try:
        worker = launch_worker(manifest, data)
    except BaseException as failure:
        required = data['expected_checkpoints']
        data.update(status='worker_error', requested=required, missing_checkpoints=required,
                    checkpoint_counts={'completed': 0, 'analysis_incomplete': 0,
                                       'checkpoint_skipped': 0},
                    evidence_errors=[f'worker startup failed: {failure}'])
        publish_manifest(manifest, data)
        raise

    def finalize():
        interrupted = sys.exc_info()[0] is not None
        terminated = interrupted and worker.poll() is None and not (directory / 'capture.json').exists()
        if terminated:
            worker.terminate()
        started = time.monotonic_ns()
        try:
            code = worker.wait(timeout=settings['worker_timeout_seconds'])
        except subprocess.TimeoutExpired:
            worker.kill()
            code = worker.wait()
        data.update(reconcile(data, directory, code, interrupted, terminated_by_harness=terminated),
                    final_join_ns=time.monotonic_ns() - started)
        publish_manifest(manifest, data)
        if not interrupted and data['status'] != 'completed' and not data['diagnostic_complete']:
            raise RuntimeError(f'leak analysis failed: {manifest}')

    return RunPrepareResult(artifacts=[plan, manifest], cache_artifacts=[], cleanup=[finalize], virtuals=[
        VirtualInstruction(at=activation_pc,
                           instruction='leak_sanitizer_start')])


def publish_manifest(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    os.replace(temporary, path)


def launch_worker(manifest, data):
    settings = data['settings']
    worker = None
    with socket.socket(socket.AF_UNIX) as listener, manifest.with_name('worker.log').open('w') as log:
        listener.bind('\0' + data['socket'])
        listener.listen(1)
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, 'rb', buffering=0) as ready:
            try:
                with os.fdopen(write_fd, 'wb', buffering=0):
                    worker = subprocess.Popen([
                        sys.executable, str(Path(__file__).with_name('worker.py')),
                        str(manifest.resolve()), '--listen-fd', str(listener.fileno()),
                        '--ready-fd', str(write_fd), '--owner-pid', str(os.getpid())
                    ], pass_fds=(listener.fileno(), write_fd), stdout=log, stderr=log)
                readable, _, _ = select.select([ready], [], [], settings['worker_timeout_seconds'])
                if not readable or ready.read(1) != b'R':
                    raise VirtualPreparationError('leak worker startup failed')
                if 'worker_cpu' in settings:
                    cpu = integer(settings, 'worker_cpu', 0, 0, os.cpu_count() - 1)
                    os.sched_setaffinity(worker.pid, {cpu})
                return worker
            except BaseException:
                if worker is not None:
                    worker.kill()
                    worker.wait()
                raise


class LeakPreparation:
    prepare = staticmethod(prepare)


register_virtual(VirtualDefinition(name="leak_sanitizer_start"))
register_run_preprocessor(RunDefinition(
    name='leak_sanitizer', prepare=LeakPreparation(),
    enabled=lambda ctx: ctx.settings.get('enabled', False),
    help=ConfigurationHelp('Conservative leak candidates from immutable operation snapshots.',
                           '[CPU.cpu0.plugins.leak_sanitizer]\nenabled = true\n'
                           'root_profile = "freertos_queue_v1"\nanalysis_mode = "async"\n'
                           'snapshot_bytes = 1048576\nscan_bytes = 4194304', 'docs/LeakSanitizer.md'),
))
