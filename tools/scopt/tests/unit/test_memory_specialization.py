"""Cache-wide observations, specialization binding and fail-closed publication."""

from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from scopt.formats.sc_records import read_sc
from scopt.canon import sha256_id
from scopt.formats.sc_semantic import ExtTable
from scopt.formats.scm_v1 import ExecutionModes, parse_scm
from scopt.formats.supercache import canonical_snapshot_id, write_public_cache, write_semantic_cache
from scopt.memory_specialization import ALL_MODES, FEATURE, MODES, capture_history, specialize_cache
from tests.synth import builders as B
from tests.unit.test_multi_bl import candidate


def captured(tmp_path, modes=0, **kwargs):
    units = B.simple_units(2)
    path = tmp_path / "cache.sc"
    path.write_bytes(B.build_sc(units))
    sc = read_sc(path)
    scm = parse_scm(B.build_scm(units, extra_chunks=[(11, ExecutionModes(1, ALL_MODES, modes, 1).encode())], **kwargs))
    return sc, scm


def test_complete_cold_history_and_ir_roundtrip(tmp_path):
    from scopt.importer.compiler_ir import read_compiler_ir, write_compiler_ir

    sc, scm = captured(tmp_path)
    history = capture_history([scm], sc.header, sc.records)
    assert history["status"] == "complete" and history["observed"] == 0
    _, binding = candidate()
    history["record_digest"] = sha256_id(b"".join(u.record for u in binding.source.units()))
    source = replace(binding.source, execution_history=history)
    contract = specialize_cache(source, "cortex-m4", binding.lookup.layout)
    path = tmp_path / "compiler.ir"
    write_compiler_ir(path, source)
    restored = read_compiler_ir(path)
    assert dict(restored.execution_history) == history
    assert specialize_cache(restored, "cortex-m4", binding.lookup.layout) == contract


@pytest.mark.parametrize("bit,name", enumerate(MODES))
def test_observed_feature_rejects_whole_cache(tmp_path, bit, name):
    sc, scm = captured(tmp_path, modes=1 << bit)
    _, binding = candidate()
    source = replace(binding.source, execution_history=capture_history([scm], sc.header, sc.records))
    with pytest.raises(ValueError, match=name):
        specialize_cache(source, "cortex-m4", binding.lookup.layout)


@pytest.mark.parametrize("change", ["legacy", "warm", "truncated", "merged", "wrong_record", "uncovered", "duplicate"])
def test_incomplete_or_unbound_history_never_means_absent(tmp_path, change):
    sc, scm = captured(tmp_path)
    files, records = [scm], sc.records
    if change == "warm":
        scm = replace(scm, run_info=replace(scm.run_info, header_record_count_at_load=1))
    elif change == "truncated":
        scm = replace(scm, end=None)
    elif change == "wrong_record":
        records = (records[0].replace(pc=0x1234), *records[1:])
    else:
        modes = [c for c in scm.chunks if isinstance(c.body, ExecutionModes)]
        if change == "legacy":
            scm = replace(scm, chunks=tuple(c for c in scm.chunks if c not in modes))
        elif change == "uncovered":
            scm = replace(scm, chunks=tuple(replace(c, body=replace(c.body, covered=1)) if c in modes else c for c in scm.chunks))
        elif change == "duplicate":
            scm = replace(scm, chunks=(*scm.chunks, *modes))
    files = [scm, scm] if change == "merged" else [scm]
    history = capture_history(files, sc.header, records)
    assert history["status"] == "unknown"
    _, b = candidate()
    with pytest.raises(ValueError, match="history unknown"):
        specialize_cache(replace(b.source, execution_history=history), "cortex-m4", b.lookup.layout)


def test_unsupported_mode_in_unselected_tb_rejects_cache(tmp_path):
    sc, scm = captured(tmp_path)
    _, b = candidate()
    unrelated = replace(b.source.units()[1], key=replace(b.source.units()[1].key, cflags=0x8000))
    source = replace(b.source, _units=(b.source.units()[0], unrelated),
                     execution_history=capture_history([scm], sc.header, sc.records))
    source = replace(source, execution_history={**source.execution_history,
                     "record_digest": sha256_id(b"".join(u.record for u in source.units()))})
    with pytest.raises(ValueError, match="compilation mode"):
        specialize_cache(source, "cortex-m4", b.lookup.layout)


def test_published_contract_is_hashed_preserved_and_cannot_be_stripped(tmp_path):
    sc, _ = captured(tmp_path)
    parts = [(sc.records[i], sc.bodies[i]) for i in sc.valid_slots]
    ordinary, specialized, copied = (tmp_path / name for name in ("a.sc", "b.sc", "c.sc"))
    ext = ExtTable(artifact_id8=b"contract")
    write_semantic_cache(ordinary, sc.header, parts, ext)
    write_semantic_cache(specialized, sc.header.replace(reserved=FEATURE), parts, ext)
    marked = read_sc(specialized)
    assert marked.header.reserved & FEATURE
    assert canonical_snapshot_id(ordinary) != canonical_snapshot_id(specialized)
    write_semantic_cache(copied, marked.header, parts, ext)
    assert read_sc(copied).header.reserved & FEATURE
    with pytest.raises(ValueError, match="discard"):
        write_public_cache(copied, marked.header, parts)


def test_history_cannot_be_attached_to_different_records(tmp_path):
    sc, scm = captured(tmp_path)
    _, b = candidate()
    source = replace(b.source, execution_history=capture_history([scm], sc.header, sc.records))
    with pytest.raises(ValueError, match="does not cover"):
        specialize_cache(source, "cortex-m4", b.lookup.layout)


def test_absent_or_other_cache_contract_rejected_before_local_proof():
    from scopt.memory_bl import chain_memory_public
    from scopt.memory_specialization import MemorySpecialization
    from tests.unit.test_memory_bl import compiled

    _, b, _, _ = compiled((True, False))
    with pytest.raises(ValueError, match="this SuperCache"):
        chain_memory_public(NS(), b)
    wrong = MemorySpecialization("other", b.source.header.runtime_signature, "synthetic")
    with pytest.raises(ValueError, match="this SuperCache"):
        chain_memory_public(NS(), replace(b, specialization=wrong))
