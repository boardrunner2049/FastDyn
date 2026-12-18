"""Compiler packaging plus optional V1-V24/V10 audit machinery.

:class:`ValidateAndPackage` takes a :class:`~scopt.manager.Candidate`, links it
(:class:`~scopt.link.NativeLinker`), writes the artifact files into a staging
directory under ``store/artifacts/``, performs linker/readback invariants, and
publishes it atomically.  It does not run the proof-oriented validators below;
those are invoked explicitly by ``scopt audit``.
:func:`optimize` runs the PassManager first.

Every check is one row of ``validation.json``::

    {"code": "V1", "check": "second_parser", "result": "pass|fail|skip", "detail": "..."}

Any ``fail`` row rejects the candidate. ``skip`` is used only where the check
does not apply (V9 for a candidate that moves units) or cannot be recorded in
the file it describes (V8 ``manifest``: MANIFEST.sha256 covers
validation.json, so the manifest is verified by :func:`publish` right before
the rename, and again by :func:`validate_artifact`).

Checks (§5.8; ``in`` = the input snapshot, ``out`` = the written artifact):

* **V1 structural** — ``out`` header equals ``in`` except ``checksum`` (and
  ``record_count`` when ``in`` had invalid records); QEMU would load it
  (``valid_header``/``load_records`` replicated by :mod:`scopt.formats.sc_records`);
  :func:`~scopt.formats.sc_records.structural_findings` is empty (``tb%64``,
  ``tc-tb``, disjoint intervals above ``ROUND_UP(prologue_end, 64)``, zero
  bytes outside the records, exact file size); ``max_end < code_size -
  host_page - 1024``; slot order (UnitId per slot) unchanged; the
  independent ``independent/scparse.py`` agrees on every header and
  record field.
* **V2 byte diff** — per unit, ``out[tc':end']`` differs from ``in[tc:end]``
  only inside the unit's declared fixup fields (unmoved units are identical).
* **V3 re-decode** — per moved unit, a capstone sweep of ``[0, pool_start)``
  at the new address gives the same tiling and mnemonics, and every
  reference resolves to the same semantic target (offset inside the code,
  own-struct offset, or the same absolute address). Two-sided: the re-import
  of ``out`` with the derived capture (V8) classifies every unit with the same
  sites/classes/fixups and the same status and reasons as ``in`` (0
  unexplained, 0 missing).
* **V4 range** — every fixup field of a moved unit decodes to its original
  absolute target (so the rel32/disp32 fits int32 and did not wrap); every
  live ``jmp_insn_offset`` field is 4-aligned in absolute address and zero;
  every pool start is 8-aligned in absolute address.
* **V5 identity** — the multiset of ``(UnitId, key, guest_hash, guest_size,
  icount, jmp_reset_offset, jmp_insn_offset)`` is unchanged and every unit's
  search data is byte-identical.
* **V6 recovery** — every recovery point unwinds (``GETPC_ADJ``) on the
  search data read back from ``out`` to its ``(insn, words)``; the re-import
  reports no ``recovery_mismatch``.
* **V7 compat** — runtime header fields copied; the input bundle and
  RuntimeIdentity are present, self-consistent (content ids), equal to the
  artifact's ``bundle.json``/``runtime_identity.json`` and agree with the
  header; ``supercache_flat`` is false; the loader requirement is v5.
* **V8 provenance** — the sidecar validates against
  ``artifact_sidecar.v1`` and is complete (ids, move map = the moved units,
  pinned list, one pipeline row per pass); the derived capture re-imports
  (:class:`~scopt.importer.import_cache.ImportCache`) to
  ``output_snapshot_id`` with every input-bound slot bound again; every
  CacheRegion validates.
* **V9 identity** — for a candidate that moves nothing:
  ``sha256(out cache.sc) == sha256(in cache.sc)`` when ``in`` is canonical;
  otherwise the row passes as ``identity_canonicalized`` with the dropped
  records.

V10 (:func:`validate_dynamic`) is a separate ledger stage that delegates to
the WP8 run harness (deploy oracle, launch, post-run proof).
"""

from __future__ import annotations

import json
import os
import pickle
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from functools import cache
from pathlib import Path
from typing import Any

from .analysis.locality import locality_sidecar
from .canon import canonical_json, content_id, hexaddr, sha256_id
from .decode.search import decode_search, is_pcrel, unwind
from .decode.x86 import Arena, extract_refs, sweep, tiles
from .helper_spec import captured_helper_spec
from .formats import artifact as A
from .formats.region_v1 import build_region, validate_region
from .formats.sc_records import (ScFile, ScFormatError, ScRecord, read_sc, sha256_sparse,
                                sparse_copy, structural_findings, write_sc)
from .ids import bundle_id as _bundle_id
from .ledger import Ledger, LedgerRow, utc_now
from .paths import fastdyn_root
from .link import LinkResult, NativeLinker, UnitLink, arena_limit

__all__ = [
    "Validation", "ValidateAndPackage", "PackageResult", "optimize", "validate_static",
    "validate_artifact", "validate_dynamic", "scparse_compare", "reimport", "SCPARSE",
    "VALIDATION_SCHEMA", "artifact_link", "Inspection",
]

VALIDATION_SCHEMA = "scopt.validation"
SCPARSE = Path(os.environ.get(
    "SCOPT_SCPARSE", Path(__file__).resolve().parents[1] / "independent/scparse.py"))
_NATIVE_PLANS = "native-plans.json"
NONE16 = 0xFFFF
_MAX_DETAIL = 8


# ---------------------------------------------------------------------------
# rows
# ---------------------------------------------------------------------------

class Validation:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.data: dict[str, Any] = {}

    def add(self, code: str, check: str, ok: bool | None, detail: str = "",
            reason: str | None = None, **extra: Any) -> bool:
        """Append one row. ``extra`` adds structured fields (e.g. V9 ``status`` and
        ``dropped``) next to the human ``detail``."""
        row = {"code": code, "check": check,
               "result": "skip" if ok is None else ("pass" if ok else "fail"),
               "detail": detail, **extra}
        if ok is False:
            row["reason"] = reason or check
        self.rows.append(row)
        return bool(ok)

    def fails(self) -> list[dict[str, Any]]:
        return [r for r in self.rows if r["result"] == "fail"]

    @property
    def accepted(self) -> bool:
        return not self.fails()

    def first_reason(self) -> str | None:
        f = self.fails()
        return None if not f else f"{f[0]['code']}:{f[0].get('reason', f[0]['check'])}"

    def codes(self) -> dict[str, str]:
        """``V1..V9`` -> pass | fail | skip (fail wins, then pass)."""
        out: dict[str, str] = {}
        for r in self.rows:
            cur = out.get(r["code"])
            res = r["result"]
            if cur == "fail" or (cur == "pass" and res == "skip"):
                continue
            out[r["code"]] = res
        return dict(sorted(out.items(), key=lambda kv: int(kv[0][1:])))

    def to_json(self, **extra: Any) -> dict[str, Any]:
        return {"schema": VALIDATION_SCHEMA, "version": 1,
                "verdict": "accepted" if self.accepted else "rejected",
                "codes": self.codes(), **extra, "rows": self.rows}


def _few(xs: Sequence[Any]) -> str:
    xs = list(xs)
    s = ", ".join(str(x) for x in xs[:_MAX_DETAIL])
    return s + (f" (+{len(xs) - _MAX_DETAIL} more)" if len(xs) > _MAX_DETAIL else "")


# ---------------------------------------------------------------------------
# second parser (V1)
# ---------------------------------------------------------------------------

class _NoGlobals(pickle.Unpickler):
    def find_class(self, module: str, name: str) -> Any:  # pragma: no cover - fail closed
        raise pickle.UnpicklingError(f"refusing global {module}.{name}")


def scparse_compare(path: str | os.PathLike, sc: ScFile, *,
                    script: str | os.PathLike | None = None, timeout_s: float = 600.0
                    ) -> tuple[bool, str]:
    """Run the independent ``scparse.py`` on ``path`` and compare with ``sc``.

    The script prints the header on its first line and pickles ``(code_addr,
    prologue_end, records)`` (plain dicts/ints; loaded with no globals allowed).
    """
    script = Path(script or SCPARSE).resolve()
    if not script.is_file():
        return False, f"second parser {script} not found"
    with tempfile.TemporaryDirectory(prefix="scopt-scparse-") as td:
        out = Path(td) / "recs.pickle"
        p = subprocess.run([sys.executable, "-I", str(script), os.path.abspath(path), str(out)],
                           cwd=td, capture_output=True, text=True, timeout=timeout_s)
        if p.returncode != 0 or not out.is_file():
            return False, f"scparse exit {p.returncode}: {p.stderr.strip()[-300:]}"
        with open(out, "rb") as f:
            code_addr, prol_end, recs = _NoGlobals(f).load()
    first = p.stdout.splitlines()[0].split() if p.stdout else []
    kv = dict(zip(first[0::2], first[1::2]))
    h = sc.header
    probs = []
    want = {"ver": str(h.version), "hsz": str(h.header_size), "code_size": hex(h.code_size),
            "code_addr": hex(h.code_address), "prologue_end": hex(h.prologue_end),
            "records": str(h.record_count), "sig": hex(h.runtime_signature),
            "host_page": str(h.host_page_size), "target_page_bits": str(h.target_page_bits),
            "tb_size": str(h.tb_size), "hdr_ck_ok": "True"}
    for k, v in want.items():
        if kv.get(k) != v:
            probs.append(f"header {k}: scparse {kv.get(k)} vs {v}")
    if code_addr != h.code_address or prol_end != h.prologue_end:
        probs.append("pickled header fields differ")
    if len(recs) != len(sc.record_bytes):
        probs.append(f"record count: scparse {len(recs)} vs {len(sc.record_bytes)}")
    for i, (r, raw) in enumerate(zip(recs, sc.record_bytes)):
        o = ScRecord.from_bytes(raw)
        mine = dict(i=i, tb=o.tb_offset, end=o.end_offset, tc=o.tc_offset, tcs=o.tc_size,
                    pc=o.pc, cs=o.cs_base, pa0=o.page_addr0, pa1=o.page_addr1, fl=o.flags,
                    cf=o.cflags, gs=o.guest_size, ic=o.icount, jr=tuple(o.jmp_reset_offset),
                    ji=tuple(o.jmp_insn_offset),
                    ok=sc.records[i] is not None if i < len(sc.records) else False)
        theirs = {k: (tuple(v) if isinstance(v, list) else v) for k, v in r.items()}
        if theirs != mine:
            diff = sorted(k for k in mine if theirs.get(k) != mine[k])
            probs.append(f"slot {i}: {diff}")
            if len(probs) > _MAX_DETAIL:
                break
    return (not probs), ("agrees on header and "
                         f"{len(recs)} records" if not probs else _few(probs))


# ---------------------------------------------------------------------------
# re-import (V3 two-sided, V6, V8)
# ---------------------------------------------------------------------------

def _snapshot_json(snapshot: Any) -> dict[str, Any]:
    p = getattr(snapshot, "path", None)
    if p and (Path(p) / "snapshot.json").is_file():
        return json.loads((Path(p) / "snapshot.json").read_text())
    return {}


def reimport(art_dir: str | os.PathLike, snapshot: Any, scms: Sequence[str] | None = None):
    """Import ``art_dir/cache.sc`` with its derived captures like the input was
    imported (same firmware/plugin options, the input's manifest, bundle and
    RuntimeIdentity; native files are not re-hashed). Returns the
    :class:`~scopt.importer.import_cache.ImportResult` (no store written).
    """
    from .importer.import_cache import ImportCache

    d = Path(art_dir)
    if scms is None:
        scms = [str(d / n) for n in A.derived_captures(d)]  # derive order, not name order
    meta = _snapshot_json(snapshot)
    opts = meta.get("options", {})
    sp = getattr(snapshot, "path", None)
    man = Path(sp) / "manifest.json" if sp and (Path(sp) / "manifest.json").is_file() else None
    bundle = dict(snapshot.bundle) if snapshot.bundle is not None else None
    ri = dict(snapshot.runtime) if snapshot.runtime is not None else None
    res = ImportCache(d / "cache.sc", list(scms), manifest=man,
                      bundle=bundle if man is not None else None, runtime_identity=ri,
                      firmware=opts.get("firmware"), plugin=opts.get("plugin"),
                      use_manifest_firmware=False, verify_files=False).run()
    if man is None and bundle is not None:
        # no manifest to verify the bundle against (synthetic inputs): the
        # regions still carry the input's bundle; V7 checks the bundle itself.
        res.regions = _regions(res, bundle, None if ri is None else ri.get("runtime_identity_id"))
    return res


def _regions(res: Any, bundle: Mapping[str, Any] | None, ri_id: str | None) -> list[dict]:
    snap = res.snapshot
    out = []
    for u in snap.units():
        uc = res.checks.get(u.slot)
        sb = {c.site.field_off: c.binding for c in uc.classified} if uc else {}
        out.append(build_region(
            u, snapshot_id=snap.snapshot_id, tb_size=snap.header.tb_size,
            page_bits=snap.header.target_page_bits, bundle=bundle, runtime_identity_id=ri_id,
            search_len=uc.search_len if uc else None, site_bindings=sb,
            helper_returns={c.ref: c.host_return_offset for c in uc.recovery_checks
                            if c.source == "helper_call"} if uc else None))
    return out


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _canonical_sha256(in_path: str | os.PathLike) -> str | None:
    """sha256 of ``write(read(in))`` (sc_records's identity writer, into a scratch
    directory; sparse). None when the input is not loadable at all."""
    from .formats.sc_records import identity_copy

    with tempfile.TemporaryDirectory(prefix="scopt-v9-") as td:
        try:
            return identity_copy(in_path, Path(td) / "canonical.sc").out_sha256
        except ScFormatError:
            return None

def _status(u: Any) -> str:
    if u.meta_status == "no_meta":
        return "no_meta"
    return "ok_relocatable" if u.reloc.relocatable else "pinned"


def _fixup_rows(u: Any) -> list[tuple]:
    return [(f.field_off, f.width, f.rule, int(f.site_kind), f.target_class, f.target_abs)
            for f in u.reloc.fixups]


def _classes(uc: Any) -> list[tuple[int, str]] | None:
    if uc is None:
        return None
    return sorted((c.site.field_off, c.cls) for c in uc.classified)


def _sem(v: int | None, tb_abs: int, tc_abs: int, code_len: int) -> tuple:
    if v is None:
        return ("none",)
    if tc_abs <= v < tc_abs + code_len:
        return ("code", v - tc_abs)
    if tb_abs <= v < tc_abs:
        return ("struct", v - tb_abs)
    return ("abs", v)


def _decode(u: Any, tc_abs: int, code: bytes, arena: Arena):
    end = u.pool_start if u.pool_start is not None else len(code)
    insns = sweep(code[:end], tc_abs)
    return insns, extract_refs(insns, arena)


def decode_compare(u: Any, link: UnitLink, code_address: int, code_size: int
                   ) -> tuple[list[str], dict[int, tuple[int, int]]]:
    """V3/V4 decode comparison of one moved unit. Returns ``(problems,
    {field_off: (old target, new target)})`` for reference fields."""
    arena = Arena(code_address, code_size)
    d = link.delta
    old_tc, new_tc = code_address + u.tc_offset, code_address + u.tc_offset + d
    old_tb, new_tb = code_address + u.tb_offset, code_address + u.tb_offset + d
    new_code = link.body[:u.tc_size]
    oi, orf = _decode(u, old_tc, u.code, arena)
    ni, nrf = _decode(u, new_tc, new_code, arena)
    probs = []
    if len(oi) != len(ni):
        probs.append(f"tiling: {len(oi)} vs {len(ni)} insns")
    for a, b in zip(oi, ni):
        if (a.address - old_tc, a.size, a.mnemonic, a.bad) != \
                (b.address - new_tc, b.size, b.mnemonic, b.bad):
            probs.append(f"insn @{a.address - old_tc}: {a.mnemonic}/{a.size} vs "
                         f"{b.mnemonic}/{b.size}")
            break
    if any(x.bad for x in ni):
        probs.append("bad instruction in the new code")
    om = {(r.field_addr - old_tc, r.kind): r for r in orf}
    nm = {(r.field_addr - new_tc, r.kind): r for r in nrf}
    if set(om) != set(nm):
        probs.append(f"reference sets differ: {_few(sorted(set(om) ^ set(nm)))}")
    targets: dict[int, tuple[int, int]] = {}
    for k in sorted(set(om) & set(nm)):
        a, b = om[k], nm[k]
        sa = _sem(a.value, old_tb, old_tc, u.tc_size)
        sb = _sem(b.value, new_tb, new_tc, u.tc_size)
        if sa != sb:
            probs.append(f"ref @{k[0]} ({k[1]}): {sa} vs {sb}")
        if a.value is not None and b.value is not None:
            targets[k[0]] = (a.value, b.value)
    return probs, targets


# ---------------------------------------------------------------------------
# static validation
# ---------------------------------------------------------------------------

def _native_projection(snapshot: Any, link: LinkResult, validation: Validation
                       ) -> tuple[dict[str, UnitLink], dict[str, Any]]:
    """Recheck native code, then project the equivalent original helper events for V2–V4."""
    extended = [unit for unit in link.units if unit.native_fragments and
                snapshot.unit(unit.uid).inline_start is None and
                not snapshot.unit(unit.uid).splice_applied]
    if not extended:
        return {}, {}
    from .analysis.api import ScopeRef
    from .analysis.native_callees import bind_native_image_bridge, prepare_native_images
    from .analysis.store import AnalysisStore
    from .importer.join import ImportRejected
    from .link import LinkError, relocate_unit
    from .model.native import HELPER_GRAPH_KIND, UDIV_KINDS, supports_tcg_integer_abi
    from .splice_layout import materialize_splices, verify_relaxed_branches
    from .validate_sym.native_inline import NativeInlineError, verify_fragment, verify_site
    from .validate_sym.program import certified_native_calls, program_of, world_of

    projected = {}
    spliced = {}
    errors = []
    stores = {}
    prepared_by_scope = {}
    code_address = snapshot.header.code_address

    @cache
    def pre_chain_input_id(store_key):
        return stores[store_key][1].pre_chain_input_id()

    for lu in extended:
        original = snapshot.unit(lu.uid)
        try:
            plain = relocate_unit(original, lu.new_tb_offset)
            body = bytearray(lu.body[:original.tc_size])
            start = original.tc_size
            last = -1
            is_splice = lu.native_fragments[0].splice is not None
            for call in lu.native_fragments:
                if is_splice != (call.splice is not None):
                    raise ValueError("mixed native island and splice certificates")
                if call.call_off < last:
                    raise ValueError("inline requests overlap or are out of order")
                last = call.continuation_off
                framed = call.splice is not None and call.splice.kind == "frame"
                helper_graph = call.splice is not None and call.splice.kind == HELPER_GRAPH_KIND
                is_udiv = call.splice is not None and call.splice.kind in UDIV_KINDS
                if is_udiv:
                    from .validate_sym.native_udiv import verify_udiv_variant

                    verify_udiv_variant(original, call, code_address)
                elif not framed and not helper_graph:
                    verify_site(original, call, code_address)
                immediate = bool(helper_graph and call.splice.selected_root and not call.splice.fixed_point_budget)
                store_key = (call.bridge_sha256, helper_graph, immediate)
                if store_key not in stores:
                    from .passes.host_inline import (BACKEND_REVISION, BRIDGE_VERSION,
                                                      POLICY_VERSION)

                    scope_key = (helper_graph, immediate)
                    if scope_key not in prepared_by_scope:
                        prepared_by_scope[scope_key] = prepare_native_images(
                            snapshot, backend_revision=BACKEND_REVISION,
                            bridge_version=BRIDGE_VERSION, policy_version=POLICY_VERSION,
                            bridge_sha256=None, trust_files=helper_graph, immediate_helpers=immediate,
                            authenticate_trusted=helper_graph)
                    native = bind_native_image_bridge(prepared_by_scope[scope_key], call.bridge_sha256)
                    analysis = AnalysisStore(snapshot, external_inputs={"native-images": native})
                    layout = analysis.get("envlayout", ScopeRef("snapshot", snapshot.snapshot_id)).value
                    if not layout["bound"] and not helper_graph:
                        raise ValueError("native validation needs the exact QEMU EnvLayout")
                    stores[store_key] = (analysis, native.value)
                analysis, _ = stores[store_key]
                rows = analysis.get("native-callees", ScopeRef("unit", lu.uid),
                                    min_version=2 if helper_graph else 1).value
                certified = next((row for row in rows if row.call.host_off == call.call_off), None)
                if certified is None:
                    raise ValueError("captured call site is absent from the native analysis")
                if certified.callee is None:
                    raise ValueError(f"{certified.reason}: {certified.detail}")
                if (certified.call.guest_pcs != call.guest_pcs or
                        certified.call.pool_slot_off != call.pool_slot_off or
                        certified.callee.image_id != call.image_id or
                        certified.callee.elf_address != call.elf_address or
                        certified.callee.image_offset != call.image_offset or
                        certified.callee.code != call.callee_code or
                        certified.callee.runtime_address != call.target_abs or
                        certified.callee.symbol != call.symbol):
                    raise ValueError("linked callee does not match its capture-bound native image")
                if certified.input_id != call.native_input_id:
                    # An older integer certificate may share its manifest with a
                    # plugin binding for which a frame chain is now discoverable.
                    if (helper_graph or (framed and call.splice.frame_chain)
                            or call.native_input_id != pre_chain_input_id(store_key)):
                        raise ValueError("native input digest does not match the bound images")
                if helper_graph:
                    from .validate_sym.native_helper_graph import verify_helper_graph_splice

                    verify_helper_graph_splice(original, call, code_address)
                    expected_chain = certified.callee.frame_chain
                    if call.splice.helper_tables:
                        from .analysis.helper_jump_table import read_helper_tables

                        if call.splice.helper_tables != read_helper_tables(certified.callee):
                            raise ValueError("specialized helper switch differs from the captured ELF")
                        expected_chain = ()
                    elif call.splice.selected_root:
                        from .validate_sym.selected_helper import selected_frame_chain
                        expected_chain = selected_frame_chain(call, expected_chain)
                    if (call.splice.frame_chain != expected_chain
                            or certified.callee.role != "qemu"
                            or certified.callee.abi != "sysv-amd64"):
                        raise ValueError("trusted helper graph differs from the captured QEMU image")
                elif framed:
                    if call.splice.frame_chain != certified.callee.frame_chain:
                        raise ValueError("nested frame bodies differ from the bound executable")
                    if (certified.callee.role != "plugin" or certified.callee.abi != "sysv-amd64" or
                            certified.call.call_class != "plugin" or certified.call.helper_flags != 0 or
                            certified.callee.tcg_typemask != 400):
                        raise ValueError("framed splice does not match the captured plugin ABI")
                elif is_udiv:
                    from .validate_sym.native_udiv import is_udiv_binding

                    if not is_udiv_binding(certified):
                        raise ValueError("UDIV does not match the bound helper ABI")
                elif (certified.callee.role != "qemu" or
                      not supports_tcg_integer_abi(certified.callee.tcg_typemask)):
                    raise ValueError("linked callee does not match the captured integer helper ABI")
                if call.splice is not None:
                    if call.tcg_typemask != certified.callee.tcg_typemask:
                        raise ValueError("splice must match the captured helper signature")
                    continue
                expected_call = (b"\xe9" + (start - call.call_off - 5).to_bytes(4, "little", signed=True)
                                 + b"\x90" * (len(call.call_bytes) - 5))
                if body[call.call_off:call.continuation_off] != expected_call:
                    raise ValueError("linked call does not jump to its certified island")
                end = start + len(call.fragment.code)
                verify_fragment(call, lu.body[start:end], island_start=start)
                start = end
                body[call.call_off:call.continuation_off] = plain.body[
                    call.call_off:call.continuation_off]
            if is_splice:
                materialized = materialize_splices(original, lu.native_fragments, code_address)
                placed = relocate_unit(materialized, lu.new_tb_offset)
                if (placed.body, placed.record, tuple(sorted(placed.patched))) != (
                        lu.body, lu.record, tuple(sorted(lu.patched))):
                    raise ValueError("linked splice bytes, record or fixup fields differ from the proof")
                if any(call.splice.branches for call in lu.native_fragments):
                    tc = code_address + materialized.tc_offset
                    exec_end = materialized.pool_start or materialized.ldst_end
                    verify_relaxed_branches(lu.native_fragments, materialized.code, tc, materialized.sites,
                                            sweep(materialized.code[:exec_end], tc))
                abstract = certified_native_calls(program_of(original, world_of(snapshot)),
                                                  plain.body[:original.tc_size], lu.delta,
                                                  lu.native_fragments)
                projected[lu.uid] = replace(plain, body=abstract.code + plain.body[original.tc_size:])
                spliced[lu.uid] = materialized
                continue
            out_record = ScRecord.from_bytes(lu.record)
            if start != out_record.tc_size:
                raise ValueError("certified islands do not cover the enlarged code")
            expected_fields = tuple((f.field_off, f.width) for f in original.reloc.fixups
                                    if not any(c.call_off <= f.field_off < c.continuation_off
                                               for c in lu.native_fragments))
            if tuple(sorted(lu.patched)) != tuple(sorted(expected_fields if lu.moved else ())):
                raise ValueError("remaining linked fixup fields differ")
            projected_program = certified_native_calls(
                program_of(original, world_of(snapshot)), bytes(body), lu.delta, lu.native_fragments)
            body = projected_program.code + lu.body[start:]
            projected[lu.uid] = replace(lu, body=bytes(body), patched=plain.patched)
        except (NativeInlineError, ImportRejected, LinkError, ValueError, OSError, OverflowError) as exc:
            errors.append(f"{lu.uid}: {getattr(exc, 'reason', 'native_correspondence')}: {exc}")
    validation.add("V24", "native_correspondence", not errors, _few(errors) or
                   f"verified native correspondence in {len(extended)} units ({len(spliced)} spliced)")
    return projected, spliced


def _ordinary_exit_projection(snapshot: Any, link: LinkResult, validation: Validation):
    """Reconstruct the only allowed difference from the original captured return."""
    from .link import capture_join, relocate_unit
    from .ordinary_exit import capture, retired_slots, retire, targets

    changed = [(lu, retired_slots(snapshot.unit(lu.uid).record, lu.record)) for lu in link.units]
    changed = [(lu, slots) for lu, slots in changed if slots]
    if not changed:
        return {}, {}
    try:
        join = capture_join(snapshot)
        epilogue, tb_ret = capture(snapshot, join)
        ca = snapshot.header.code_address
        entries = targets(snapshot.units(), ca)
    except (OSError, ValueError) as exc:
        validation.add("V12", "ordinary_exit_boundary", False, str(exc))
        return {}, {}
    projected, verified = {}, {}
    for lu, slots in changed:
        u = snapshot.unit(lu.uid)
        try:
            binding = join.slots[u.slot]
            if not binding.bound or lu.moved or lu.patched:
                raise ValueError("ordinary exit must be bound and retain the original native placement")
            new, chunk = retire(u, binding.chunk, slots, ca, epilogue, tb_ret, entries)
            if (new, chunk.record) != (lu.body, lu.record):
                raise ValueError("output changes more than the certified ordinary direct exits")
            from .validate_ordinary_exit import verify_boundary

            observed = lu.retired_exit_chunk or replace(chunk, slot=lu.slot)
            verify_boundary(u, binding.chunk, lu.body, lu.record, replace(observed, slot=u.slot),
                            slots, ca, epilogue, tb_ret)
            verified[lu.uid] = replace(chunk, slot=lu.slot)
            projected[lu.uid] = relocate_unit(u, u.tb_offset)
            validation.add("V12", f"ordinary_exit_boundary:{lu.uid}", True,
                           f"{len(slots)} same-placement null-TB dispatch returns preserve guest effects")
        except (KeyError, ValueError, OverflowError) as exc:
            validation.add("V12", f"ordinary_exit_boundary:{lu.uid}", False, str(exc))
    return projected, verified


def validate_static(snapshot: Any, link: LinkResult, art_dir: str | os.PathLike, *,
                    sidecar: Mapping[str, Any] | None,
                    expected_pinned: Sequence[Mapping[str, Any]] | None = None,
                    expected_passes: int | None = None,
                    scparse: str | os.PathLike | None = None
                    ) -> tuple[Validation, Any]:
    """Run V1-V9 on the files in ``art_dir``. Returns ``(validation, reimport result)``."""
    v = Validation()
    art = Path(art_dir)
    in_units = {u.uid: u for u in snapshot.units()}
    h_in = snapshot.header
    out_path = art / "cache.sc"
    t0 = time.monotonic()

    # ---- V1 structural ------------------------------------------------------
    out = read_sc(out_path)
    hdr_fields = [k for k in h_in.__dataclass_fields__
                  if k not in ("checksum", "record_count", "version", "reserved")]
    diff = [k for k in hdr_fields if getattr(out.header, k) != getattr(h_in, k)]
    v.add("V1", "header_equal", not diff,
          "all header fields except checksum/record_count/version/features equal"
          if not diff else _few(diff))
    v.add("V1", "canonical_version", out.header.version == 7 and out.header.reserved == 0,
          f"version={out.header.version} features={out.header.reserved:#x}")
    canonical_in = len(snapshot.units()) == h_in.record_count
    rc_ok = out.header.record_count == len(link.units) and (
        not canonical_in or out.header.record_count == h_in.record_count)
    v.add("V1", "record_count", rc_ok,
          f"{out.header.record_count} records (input header {h_in.record_count}, "
          f"{len(snapshot.units())} valid)")
    v.add("V1", "header_valid", out.loadable, _few(out.header_problems) or "valid_header ok")
    v.add("V1", "records_valid", out.loadable and not out.skipped and
          len(out.valid_slots) == len(link.units),
          f"{len(out.valid_slots)}/{len(link.units)} records pass load_records" +
          (f"; skipped {_few([(s.slot, s.reason) for s in out.skipped])}" if out.skipped else ""))
    sf = structural_findings(out) if out.loadable else []
    v.add("V1", "canonical", out.loadable and not sf,
          "tb%64, tc-tb, disjoint, >= prologue, zero outside records, exact size"
          if not sf else _few([f"{f.code} {f.detail}" for f in sf]))
    lim = arena_limit(h_in)
    v.add("V1", "max_end_bound", out.max_end < lim,
          f"max_end {out.max_end:#x} < code_size - host_page - 1024 = {lim:#x}")
    out_uids = out.unit_ids() if out.loadable else []
    in_uids = [u.uid for u in snapshot.units()]
    v.add("V1", "slot_order", out_uids == in_uids,
          f"{len(out_uids)} units in input slot order" if out_uids == in_uids else
          "UnitId order differs")
    rec_eq = out.loadable and [out.record_bytes[i] for i in out.valid_slots] == \
        [u.record for u in link.units] and \
        [out.bodies[i] for i in out.valid_slots] == [u.body for u in link.units]
    v.add("V1", "written_equals_linked", rec_eq, "records and arena bytes read back equal "
          "the linker output")
    ok2, det2 = scparse_compare(out_path, out, script=scparse)
    v.add("V1", "second_parser", ok2, det2)

    projections, spliced = _native_projection(snapshot, link, v)
    retired_projected, retired_checked = _ordinary_exit_projection(snapshot, link, v)
    projections.update(retired_projected)

    # ---- V2 byte diff -------------------------------------------------------
    bad2 = []
    for linked in link.units:
        lu = projections.get(linked.uid, linked)
        u = in_units[lu.uid]
        old = u.code + u.search
        if len(old) != len(lu.body):
            bad2.append(f"{lu.uid}: length")
            continue
        if not lu.moved:
            if old != lu.body:
                bad2.append(f"{lu.uid}: unmoved unit changed")
            continue
        declared = sorted((f.field_off, f.width) for f in u.reloc.fixups)
        if sorted(lu.patched) != declared:
            bad2.append(f"{lu.uid}: patched fields != declared fixups")
        allowed = bytearray(len(old))
        for off, w in declared:
            allowed[off:off + w] = b"\x01" * w
        diffs = [i for i, (a, b) in enumerate(zip(old, lu.body)) if a != b and not allowed[i]]
        if diffs:
            bad2.append(f"{lu.uid}: bytes differ outside fixups at {diffs[:4]}")
    nmoved = sum(1 for lu in link.units if lu.moved)
    v.add("V2", "byte_diff", not bad2,
          f"{nmoved} moved units differ only in declared fixup fields; "
          f"{len(link.units) - nmoved} unmoved units byte-identical" if not bad2 else _few(bad2))

    # ---- V3 / V4 decode -----------------------------------------------------
    ca, cs = h_in.code_address, h_in.code_size
    bad3, bad4 = [], []
    nfix = 0
    for linked in link.units:
        lu = projections.get(linked.uid, linked)
        if not lu.moved:
            continue
        u = in_units[lu.uid]
        probs, targets = decode_compare(u, lu, ca, cs)
        bad3 += [f"{lu.uid} {p}" for p in probs]
        for f in u.reloc.fixups:
            nfix += 1
            t = targets.get(f.field_off)
            if t is None:
                bad4.append(f"{lu.uid} fixup @{f.field_off}: no decoded reference")
            elif f.rule == "rel_minus_delta" and t[0] != t[1]:
                bad4.append(f"{lu.uid} fixup @{f.field_off}: target {t[0]:#x} -> {t[1]:#x}")
            elif f.rule == "abs_plus_delta" and t[1] != t[0] + lu.delta:
                bad4.append(f"{lu.uid} fixup @{f.field_off}: abs {t[0]:#x} -> {t[1]:#x}")
    v.add("V3", "redecode", not bad3,
          f"{nmoved} moved units: same tiling, mnemonics and semantic targets" if not bad3
          else _few(bad3))
    v.add("V4", "fixup_targets", not bad4,
          f"{nfix} fixup fields of moved units decode to their original targets (int32)"
          if not bad4 else _few(bad4))
    bad4b = []
    for lu in link.units:
        u = spliced.get(lu.uid, in_units[lu.uid])
        rec = ScRecord.from_bytes(lu.record)
        tc_abs = ca + rec.tc_offset
        for off in rec.jmp_insn_offset:
            if off == NONE16:
                continue
            if (tc_abs + off) % 4 or lu.body[off:off + 4] != b"\0\0\0\0":
                bad4b.append(f"{lu.uid} goto_tb field @{off}")
        if u.pool_start is not None and (tc_abs + u.pool_start) % 8:
            bad4b.append(f"{lu.uid} pool @{u.pool_start} not 8-aligned")
    v.add("V4", "goto_tb_and_pool_alignment", not bad4b,
          "goto_tb fields 4-aligned and zero; pools 8-aligned" if not bad4b else _few(bad4b))

    # ---- V5 identity --------------------------------------------------------
    def ident(uid: str, rec: ScRecord) -> tuple:
        return (uid, rec.page_addr0, rec.page_addr1, rec.flags, rec.cs_base, rec.cflags,
                rec.guest_hash, rec.guest_size, rec.icount, tuple(rec.jmp_reset_offset),
                tuple(rec.jmp_insn_offset))
    mi = Counter(ident(u.uid, ScRecord.from_bytes(retired_checked.get(u.uid, spliced.get(u.uid, u)).record))
                 for u in snapshot.units())
    mo = Counter(ident(uid, out.records[i]) for uid, i in zip(out_uids, out.valid_slots))
    v.add("V5", "unit_multiset", mi == mo,
          f"{sum(mo.values())} units, no add or drop" if mi == mo else
          f"added {_few(list((mo - mi).elements())[:3])} dropped "
          f"{_few(list((mi - mo).elements())[:3])}")
    bad5 = [lu.uid for lu in link.units
            if lu.body[ScRecord.from_bytes(lu.record).tc_size:] !=
            spliced.get(lu.uid, in_units[lu.uid]).search]
    search_evidence = ("search data matches checked offsets and original guest words" if spliced
                       else "search data byte-identical for every unit")
    v.add("V5", "search_data", not bad5, _few(bad5) if bad5 else search_evidence)

    # ---- V6 recovery --------------------------------------------------------
    bad6 = []
    npts = 0
    for lu in link.units:
        u = spliced.get(lu.uid, in_units[lu.uid])
        if not u.recovery:
            continue
        rec = ScRecord.from_bytes(lu.record)
        removed = {call.continuation_off for call in lu.native_fragments if call.splice is None}
        try:
            rows = decode_search(lu.body[rec.tc_size:], u.icount, is_pcrel(rec.cflags), pc=rec.pc)
        except ValueError as e:
            bad6.append(f"{lu.uid}: search {e}")
            continue
        for p in u.recovery:
            if p.source == "helper_call" and p.host_return_offset in removed:
                continue
            npts += 1
            got = unwind(rows, p.host_return_offset)
            if got is None or got[0] != p.insn or tuple(got[1]) != tuple(p.words):
                bad6.append(f"{lu.uid} {p.id} @{p.host_return_offset}: {got} != "
                            f"({p.insn}, {tuple(p.words)})")
    v.add("V6", "unwind", not bad6,
          f"{npts} recovery points unwind to their insn at the new placement" if not bad6
          else _few(bad6))

    # ---- V7 compat ----------------------------------------------------------
    rt = ("runtime_signature", "code_address", "code_size", "prologue_end", "tb_size",
          "target_page_bits", "host_page_size")
    d7 = [k for k in rt if getattr(out.header, k) != getattr(h_in, k)]
    v.add("V7", "runtime_fields_copied", not d7, _few(d7) or ", ".join(rt))
    b, ri = snapshot.bundle, snapshot.runtime
    b_ok = b is not None and b.get("bundle_id") == _bundle_id(b)
    v.add("V7", "bundle", b_ok, f"bundle_id {None if b is None else b.get('bundle_id')}"
          if b is not None else "the input snapshot has no bundle", "identity_missing:bundle")
    ri_ok = ri is not None and ri.get("runtime_identity_id") == content_id(
        ri, "runtime_identity_id")
    v.add("V7", "runtime_identity", ri_ok,
          f"runtime_identity_id {None if ri is None else ri.get('runtime_identity_id')}"
          if ri is not None else "the input snapshot has no RuntimeIdentity",
          "identity_missing:runtime_identity")
    if ri is not None:
        hd = []
        for k in ("runtime_signature", "code_address", "code_size", "prologue_end"):
            if ri.get(k) is not None and ri.get(k) != hexaddr(getattr(out.header, k)):
                hd.append(k)
        for k in ("tb_size", "host_page_size", "target_page_bits"):
            if ri.get(k) is not None and ri.get(k) != getattr(out.header, k):
                hd.append(k)
        v.add("V7", "runtime_identity_matches_header", not hd, _few(hd) or "agree")
        v.add("V7", "supercache_flat", ri.get("supercache_flat") is False,
              f"supercache_flat={ri.get('supercache_flat')!r}", "unsupported_flat")
    copies = []
    for name, doc in (("bundle.json", b), ("runtime_identity.json", ri)):
        p = art / name
        if doc is None:
            continue
        if not p.is_file() or p.read_bytes() != canonical_json(dict(doc)) + b"\n":
            copies.append(name)
    v.add("V7", "identity_files", not copies and b is not None and ri is not None,
          "bundle.json and runtime_identity.json equal the input's" if not copies
          else _few(copies))
    lr = None if sidecar is None else sidecar.get("loader_requirement")
    v.add("V7", "loader_requirement", sidecar is None or lr == "qemu-sc-v7", str(lr))

    # ---- V8 provenance ------------------------------------------------------
    out_sid = out.snapshot_id() if out.loadable else None
    res = None
    try:
        res = reimport(art, snapshot)
    except Exception as e:  # ImportRejected or a parse error: fail closed
        v.add("V8", "reimport", False, f"{type(e).__name__}: {e}", "reimport_failed")
    if res is not None:
        sid_ok = res.snapshot.snapshot_id == out_sid
        v.add("V8", "reimport_snapshot_id", sid_ok, f"{res.snapshot.snapshot_id}")
        in_meta = _snapshot_json(snapshot)
        in_bound = in_meta.get("capture", {}).get("binding", {}).get("bound")
        if in_bound is None:
            in_bound = sum(1 for u in snapshot.units() if u.meta_status != "no_meta")
        out_bound = res.join.histogram().get("bound", 0)
        v.add("V8", "reimport_binding", out_bound == in_bound,
              f"{out_bound} slots bound by the derived capture (input {in_bound})")
        bad8 = []
        bad3b = []
        bad6b = []
        details = getattr(snapshot, "details", {}) or {}
        by_link_uid = link.by_uid()
        for u2 in res.snapshot.units():
            u = in_units.get(u2.uid)
            if u is None:
                bad8.append(f"{u2.uid}: not in input")
                continue
            if (_status(u2), u2.reloc.reasons, u2.origin) != (_status(u), u.reloc.reasons,
                                                              u.origin):
                bad8.append(f"{u2.uid}: {_status(u)}{list(u.reloc.reasons)} -> "
                            f"{_status(u2)}{list(u2.reloc.reasons)}")
            expected_inline = by_link_uid[u.uid].native_fragments
            if u2.native_fragments != expected_inline:
                bad8.append(f"{u2.uid}: reimported native provenance differs")

            if u.uid in retired_checked:
                expected = retired_checked[u.uid]
                binding = res.join.slots.get(u2.slot)
                actual = binding.chunk if binding is not None and binding.bound else None
                if actual is None or replace(actual, source=None) != expected:
                    bad8.append(f"{u2.uid}: ordinary-exit SCM metadata differs")
                if any(getattr(u2, name) != getattr(u, name) for name in (
                        "insns", "ldst", "pool", "pool_start", "body_end", "ldst_end", "recovery", "search")):
                    bad8.append(f"{u2.uid}: ordinary-exit guest geometry or recovery differs")
                continue

            if u.uid in spliced:
                from .splice_layout import splice_group_offsets

                expected = spliced[u.uid]
                linked = by_link_uid[u.uid]
                mu = splice_group_offsets(expected_inline)
                if not u2.splice_applied or any(getattr(u2, k) != getattr(expected, k) for k in
                        ("insns", "ldst", "opmarks", "pool_start", "body_end", "ldst_end",
                         "recovery", "static_exits")):
                    bad8.append(f"{u2.uid}: reimported splice coordinates differ")
                expected_fixups = [(*row[:5], row[5] + linked.delta
                                     if row[2] == "abs_plus_delta" and row[5] is not None
                                     else row[5]) for row in _fixup_rows(expected)]
                if _fixup_rows(u2) != expected_fixups:
                    bad3b.append(f"{u2.uid}: remapped fixups differ")
                ci, co = _classes(details.get(u.uid)), _classes(res.checks.get(u2.slot))
                if ci is not None:
                    from .model.native import GUARDED_UDIV_KINDS

                    # A guarded original CALL retains its pointer-pool field at
                    # the end of the new body. Every other replaced field retires.
                    fallback_fields = {call.call_off + 2: mu(call.continuation_off) - 4
                                       for call in expected_inline if call.splice.kind in GUARDED_UDIV_KINDS}
                    mapped = [(mu.field(off), cls) for off, cls in ci if not mu.contains(off)]
                    mapped.extend((fallback_fields[off], cls) for off, cls in ci if off in fallback_fields)
                    if sorted(mapped) != (co or []):
                        bad3b.append(f"{u2.uid}: remapped site classes differ")
                continue

            added_inline = expected_inline if u.inline_start is None and not u.splice_applied else ()

            def original_field(off: int) -> bool:
                return off < u.tc_size and not any(
                    call.call_off <= off < call.continuation_off for call in added_inline)

            if _fixup_rows(u2) != [row for row in _fixup_rows(u) if original_field(row[0])]:
                bad3b.append(f"{u2.uid}: fixups differ")
            ci, co = _classes(details.get(u.uid)), _classes(res.checks.get(u2.slot))
            if ci is not None and ([row for row in ci if original_field(row[0])] !=
                                   [row for row in co or () if original_field(row[0])]):
                bad3b.append(f"{u2.uid}: retained site classes differ")
            if any(r.startswith("recovery_mismatch") for r in u2.reloc.reasons):
                bad6b.append(u2.uid)
        v.add("V8", "reimport_status", not bad8,
              f"{len(res.snapshot.units())} units keep status, reasons and origin"
              if not bad8 else _few(bad8))
        v.add("V3", "two_sided_reimport", not bad3b and not bad8,
              "re-import of the new placement: same classified sites and fixups, 0 new "
              "unexplained/missing references" if not (bad3b or bad8) else _few(bad3b + bad8))
        v.add("V6", "reimport_recovery", not bad6b,
              "no recovery_mismatch on re-import" if not bad6b else _few(bad6b))
        rbad = [r["members"][0]["unit"] for r in res.regions if validate_region(r)]
        v.add("V8", "regions_valid", not rbad,
              f"{len(res.regions)} CacheRegion v1 rows validate" if not rbad else _few(rbad))
    if sidecar is not None:
        errs = A.sidecar_errors(sidecar)
        v.add("V8", "sidecar_schema", not errs, _few(errs) or "artifact_sidecar.v1")
        comp = []
        if sidecar.get("x_helper_spec", False) != captured_helper_spec(snapshot.run_info):
            comp.append("x_helper_spec")
        if sidecar.get("input_snapshot_id") != snapshot.snapshot_id:
            comp.append("input_snapshot_id")
        if sidecar.get("output_snapshot_id") != out_sid:
            comp.append("output_snapshot_id")
        if b is not None and sidecar.get("bundle_id") != b.get("bundle_id"):
            comp.append("bundle_id")
        if ri is not None and sidecar.get("runtime_identity_id") != ri.get("runtime_identity_id"):
            comp.append("runtime_identity_id")
        if sidecar.get("move_map") != link.move_map():
            comp.append("move_map")
        if expected_pinned is not None and sidecar.get("pinned") != list(expected_pinned):
            comp.append("pinned")
        if expected_passes is not None and len(sidecar.get("pipeline", ())) != expected_passes:
            comp.append("pipeline")
        v.add("V8", "sidecar_complete", not comp, _few(comp) or
              "ids, move map, pinned units and pipeline rows present and consistent")
    v.add("V8", "manifest", None, "MANIFEST.sha256 covers validation.json; it is verified at "
          "publish (before the rename) and by `scopt audit`")

    # ---- V9 identity --------------------------------------------------------
    out_sha = sha256_sparse(out_path)
    v.data["out_sha256"] = out_sha
    if nmoved or retired_checked:
        v.add("V9", "identity_sha256", None,
              f"nonidentity candidate: {nmoved} moved units and {len(retired_checked)} checked exit units")
    else:
        sp = getattr(snapshot, "path", None)
        in_path = Path(sp) / "cache.sc" if sp else None
        if in_path is None or not in_path.is_file():
            v.add("V9", "identity_sha256", False, "input cache.sc not available",
                  "input_unavailable")
        else:
            sc_in = read_sc(in_path)
            fin = structural_findings(sc_in)
            in_sha = sha256_sparse(in_path)
            v.data["in_sha256"] = in_sha
            if not fin:
                v.add("V9", "identity_sha256", in_sha == out_sha,
                      f"sha256 {out_sha} {'==' if in_sha == out_sha else '!='} input {in_sha}",
                      "identity_sha256_mismatch", status="identity" if in_sha == out_sha
                      else "fail", in_sha256=in_sha, out_sha256=out_sha)
            else:
                # Not canonical: the identity output is the input as QEMU loads it
                # (invalid records dropped, the rest packed in slot order). Compare
                # with an independent canonical rewrite of the input.
                dropped = [{"slot": s.slot, "reason": s.reason} for s in sc_in.skipped]
                canon_sha = _canonical_sha256(in_path)
                ok9 = canon_sha is not None and canon_sha == out_sha
                v.add("V9", "identity_sha256", ok9,
                      "identity_canonicalized: input not canonical "
                      f"({_few(sorted({f.code for f in fin}))}); dropped "
                      f"{[(d['slot'], d['reason']) for d in dropped]}; output "
                      f"{'==' if ok9 else '!='} the canonical rewrite of the input "
                      f"({canon_sha})", "identity_canonicalized_mismatch",
                      status="identity_canonicalized" if ok9 else "fail", dropped=dropped,
                      findings=sorted({f.code for f in fin}), in_sha256=in_sha,
                      out_sha256=out_sha, canonical_sha256=canon_sha)
    v.data["seconds"] = round(time.monotonic() - t0, 3)
    v.data["output_snapshot_id"] = out_sid
    return v, res


# ---------------------------------------------------------------------------
# package
# ---------------------------------------------------------------------------

@dataclass
class PackageResult:
    status: str  # published | rejected
    candidate_id: str
    reason: str | None = None
    artifact_id: str | None = None
    artifact_dir: str | None = None
    publish_status: str | None = None  # created | exists
    rejection_path: str | None = None
    validation: Validation | None = None
    link: LinkResult | None = None
    output_snapshot_id: str | None = None
    ledger: tuple[LedgerRow, ...] = ()
    candidate: Any = field(default=None, repr=False)
    output_snapshot: Any = field(default=None, repr=False)

    @property
    def published(self) -> bool:
        return self.status == "published"

    def to_json(self) -> dict[str, Any]:
        return {"status": self.status, "candidate_id": self.candidate_id, "reason": self.reason,
                "artifact_id": self.artifact_id, "artifact_dir": self.artifact_dir,
                "publish_status": self.publish_status, "rejection_path": self.rejection_path,
                "output_snapshot_id": self.output_snapshot_id,
                "validation": None if self.validation is None else self.validation.codes(),
                "link": None if self.link is None else self.link.to_json()}


def _pinned_rows(candidate: Any, link: LinkResult) -> list[dict[str, Any]]:
    rows = {r["unit"]: list(r["reasons"]) for r in candidate.pinned()}
    for f in link.rollbacks:
        rows.setdefault(f.uid, []).append(f"failed:{f.reason}")
    order = {u.uid: i for i, u in enumerate(candidate.working_set.units())}
    return [{"unit": k, "reasons": v} for k, v in sorted(rows.items(), key=lambda kv: order[kv[0]])]


def _compiler_snapshot(snapshot: Any, link: LinkResult, header: Any, snapshot_id: str,
                       path: str | os.PathLike) -> Any:
    """In-memory output model for a following compiler stage; no reimport."""
    from .formats.sc_records import ScRecord
    from .model.cache_snapshot import CacheSnapshot

    units = []
    for linked in link.units:
        source = linked.native_unit or snapshot.unit(linked.uid)
        record = ScRecord.from_bytes(linked.record)
        code = linked.body[:record.tc_size]
        search = linked.body[record.tc_size:record.end_offset - record.tc_offset]
        units.append(replace(
            source, slot=linked.slot, record=linked.record, tb_offset=record.tb_offset,
            tc_offset=record.tc_offset, tc_size=record.tc_size, end_offset=record.end_offset,
            code=code, search=search,
            content_hash=sha256_id(linked.record + code + search)))
    return CacheSnapshot(
        snapshot_id, header, header.to_bytes(), tuple(units), runtime=snapshot.runtime,
        bundle=snapshot.bundle, capture_level=snapshot.capture_level,
        run_info=snapshot.run_info, regions=snapshot.regions, details=snapshot.details,
        firmware_regions=getattr(snapshot, "firmware_regions", ()), path=os.fspath(path))


class Inspection:
    """The ``inspected`` stage (§5.9) of one input snapshot, for one optimize invocation.

    The snapshot's units as imported and classified by the WP7 cross-check
    (re-run when the snapshot was opened). The per-unit rows (verdict = the
    unit status, reason = its pin reasons, evidence_ref = the SnapshotId) are
    emitted **once** per invocation: into the ledger of the first candidate
    packaged with this object. Every candidate gets its own artifact-level row,
    whose ``counts`` field holds the status tallies::

        {"units": n, "ok_relocatable": a, "pinned": b, "no_meta": c}

    and whose verdict is ``pass`` (every unit ``ok_relocatable``), ``partial``
    (some units are pinned or ``no_meta``: they stay put) or ``fail`` (no unit).
    Pass one object to every :class:`ValidateAndPackage` of the same snapshot
    in one invocation (:func:`optimize` does this for its candidate).
    """

    STATUSES = ("ok_relocatable", "pinned", "no_meta")

    def __init__(self, snap: Any):
        self.snapshot_id = snap.snapshot_id
        self.units: list[tuple[str, str, str]] = []
        status = getattr(snap, "status", None)
        if status is not None and hasattr(snap, "units"):
            for u in snap.units():
                reasons = getattr(getattr(u, "reloc", None), "reasons", ()) or ()
                self.units.append((u.uid, status(u.uid), ",".join(reasons)))
        self.available = status is not None
        self.emitted_into: str | None = None  # candidate id whose ledger has the unit rows

    def counts(self) -> dict[str, int]:
        c = Counter(st for _, st, _ in self.units)
        out = {"units": len(self.units)}
        out.update({k: c.get(k, 0) for k in self.STATUSES})
        out.update({k: v for k, v in sorted(c.items()) if k not in self.STATUSES})
        return out

    def verdict(self) -> str:
        c = self.counts()
        if not c["units"]:
            return "fail"
        return "pass" if c["ok_relocatable"] == c["units"] else "partial"

    def emit(self, ledger: Ledger, candidate_id: str) -> None:
        if not self.available:
            return
        if self.emitted_into is None:
            for uid, st, reasons in self.units:
                ledger.emit("unit", uid, "inspected", st, reasons, self.snapshot_id)
            self.emitted_into = candidate_id
        c = self.counts()
        units_note = ("unit rows in this ledger" if self.emitted_into == candidate_id else
                      f"unit rows in the ledger of {self.emitted_into}")
        ledger.emit("artifact", candidate_id, "inspected", self.verdict(),
                    f"input {self.snapshot_id}: {c['units']} units, " + ", ".join(
                        f"{k} {v}" for k, v in sorted(c.items()) if k != "units")
                    + f"; {units_note}", self.snapshot_id, counts=c)


class ValidateAndPackage:
    """Link, check the emitted cache against the linker output, and publish or reject."""

    def __init__(self, candidate: Any, store: str | os.PathLike, *,
                 scparse: str | os.PathLike | None = None, clock=utc_now,
                 join_result: Any = None, inspection: "Inspection | None" = None,
                 profiles: Iterable[Any] = ()):
        self.candidate = candidate
        self.profiles = tuple(profiles)  # for the x_locality model (WP11)
        self.store = Path(store)
        self.scparse = scparse
        self.ledger = Ledger(candidate.ledger, clock=clock)
        self.join_result = join_result
        snap = candidate.working_set.base
        if inspection is not None and inspection.snapshot_id != snap.snapshot_id:
            raise ValueError(f"inspection of {inspection.snapshot_id} given for a candidate "
                             f"of {snap.snapshot_id}")
        self.inspection = inspection

    def _reject(self, reason: str, *, link: LinkResult | None = None,
                validation: Validation | None = None, extra: Mapping[str, Any] | None = None,
                supersedes: LedgerRow | None = None) -> PackageResult:
        c = self.candidate
        ev = None if validation is None else sha256_id(canonical_json(validation.to_json()))
        row_reason = reason
        if supersedes is not None:
            row_reason = f"{reason}; supersedes accepted:pass@{supersedes.ts}"
        self.ledger.emit("artifact", c.candidate_id, "accepted", "fail", row_reason, ev)
        doc = {"candidate_id": c.candidate_id, "input_snapshot_id": c.input_snapshot_id,
               "reason": reason, "pipeline_name": c.pipeline.name,
               "pipeline": c.pipeline_provenance(),
               "ablation": dict(c.ablation), "profile_ids": c.profile_rows(),
               "link": None if link is None else link.to_json(),
               "validation": None if validation is None else validation.to_json(),
               "ledger": [r.to_json() for r in self.ledger.rows], **(extra or {})}
        p = A.write_rejection(self.store, c.candidate_id, doc)
        return PackageResult("rejected", c.candidate_id, reason, rejection_path=str(p),
                             validation=validation, link=link, ledger=self.ledger.rows,
                             candidate=c)

    def _inspected(self, snap: Any) -> None:
        """``inspected`` rows (§5.9) through the shared :class:`Inspection`."""
        if self.inspection is None:
            self.inspection = Inspection(snap)
        self.inspection.emit(self.ledger, self.candidate.candidate_id)

    def run(self) -> PackageResult:
        c = self.candidate
        snap = c.working_set.base
        self._inspected(snap)
        from .passes.base import Outcome
        from .passes.host_inline import host_inline_mode
        from .passes.host_inline_extreme import EXTREME_PASS

        for record in c.passes:
            canonical = record.name == "host-inline"
            if canonical and record.reason == "invalid_params":
                return self._reject(record.reason)
            extreme = (record.name == EXTREME_PASS or canonical and
                       host_inline_mode(record.params) in ("extreme", "maximal"))
            if extreme and record.outcome not in (Outcome.CANDIDATE, Outcome.NO_CHANGE):
                return self._reject(record.reason)
        from .ordinary_exit import PASS as ORDINARY_EXIT
        from .manager import R

        ordinary = c.outcome(ORDINARY_EXIT)
        if ordinary is not None and ordinary.outcome not in (Outcome.CANDIDATE, Outcome.NO_CHANGE):
            if ordinary.reason not in {R.ABLATION_DISABLED, "ablation_only", R.DISABLED_BY_DEFAULT}:
                return self._reject(ordinary.reason)
        # These identifiers are required by the publication sidecar.
        if not (snap.bundle or {}).get("bundle_id"):
            return self._reject("V7:identity_missing:bundle")
        if not (snap.runtime or {}).get("runtime_identity_id"):
            return self._reject("V7:identity_missing:runtime_identity")
        # Derived capture/recovery metadata is an audit product, not a loader
        # input.  The compiler consumes the already-imported IR and links the
        # executable image directly.
        link = NativeLinker(c, join_result=self.join_result,
                            derive_captures=False).link()
        if not link.ok:
            f = link.failures[0]
            failed = {x.uid for x in link.failures}
            for x in link.rollbacks:  # first-attempt failures of a failed second attempt
                if x.uid not in failed:
                    self.ledger.emit("unit", x.uid, "compiled", "fail", x.reason,
                                     "rolled_back")
            for x in link.failures:
                self.ledger.emit("unit", x.uid, "compiled", "fail", x.reason)
            self.ledger.emit("artifact", c.candidate_id, "compiled", "fail", f.reason)
            return self._reject(f"failed:{f.reason}", link=link)
        stage = A.staging_dir(self.store)
        try:
            return self._package(stage, snap, link)
        finally:
            if stage.exists():
                A.remove_tree(stage)

    def _package(self, stage: Path, snap: Any, link: LinkResult) -> PackageResult:
        c = self.candidate
        try:
            from .formats.supercache import write_public_cache

            write_public_cache(stage / "cache.sc", snap.header,
                             [(u.record, u.body) for u in link.units])
        except ScFormatError as e:
            self.ledger.emit("artifact", c.candidate_id, "compiled", "fail", "write_sc")
            return self._reject("write_sc", link=link, extra={"detail": str(e)})
        for name, data in link.derived_scms:
            (stage / name).write_bytes(data)
        if snap.bundle is not None:
            A.write_json_file(stage / "bundle.json", dict(snap.bundle))
        if snap.runtime is not None:
            A.write_json_file(stage / "runtime_identity.json", dict(snap.runtime))
        A.write_json_file(stage / A.PROFILES, {"profiles": c.profile_rows()})
        for f in link.rollbacks:
            # the requested move failed and the unit went back to its original
            # offset (§5.6 step 6): its own compile failed, the candidate did not
            self.ledger.emit("unit", f.uid, "compiled", "fail", f.reason, "rolled_back")
        for lu in link.units:
            if lu.moved:
                self.ledger.emit("unit", lu.uid, "compiled", "pass", "moved",
                                 f"delta:{lu.delta}")
        self.ledger.emit("artifact", c.candidate_id, "compiled", "pass",
                         f"{sum(1 for u in link.units if u.moved)} moved")
        out = read_sc(stage / "cache.sc")
        out_sid = out.snapshot_id()
        pinned = _pinned_rows(c, link)
        from .importer.warm_origin import compiled_sealed_fields

        try:
            sealed_fields = compiled_sealed_fields(snap, stage / "cache.sc")
        except (OSError, ValueError) as exc:
            return self._reject("sealed_capture_binding", link=link, extra={"detail": str(exc)})
        sidecar: dict[str, Any] = {
            **sealed_fields,
            "schema": "fastdyn.artifact_sidecar", "version": 1,
            "input_snapshot_id": snap.snapshot_id, "output_snapshot_id": out_sid,
            "bundle_id": None if snap.bundle is None else snap.bundle.get("bundle_id"),
            "runtime_identity_id": None if snap.runtime is None else
            snap.runtime.get("runtime_identity_id"),
            "profile_ids": c.profile_rows(), "pipeline": c.pipeline_provenance(),
            "move_map": link.move_map(), "pinned": pinned,
            "validation_sha256": "sha256:" + "0" * 64,  # placeholder until validation.json exists
            "tool_versions": A.tool_versions(), "loader_requirement": "qemu-sc-v7",
            "x_candidate_id": c.candidate_id, "x_pipeline_name": c.pipeline.name,
            "x_ablation": dict(c.ablation),
            "x_link": {"attempts": link.attempts,
                       "rollbacks": [f.to_json() for f in link.rollbacks],
                       "capture_sources": list(link.capture_sources),
                       "derived_captures": [n for n, _ in link.derived_scms]},
        }
        if captured_helper_spec(snap.run_info):
            sidecar["x_helper_spec"] = True
        if self.profiles:  # static locality MODEL, input vs candidate layout (WP11)
            try:
                sidecar["x_locality"] = locality_sidecar(snap, link, self.profiles,
                                                         phase=_layout_phase(c))
            except Exception as e:  # noqa: BLE001 - a report model never fails packaging
                sidecar["x_locality"] = {"status": "not_run", "phase": _layout_phase(c),
                                         "reason": f"error:{type(e).__name__}: {e}"[:300]}
        # Compiler publication deliberately stops at linker/readback invariants.
        # Source authentication, semantic correspondence, reimport, recovery,
        # disassembly and provenance checks belong to ``scopt audit``.
        expected_records = [unit.record for unit in link.units]
        expected_bodies = [unit.body for unit in link.units]
        compiler_ok = (out.loadable and not out.skipped
                       and len(out.valid_slots) == len(link.units)
                       and [out.record_bytes[i] for i in out.valid_slots] == expected_records
                       and [out.bodies[i] for i in out.valid_slots] == expected_bodies)
        if not compiler_ok:
            self.ledger.emit("artifact", c.candidate_id, "compiled", "fail",
                             "output_format_or_linker_mismatch")
            return self._reject("output_format_or_linker_mismatch", link=link)
        graph_table = {}
        inline_sites = []
        for linked in link.units:
            for call in linked.native_fragments:
                if call.splice is None:
                    continue
                bodies = [(call.elf_address, call.callee_code),
                          *((body.address, body.code) for body in call.splice.frame_chain)]
                graph_doc = [{"address": hex(address), "bytes": len(body)}
                             for address, body in bodies]
                graph_id = sha256_id(canonical_json({"image": call.image_id,
                                                     "functions": graph_doc}))
                graph_table.setdefault(graph_id, graph_doc)
                inline_sites.append({"unit": linked.uid, "call_off": call.call_off,
                                     "helper_id": call.helper_id, "symbol": call.symbol,
                                     "target": hex(call.target_abs), "graph": graph_id,
                                     "emitted_bytes": len(call.splice.code)})
                if call.splice.call_lowering is not None:
                    inline_sites[-1]["call_lowering"] = asdict(call.splice.call_lowering)
        host_record = next((record for record in c.passes
                            if record.name == "host-inline"
                            and record.params.get("trusted_all_helpers")), None)
        discovered = len(inline_sites)
        residual_sites = []
        refusal_reasons = {}
        if host_record is not None:
            discovered = int(host_record.stats.get("sites_seen", discovered))
            try:
                host_detail = json.loads(host_record.detail)
                residual_sites = [row for row in host_detail.get("sites", ())
                                  if row.get("outcome") != "applied"]
            except (TypeError, ValueError, AttributeError):
                residual_sites = []
            refusal_reasons = dict(Counter(
                str(row.get("outcome", "unknown")) for row in residual_sites))
        receipt = {
            "schema": "scopt.compile-receipt", "version": 1,
            "assurance": "compiler-produced/user-vouched", "audited": False,
            "input_snapshot_id": snap.snapshot_id, "output_snapshot_id": out_sid,
            "candidate_id": c.candidate_id, "units": len(link.units),
            "moved_units": sum(1 for unit in link.units if unit.moved),
            "checks": ["format", "version", "bounds", "overlap", "branch_ranges",
                       "relocation_encoding", "continuations", "linker_readback"],
            "helper_inline": {
                "discovered": discovered,
                "embedded": len(inline_sites),
                "residual": len(residual_sites),
                "pending": 0,
                "sites": inline_sites,
                "residual_sites": residual_sites,
                "refusal_reasons": refusal_reasons,
                # Each source graph is named once. Sites refer to its ID; they
                # do not duplicate the source-body certificate.
                "graphs": graph_table,
            },
            "audit_command": "scopt audit <artifact> --snapshot <input-snapshot>",
        }
        native_plans = {u.uid: [call.to_json() for call in u.native_fragments]
                        for u in link.units if u.native_unit is not None}
        if native_plans:
            A.write_json_file(stage / _NATIVE_PLANS, native_plans)
        receipt_bytes = A.write_json_file(stage / "compile-receipt.json", receipt)
        sidecar["validation_sha256"] = sha256_id(receipt_bytes)
        sidecar["x_assurance"] = receipt["assurance"]
        sidecar["x_audited"] = False
        sidecar["x_receipt"] = "compile-receipt.json"
        errs = A.sidecar_errors(sidecar)
        if errs:
            return self._reject("sidecar_schema", link=link,
                                extra={"detail": "; ".join(errs[:5])})
        A.write_json_file(stage / A.SIDECAR, sidecar)
        accepted = self.ledger.emit("artifact", c.candidate_id, "accepted", "pass",
                                    "compiler-produced/user-vouched", sidecar["validation_sha256"])
        self.ledger.write(stage / A.LEDGER)
        try:
            aid, final, st = A.publish(stage, self.store)
        except A.ArtifactError as e:
            return self._reject(f"publish:{e.code}", link=link, supersedes=accepted,
                                extra={"detail": e.detail})
        # The following in-process compiler stage consumes the transformed IR
        # directly but still resolves immutable guest inputs from the original
        # snapshot directory.  Pointing it at the just-emitted artifact would
        # incorrectly require a self-reimport manifest/capture set.
        compiled = _compiler_snapshot(snap, link, out.header, out_sid,
                                      getattr(snap, "path", None) or final)
        return PackageResult("published", c.candidate_id, None, aid, str(final), st,
                             validation=None, link=link,
                             output_snapshot_id=out_sid,
                             ledger=self.ledger.rows, candidate=c,
                             output_snapshot=compiled)


def optimize(snapshot: Any, pipeline: Any, store: str | os.PathLike, *,
             profiles: Iterable[Any] = (), params: Mapping[str, Mapping[str, Any]] | None = None,
             disable: Iterable[str] = (), only: str | None = None,
             scparse: str | os.PathLike | None = None, inspection: Inspection | None = None,
             **manager_kw: Any) -> PackageResult:
    """PassManager -> NativeLinker -> ValidateAndPackage (§5.6).

    ``inspection`` (an :class:`Inspection` of ``snapshot``) is shared by callers
    that package several candidates of one snapshot in one invocation, so the
    per-unit ``inspected`` rows are written once; by default each call makes its
    own."""
    from .manager import PassManager

    profiles = tuple(profiles)
    cand = PassManager(snapshot, pipeline, profiles, params, disable=disable, only=only,
                       **manager_kw).execute()
    return ValidateAndPackage(cand, store, scparse=scparse, inspection=inspection,
                              profiles=profiles).run()


def _layout_phase(candidate: Any) -> str:
    """The profile phase the layout passes used (hotcold-partition's ``phase``)."""
    for p in candidate.passes:
        if p.name == "hotcold-partition":
            return str(p.params.get("phase", "steady"))
    return "steady"


# ---------------------------------------------------------------------------
# optional re-validation of a published artifact (`scopt audit A`)
# ---------------------------------------------------------------------------

def _native_plan_link(unit, calls, code_address, destination):
    """Reconstruct the original-coordinate metadata needed to derive the edited SCM."""
    from .link import relocate_unit, transplant_native
    from .splice_layout import materialize_splices

    if (not calls or any(call.target != unit.uid or call.unit_hash != unit.content_hash
                         or (call.splice is None) != (calls[0].splice is None) for call in calls)):
        raise ValueError("native calls do not match the source unit or mix layout modes")
    if calls[0].splice is None:
        native = transplant_native(replace(unit, native_fragments=calls), code_address=code_address)
    else:
        native = materialize_splices(unit, calls, code_address)
    return replace(relocate_unit(native, destination), native_unit=native)


def artifact_link(snapshot: Any, art_dir: str | os.PathLike) -> LinkResult:
    """A :class:`LinkResult` describing what is in ``art_dir/cache.sc`` (for
    re-validation): units matched to the input by slot order."""
    from .importer.join import join
    from .model.native import InlineCall
    from .ordinary_exit import retired_slots

    root = Path(art_dir)
    out = read_sc(root / "cache.sc")

    plan_path = root / _NATIVE_PLANS
    try:
        plans = json.loads(plan_path.read_bytes()) if plan_path.is_file() else {}
    except ValueError as exc:
        raise ScFormatError(f"invalid native plan table: {exc}") from exc
    if not isinstance(plans, dict):
        raise ScFormatError("invalid native plan table")
    captures = [root / name for name in A.derived_captures(root)]
    binding = join(out, captures).slots if captures and out.loadable else {}
    if not out.loadable:
        raise ScFormatError(f"{art_dir}/cache.sc is not loadable: {out.header_problems}")
    units = []
    in_units = list(snapshot.units())
    uids = out.unit_ids()
    if len(uids) != len(in_units):
        raise ScFormatError(f"artifact has {len(uids)} units, input {len(in_units)}")
    for u, uid, i in zip(in_units, uids, out.valid_slots):
        if u.uid != uid:
            raise ScFormatError(f"slot {i}: {uid} != input {u.uid}")
        rec = out.records[i]
        d = rec.tb_offset - u.tb_offset
        chunk = binding[i].chunk if i in binding else None
        fragments = chunk.native_fragments if chunk is not None else ()
        try:
            if uid in plans:
                calls = tuple(InlineCall.from_json(row) for row in plans.pop(uid))
                if (not calls or u.splice_applied or u.inline_start is not None
                        or (chunk is not None and calls != fragments)):
                    raise ValueError("native plan conflicts with source or capture")
                fragments = calls
            if fragments and not u.splice_applied and u.inline_start is None:
                placed = _native_plan_link(u, fragments, snapshot.header.code_address, rec.tb_offset)
                # Keep the actual output bytes. V24 compares them to a fresh
                # reconstruction from the captured caller and authenticated ELF.
                units.append(replace(placed, slot=i, input_slot=u.slot,
                                     record=out.record_bytes[i], body=out.bodies[i]))
                continue
        except (KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError) as exc:
            raise ScFormatError(f"{uid}: invalid native plan: {exc}") from exc
        patched = tuple((f.field_off, f.width) for f in u.reloc.fixups) if d else ()
        units.append(UnitLink(u.uid, i, u.tb_offset, rec.tb_offset, out.record_bytes[i],
                              out.bodies[i], patched, input_slot=u.slot, native_fragments=fragments,
                              retired_exit_chunk=chunk if retired_slots(u.record, out.record_bytes[i]) else None))
    if plans:
        raise ScFormatError("native plan names a unit absent from the snapshot")
    return LinkResult(True, out.header, tuple(units))


#: codes of the move-only static validator (:func:`validate_static`)
STATIC_CODES = frozenset(f"V{i}" for i in range(1, 10))


def static_not_applicable(info: Any) -> str | None:
    """Why :func:`validate_artifact` (V1-V9) cannot re-check the artifact ``info``
    (:func:`scopt.formats.artifact.read_artifact`), or ``None`` when it can.

    V1-V9 re-derive a move-only output (B2 layout): every unit is the input's
    bytes, moved. Artifacts that change unit bytes were packaged by another
    validator, recorded in their ``validation.json``: B3 and B4 by
    :func:`validate_b3` (V1-V23; B3 also writes ``.sc`` v6), the icount-entry
    fix by its SFB1-SFB9 rows. For those, V2 ("unmoved unit changed") would
    reject every edit. They are re-checked by ``scopt publish``
    (:func:`certification_problems`, manifest, stored validation, output
    SnapshotId) and by ``scopt audit --dynamic``."""
    side = info.sidecar or {}
    if side.get("loader_requirement") not in (None, A.LOADER_V7):
        return (f"loader_requirement {side.get('loader_requirement')!r}: static "
                "re-validation accepts canonical public-only v7")
    b3 = side.get("x_b3") or {}
    if (b3.get("grown") or b3.get("rewritten") or b3.get("variants")
            or b3.get("firmware_regions")):
        return ("compiler-produced semantic regions require the specialized B3/firmware "
                "auditor; the move-only V1-V9 auditor would misclassify emitted code")
    val = info.validation or {}
    codes = set(val.get("codes") or {})
    codes |= {r.get("code") for r in val.get("rows") or () if isinstance(r, Mapping)}
    codes.discard(None)
    allowed = STATIC_CODES | {"V10"}
    pipeline = side.get("pipeline") or ()
    ordinary_rows = [r for r in val.get("rows") or () if isinstance(r, Mapping) and r.get("code") == "V12"]
    from .ordinary_exit import PASS as ORDINARY_EXIT

    if (len(pipeline) == 1 and isinstance(pipeline[0], Mapping) and
            pipeline[0].get("pass") == ORDINARY_EXIT and ordinary_rows and
            all(str(r.get("check", "")).startswith("ordinary_exit_boundary:") for r in ordinary_rows)):
        allowed |= {"V12"}
    other = sorted(codes - allowed)
    if other:
        return (f"packaged by another validator (validation.json codes "
                f"{', '.join(other[:6])}{' ...' if len(other) > 6 else ''}); "
                "V1-V9 re-check move-only artifacts")
    return None


@contextmanager
def artifact_audit_inputs(root: Path, info: A.ArtifactInfo, snapshot: Any):
    """Use packaged captures when present; derive them only for compiler-only output."""
    from .link import capture_join, derive_scm

    initial_link = artifact_link(snapshot, root)
    if info.validation is not None or info.captures:
        yield root, initial_link
        return
    with tempfile.TemporaryDirectory(prefix="scopt-audit-") as td:
        audit_root = Path(td)
        # The audit only reads the cache. Preserve its sparse arena when the
        # temporary directory is on another filesystem and a hard link fails.
        try:
            os.link(root / "cache.sc", audit_root / "cache.sc")
        except OSError:
            sparse_copy(root / "cache.sc", audit_root / "cache.sc", fsync=False)
        for name in ("bundle.json", "runtime_identity.json", A.SIDECAR):
            src = root / name
            if src.is_file():
                shutil.copyfile(src, audit_root / name)
        derived, _source_names = derive_scm(
            capture_join(snapshot), initial_link.by_uid(), snapshot)
        for name, body in derived:
            (audit_root / name).write_bytes(body)

        # Rebuild the link after adding the derived capture so splice metadata
        # participates in the optional proof-oriented checks.
        yield audit_root, artifact_link(snapshot, audit_root)


def validate_artifact(art_dir: str | os.PathLike, snapshot: Any, *,
                      scparse: str | os.PathLike | None = None) -> dict[str, Any]:
    """Explicitly re-run V1-V9 against a published artifact.

    Compiler-produced artifacts intentionally contain neither a derived capture
    nor ``validation.json``.  The auditor rebuilds that evidence in a temporary
    directory from the trusted compiler input and discards it afterwards.  An
    older audited artifact can still carry its stored verdict, in which case we
    compare the new verdict with it.  The published artifact is always read-only.
    """
    info = A.read_artifact(art_dir)
    probs = A.verify_manifest(art_dir)
    if info.input_snapshot_id != snapshot.snapshot_id:
        raise ValueError(f"artifact input {info.input_snapshot_id} != snapshot "
                         f"{snapshot.snapshot_id}")
    root = Path(art_dir)
    with artifact_audit_inputs(root, info, snapshot) as (audit_root, link):
        val, _ = validate_static(snapshot, link, audit_root, sidecar=info.sidecar,
                                 expected_pinned=info.sidecar.get("pinned"),
                                 scparse=scparse)
    val.rows = [r for r in val.rows if not (r["code"] == "V8" and r["check"] == "manifest")]
    val.add("V8", "manifest", not probs, _few(probs) or "MANIFEST.sha256 verifies")
    # The directory is named by its ArtifactId (§4.1, §4.6): a renamed or copied
    # directory, or a manifest edited in place, no longer names itself.
    name = Path(art_dir).resolve().name
    want = None if info.artifact_id is None else A.id_hex(info.artifact_id)
    val.add("V8", "artifact_dir_name", want is not None and name == want,
            f"directory {name} {'==' if name == want else '!='} ArtifactId hex {want} "
            "(sha256 of MANIFEST.sha256)", "artifact_dir_name")
    validation_path = root / A.VALIDATION
    receipt_path = root / str(info.sidecar.get("x_receipt", "compile-receipt.json"))
    if validation_path.is_file():
        evidence_path = validation_path
        evidence_kind = "validation.json"
    else:
        evidence_path = receipt_path
        evidence_kind = "compiler receipt"
    evidence = evidence_path.read_bytes() if evidence_path.is_file() else b""
    val.add("V8", "evidence_sha256",
            bool(evidence) and info.sidecar.get("validation_sha256") == sha256_id(evidence),
            f"sidecar validation_sha256 matches {evidence_kind}")
    stored = (info.validation or {}).get("codes", {})
    now = val.codes()
    same = stored == now if stored else None
    return {"artifact_id": info.artifact_id, "artifact_dir": str(art_dir),
            "input_snapshot_id": info.input_snapshot_id,
            "output_snapshot_id": info.output_snapshot_id,
            "verdict": "accepted" if val.accepted else "rejected",
            "codes": now, "stored_codes": stored, "stored_codes_agree": same,
            "rows": val.rows}


# ---------------------------------------------------------------------------
# V10 dynamic (delegates to the WP8 run harness)
# ---------------------------------------------------------------------------

def _dynamic_debug_output(run_dir: str):
    """Keep message order, CPU and text, masking only configured no-icount debug timestamps."""
    from .run.helper_pgo import launch_virtuals

    root = Path(run_dir)
    try:
        launch = json.loads((root / "qemu_argv.json").read_bytes())
        if any(arg.split("=", 1)[0] in ("-icount", "--icount") for arg in launch["argv"]):
            return None
        virtuals = launch_virtuals(launch)
        if virtuals is None:
            return None
        messages = set()
        for line in virtuals.read_text().splitlines():
            fields = line.split(maxsplit=2)
            if len(fields) == 3 and fields[1] == "debug_log":
                messages.add(fields[2])
        if not messages:
            return None
        lines = (root / "output.norm").read_text().splitlines()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    result = []
    for line in lines:
        match = re.fullmatch(r"\[([0-9]+)\]\[(?:0\.[0-9]{6}|1\.000000)\] : (.*)", line)
        if match and match[2] in messages:
            result.append((match[1], match[2]))
        else:
            result.append(line)
    return result if any(isinstance(row, tuple) for row in result) else None


def validate_dynamic(art_dir: str | os.PathLike, configs: Sequence[str | os.PathLike],
                     out_dir: str | os.PathLike, *, baseline: str | os.PathLike | None = None,
                     reps: int = 1, qemu: str | os.PathLike | None = None,
                     timeout_s: float = 300.0, quiet: bool = False, clock=utc_now,
                     inputs: Sequence[str | os.PathLike] = (), input_bank: str = "input",
                     sealed: bool = False
                     ) -> dict[str, Any]:
    """V10 (§5.8): for each config (held-out input) and repetition, deploy the
    artifact and the baseline (default: the input snapshot's store directory)
    into fresh run directories with the WP8 deploy oracle, launch both
    (interleaved) and require: proof PASS on both, equal exit codes, equal
    normalized output (``norm_b0``) and guest output (``norm_guest``). With instruction
    counting off, the comparison ignores only the virtual-clock field on configured
    FastDyn debug messages. The raw normalized hashes stay in the report. The
    appended counts are reported. ``inputs`` (held-out input files) are written
    into the ``input_bank`` RAM bank of both arms; every config runs once per
    input. Writes ``out_dir/dynamic.json`` and ``out_dir/ledger.jsonl`` (one
    ``validated_dynamic`` row)."""
    from .run.deploy import DeployError, deploy_new
    from .run.launcher import launch
    from .run.profile_run import sealed_audit_env

    art = Path(art_dir).resolve()
    info = A.read_artifact(art)
    if baseline is None:
        baseline = art.parent.parent / "snapshots" / A.id_hex(info.input_snapshot_id)
    baseline = Path(baseline).resolve()
    replay_env = sealed_audit_env(art, baseline, requested=sealed)
    if qemu is None and info.runtime_identity:
        qemu = (info.runtime_identity.get("qemu_exe_stat") or {}).get("path")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    runs: list[dict[str, Any]] = []
    fails: list[str] = []
    plan = [(ci, cfg, ii, inp) for ci, cfg in enumerate(configs)
            for ii, inp in enumerate([str(Path(x).resolve()) for x in inputs] or [None])]
    for ci, cfg, ii, inp in plan:
        tag = f"c{ci}" if inp is None else f"c{ci}-i{ii}"
        for rep in range(reps):
            pair: dict[str, Any] = {"config": str(cfg), "rep": rep, "input": inp}
            for arm, src in (("artifact", art), ("baseline", baseline)):
                rd_path = out / f"{tag}-r{rep}-{arm}"
                try:
                    rd, dep = deploy_new(src, cfg, rd_path, qemu=qemu, quiet=quiet,
                                         timeout_s=min(timeout_s, 300.0),
                                         expected_sealed_mode=replay_env.get("QEMU_SC_SEALED"))
                except DeployError as e:
                    pair[arm] = {"run_dir": str(rd_path), "deploy_refused": e.code,
                                 "detail": e.detail}
                    fails.append(f"{tag} r{rep} {arm}: deploy refused {e.code}")
                    continue
                doc = launch(rd, timeout_s=timeout_s, extra_env=replay_env,
                             inputs={input_bank: inp} if inp else None)
                pair[arm] = {"run_dir": str(rd_path), "verdict": doc["verdict"],
                             "exit_code": doc["exit_code"], "appended": doc["appended"],
                             "output_norm_sha256": doc["output_norm_sha256"],
                             "guest_norm": doc["guest_norm"], "bench": doc["bench"]}
                if doc["verdict"] != "PASS":
                    fails.append(f"{tag} r{rep} {arm}: {doc['verdict']}")
            a, bl = pair.get("artifact", {}), pair.get("baseline", {})
            if "verdict" in a and "verdict" in bl:
                for k in ("exit_code", "output_norm_sha256", "guest_norm"):
                    if a[k] == bl[k]:
                        continue
                    if k == "output_norm_sha256":
                        left = _dynamic_debug_output(a["run_dir"])
                        if left is not None and left == _dynamic_debug_output(bl["run_dir"]):
                            pair["output_comparison"] = "matched_except_noicount_debug_timestamps"
                            continue
                    fails.append(f"{tag} r{rep}: {k} differs")
            runs.append(pair)
    verdict = "pass" if not fails else "fail"
    doc = {"schema": "scopt.validate_dynamic", "version": 1, "artifact_id": info.artifact_id,
           "artifact_dir": str(art), "baseline": str(baseline), "qemu": None if qemu is None
           else str(qemu), "configs": [str(c) for c in configs], "reps": reps,
           "inputs": [str(Path(x).resolve()) for x in inputs], "input_bank": input_bank,
           "verdict": verdict, "failures": fails, "runs": runs,
           "appended": {"artifact": [r.get("artifact", {}).get("appended") for r in runs],
                        "baseline": [r.get("baseline", {}).get("appended") for r in runs]}}
    if replay_env:
        doc["sealed_mode"] = replay_env["QEMU_SC_SEALED"]
    data = A.write_json_file(out / "dynamic.json", doc)
    led = Ledger(clock=clock)
    led.emit("artifact", info.artifact_id or str(art), "validated_dynamic", verdict,
             "V10" if not fails else fails[0], sha256_id(data))
    led.write(out / "ledger.jsonl")
    return doc


# ---------------------------------------------------------------------------
# V20 admission identity (B3/B4 design §9.1; WP17). WP18 owns the V-row
# registry and decides when V20 runs (every candidate with a B3/B4 edit);
# this is the row body.
# ---------------------------------------------------------------------------

def v20_rows(v: Validation, runtime: Mapping[str, Any] | None, *,
             units: Iterable[Any] | None = None, need_d3: bool = False,
             need_d2: bool = True) -> bool:
    """Append the V20 rows for ``runtime`` (a RuntimeIdentity document); True if all pass.

    * ``admission``: the identity is v2 with a well-formed admission block,
      else ``observer_contract_unknown``;
    * ``cpu_model``: ``cortex-m3`` (``ADMITTED_CPU_MODELS``), else ``unsupported_guest``;
    * ``envlayout_bound``: a packaged/searchable EnvLayout exists for
      ``qemu_sha256`` and its id equals ``admission.envlayout_id``, else
      ``guard_layout_unbound``;
    * ``tb_start_cb_possible``: recorded; a ``false`` claim is cross-checked
      against the Tier-0 capture of ``units`` (no plugin call in any prefix),
      else ``tb_start_cb_contradicted`` (skipped when ``need_d2`` is false);
    * ``mem_get_value``: only with ``need_d3``: the fact is ``false``, else
      ``observer_contract_unknown``;
    * ``ac4_virtuals``: no AC4-excluded virtual present, else ``ac4_excluded_virtual``;
    * ``exec_vaddr_aliases``: informational (skip row with the recorded aliases).
    """
    from .analysis.hostops import tier0_prefix_plugin_calls
    from .formats.bundle_v1 import ADMITTED_CPU_MODELS, admission_errors, admission_of
    from .formats.envlayout_v1 import check_binding, find_envlayout

    adm = admission_of(runtime)
    errs = admission_errors(adm) if adm is not None else ["not a v2 RuntimeIdentity"]
    ok = v.add("V20", "admission", not errs, _few(errs) or "scopt.admission/1",
               "observer_contract_unknown")
    if errs:
        return False
    cpu = adm.get("cpu_model")
    ok &= v.add("V20", "cpu_model", cpu in ADMITTED_CPU_MODELS, f"{cpu}", "unsupported_guest")
    lay = find_envlayout(runtime.get("qemu_sha256"))
    reason = check_binding(lay, runtime, adm.get("envlayout_id"))
    ok &= v.add("V20", "envlayout_bound", reason is None,
                f"exe {runtime.get('qemu_sha256')} envlayout {adm.get('envlayout_id')}",
                reason or "guard_layout_unbound")
    claim = adm.get("tb_start_cb_possible")
    if not need_d2:
        v.add("V20", "tb_start_cb_possible", None, f"claim {claim}; not needed")
    elif claim is True:
        ok &= v.add("V20", "tb_start_cb_possible", True,
                    "true (conservative): " + ", ".join(adm.get("tb_start_cb_reasons", [])))
    elif units is None:
        ok &= v.add("V20", "tb_start_cb_possible", False,
                    "false claim cannot be cross-checked without the Tier-0 units",
                    "tb_start_cb_unchecked")
    else:
        hits = tier0_prefix_plugin_calls(units)
        ok &= v.add("V20", "tb_start_cb_possible", not hits,
                    _few([f"{u}@{o:#x}" for u, o, _ in hits]) or
                    "false; no prefix plugin call in the Tier-0 capture",
                    "tb_start_cb_contradicted")
    if need_d3:
        mgv = adm.get("mem_get_value_outside_mem_cb")
        ok &= v.add("V20", "mem_get_value", mgv is False,
                    f"{mgv} {adm.get('mem_get_value_evidence')}", "observer_contract_unknown")
    else:
        v.add("V20", "mem_get_value", None, f"{adm.get('mem_get_value_outside_mem_cb')}; "
              "not needed (no D3 edit)")
    present = adm.get("ac4_excluded_virtuals_present") or []
    ok &= v.add("V20", "ac4_virtuals", not present,
                _few(present) or "none (inspected: " + ", ".join(adm.get("ac4_inputs", [])) + ")",
                "ac4_excluded_virtual")
    v.add("V20", "exec_vaddr_aliases", None, f"{adm.get('exec_vaddr_aliases')} (informational; "
          "g_pc covers aliases)")
    return bool(ok)


__all__ += ["v20_rows"]


# ===========================================================================
# B3/B4 V-row registry and the WP18 row bodies (design §9.1; plan "Shared files
# and owners": WP18 owns the registry; WP17 V20, WP19 V12-V14/V18, WP21 V21
# budgets, WP23 V22 fill their bodies).
# ===========================================================================

#: Every V-row id of design §9.1 -> (check, owner WP, status of the body here).
V_ROWS: dict[str, tuple[str, str, str]] = {
    "V1": ("structural (B1 §5.8; v6-aware)", "WP10/WP18", "implemented"),
    "V2": ("byte diff, relaxed for declared B3/B4 edits", "WP10/WP18", "implemented"),
    "V3": ("re-decode", "WP10/WP18", "implemented"),
    "V4": ("range / fixup targets", "WP10/WP18", "implemented"),
    "V5": ("identity: every original unit plus declared variants", "WP10/WP18", "implemented"),
    "V6": ("recovery", "WP10/WP18", "implemented"),
    "V7": ("compat: v6 clause (v6-capable RuntimeIdentity)", "WP10/WP18", "implemented"),
    "V8": ("provenance and re-import", "WP10/WP18", "implemented"),
    "V9": ("byte identity (identity pipeline; V9' identity-v6)", "WP10/WP18", "implemented"),
    "V10": ("dynamic differential (run harness)", "WP10/WP26", "separate stage"),
    "V11": ("ext table rules, two parsers, max_end, artifact id", "WP18", "implemented"),
    "V12": ("hostsym trace equivalence", "WP19",
            "implemented (v12_rows + coverage_rows: every changed unit of the link)"),
    "V13": ("guarded-chain contract (structural part here; hostsym part WP19)", "WP18/WP19",
            "implemented (structural; entailment: v13_entailment_rows + coverage_rows)"),
    "V14": ("fact certification", "WP19/WP20",
            "implemented (v14_rows + coverage_rows: every fact of every SPEC link)"),
    "V15": ("edit placement", "WP18", "implemented"),
    "V16": ("recovery and clone pointer bindings", "WP18", "implemented"),
    "V17": ("reachability", "WP18", "implemented"),
    "V18": ("hostsym self-test and mutation suite", "WP19",
            "implemented (v18_rows; run when validate_b3 gets the self-test document)"),
    "V19": ("summary/region consistency, derived .scm, graph round trip", "WP18/WP20",
            "implemented (CalleeSummary rows checked when given: WP20 format)"),
    "V20": ("admission identity", "WP17", "implemented (v20_rows)"),
    "V21": ("budgets and growth accounting", "WP18/WP21", "implemented (pass budgets: WP21)"),
    "V22": ("ops-xcheck (Tier 1)", "WP23", "not_run: WP23 not approved"),
    "V23": ("observation contract unchanged", "WP18/WP25", "implemented"),
    "V24": ("native call correspondence", "host-inline", "implemented"),
}

#: The checked-in QEMU capability table: loader capabilities of known
#: executables, keyed by the binary's sha256 (O4-design.md 2.8).
QEMU_CAPABILITIES_JSON = Path(__file__).resolve().parent / "data" / "qemu_capabilities.json"
QEMU_CAPABILITIES_SCHEMA = "scopt.qemu-capabilities/1"
#: The table's capability columns: ``semantic`` (v7 semantic table loader),
#: ``trusted_v7`` (trusted firmware-region v7 contract) and ``member_skip``
#: (composed v7 member skip flags, QEMU stats counters revision 4).
QEMU_CAPABILITIES = ("semantic", "trusted_v7", "member_skip")


def _exe_digest(exe: str) -> str:
    return str(exe).strip().removeprefix("sha256:").lower()


@cache
def qemu_capability_table() -> Mapping[str, Mapping[str, Any]]:
    """``{exe sha256: row}`` from :data:`QEMU_CAPABILITIES_JSON`.

    Each row has the :data:`QEMU_CAPABILITIES` columns, each ``true``
    (capable), ``false`` (known incapable) or ``null`` (not recorded), plus
    ``commit`` and ``evidence``.  A malformed table raises ValueError."""
    from types import MappingProxyType

    doc = json.loads(QEMU_CAPABILITIES_JSON.read_text(encoding="utf-8"))
    if doc.get("schema") != QEMU_CAPABILITIES_SCHEMA:
        raise ValueError(f"{QEMU_CAPABILITIES_JSON}: schema is not {QEMU_CAPABILITIES_SCHEMA}")
    rows = {}
    for exe, row in doc["binaries"].items():
        if len(exe) != 64 or exe != exe.lower() or any(c not in "0123456789abcdef" for c in exe):
            raise ValueError(f"{QEMU_CAPABILITIES_JSON}: {exe!r} is not a lowercase sha256")
        for capability in QEMU_CAPABILITIES:
            if row.get(capability, None) not in (True, False, None):
                raise ValueError(f"{QEMU_CAPABILITIES_JSON}: {exe} {capability} must be "
                                 "true, false or null")
        if not row.get("evidence"):
            raise ValueError(f"{QEMU_CAPABILITIES_JSON}: {exe} has no evidence")
        rows[exe] = MappingProxyType(dict(row))
    return MappingProxyType(rows)


def qemu_capability(exe: str | None, capability: str) -> bool | None:
    """The table's verdict on ``exe`` (sha256, ``sha256:`` prefix optional) for
    ``capability``: True, False (known incapable) or None (unknown)."""
    if capability not in QEMU_CAPABILITIES:
        raise ValueError(f"unknown QEMU capability {capability!r}")
    if not exe:
        return None
    row = qemu_capability_table().get(_exe_digest(exe))
    return None if row is None else row.get(capability)


def known_capable_exes(capability: str) -> frozenset[str]:
    """Digests the table marks capable of ``capability``.  Only ``scopt
    optimize -O4`` admits them implicitly; every other caller passes flags."""
    return frozenset(exe for exe in qemu_capability_table()
                     if qemu_capability(exe, capability) is True)


def known_incapable_exes(capability: str) -> frozenset[str]:
    """Digests the table marks incapable of ``capability``: no flag or
    environment variable can allowlist them."""
    return frozenset(exe for exe in qemu_capability_table()
                     if qemu_capability(exe, capability) is False)


def _without_incapable(exes: set[str], capability: str) -> frozenset[str]:
    incapable = known_incapable_exes(capability)
    return frozenset(x for x in exes if _exe_digest(x) not in incapable)


def semantic_capable_exes(extra: Iterable[str] = ()) -> frozenset[str]:
    """Executables explicitly admitted for the semantic table in a canonical v7 cache."""
    out = {_exe_digest(x) for x in extra if x}
    for variable in ("SCOPT_SEMANTIC_EXES", "SCOPT_V6_EXES"):
        out.update(_exe_digest(x) for x in os.environ.get(variable, "").split(",") if x.strip())
    return _without_incapable(out, "semantic")


def v7_capable_exes(extra: Iterable[str] = ()) -> frozenset[str]:
    """Exe sha256s whose loader implements composite firmware-region v7.

    Composite v7 has a distinct directory version and registration/recovery
    contract.  Neither a v6-capable binary nor a legacy per-member v7 binary
    is admitted implicitly.  Callers must pass an explicit digest or set
    ``SCOPT_V7_COMPOSITE_EXES`` (comma separated).
    """
    out = {x.removeprefix("sha256:") for x in extra if x}
    out |= {x.strip().removeprefix("sha256:") for x in
            os.environ.get("SCOPT_V7_COMPOSITE_EXES", "").split(",") if x.strip()}
    return frozenset(out)


def trusted_v7_capable_exes(extra: Iterable[str] = ()) -> frozenset[str]:
    """Explicit executable identities for the unsafe trusted v7 contract, minus
    the digests :func:`qemu_capability_table` marks incapable of ``trusted_v7``."""
    out = {x.removeprefix("sha256:") for x in extra if x}
    out |= {x.strip().removeprefix("sha256:") for x in
            os.environ.get("SCOPT_V7_TRUSTED_EXES", "").split(",") if x.strip()}
    return _without_incapable(out, "trusted_v7")


def member_skip_capable_exes(extra: Iterable[str] = ()) -> frozenset[str]:
    """Explicit executable identities whose loader honours v7 member skip flags.

    ``SC7_MEMBER_SKIP_SLOT`` (composed trusted directories, QEMU stats counters
    revision 4) is a separate capability from :func:`trusted_v7_capable_exes`:
    that list names binaries (such as ``a1bdec6``) that reject any member
    flag.  Callers pass ``--v7-member-skip-exe`` digests or set
    ``SCOPT_V7_MEMBER_SKIP_EXES`` (comma separated sha256, ``sha256:``
    prefix optional).  No executable is admitted implicitly here (``scopt
    optimize -O4`` passes the table's capable digests itself), and a digest
    :func:`qemu_capability_table` marks incapable of ``member_skip`` is never
    admitted, whatever lists it.
    """
    out = {x.removeprefix("sha256:") for x in extra if x}
    out |= {x.strip().removeprefix("sha256:") for x in
            os.environ.get("SCOPT_V7_MEMBER_SKIP_EXES", "").split(",") if x.strip()}
    return _without_incapable(out, "member_skip")


#: ``firmware-inline`` ``member_slot_skip`` values.
MEMBER_SLOT_SKIP_MODES = ("auto", "on", "off")


def member_slot_skip_decision(param: Any, runtime: Mapping[str, Any] | None,
                              extra_exes: Iterable[str] = ()) -> tuple[bool, str]:
    """Whether a composed artifact may carry member skip flags, and why.

    ``param`` is the firmware-inline ``member_slot_skip`` value (``auto``,
    ``on`` or ``off``; anything else raises ValueError).  ``runtime`` is the
    RuntimeIdentity the artifact targets.  Returns ``(False, 'param_off')``,
    ``(False, 'no_runtime_identity')``, ``(False, 'known_incapable')`` (the
    capability table marks the exe incapable; no allowlist overrides it),
    ``(True, 'allowlisted')`` or ``(False, 'not_allowlisted')``.  The caller
    treats ``on`` with a False result as an error; there is no force override.
    """
    if param not in MEMBER_SLOT_SKIP_MODES:
        raise ValueError(f"member_slot_skip must be one of {MEMBER_SLOT_SKIP_MODES}, "
                         f"not {param!r}")
    if param == "off":
        return False, "param_off"
    exe = _ri_exe(runtime)
    if exe is None:
        return False, "no_runtime_identity"
    if qemu_capability(exe, "member_skip") is False:
        return False, "known_incapable"
    if exe in member_skip_capable_exes(extra_exes):
        return True, "allowlisted"
    return False, "not_allowlisted"


def _ri_exe(ri: Mapping[str, Any] | None) -> str | None:
    if not ri:
        return None
    v = ri.get("qemu_sha256") or (ri.get("admission") or {}).get("exe_sha256")
    return None if v is None else str(v).removeprefix("sha256:")


def stub_rows(v: Validation, codes: Iterable[str], reason: str) -> None:
    """``skip`` rows for V-rows whose body is not run here (stable detail)."""
    for c in codes:
        v.add(c, "not_run", None, reason)


def _must_stores(u: Any, layout: Any, code_address: int, fields: Sequence[str],
                 at: int, *, max_rounds: int = 64) -> tuple[bool, str]:
    """Do stores to every field of ``fields`` precede host offset ``at`` on every
    path of the unit's atomic hcfg (forward must-analysis)? (V13) Fails closed
    when the fixpoint is not reached within ``max_rounds`` rounds."""
    from .analysis.hcfg import build_hcfg
    from .analysis.hostops import build_hostops

    h = build_hostops(u, layout, code_address)
    if not h.ok:
        return False, f"hostops pinned: {list(h.reasons)[:3]}"
    g = build_hcfg(h)
    try:
        ti = h.index_of(at)
    except KeyError:
        return False, f"no op at +{at:#x}"
    full = frozenset(fields)
    IN: list[frozenset[str] | None] = [None] * g.n
    IN[g.entry] = frozenset()
    changed = True
    rounds = 0
    while changed:
        if rounds >= max_rounds:
            return False, f"must-store analysis did not converge in {max_rounds} rounds"
        changed = False
        rounds += 1
        for i in range(g.n):
            if i != g.entry:
                ps = [p for p in g.predecessors(i) if IN[p] is not None]
                if not ps:
                    continue
                acc = None
                for p in ps:
                    sf = h.ops[p].store_field
                    o = IN[p] | ({sf} & full if sf else frozenset())  # type: ignore[operator]
                    acc = o if acc is None else acc & o
                if acc != IN[i]:
                    IN[i] = acc
                    changed = True
    got = IN[ti]
    if got is None:
        return False, f"tail +{at:#x} unreachable in hcfg"
    miss = sorted(full - got)
    return not miss, ("stores " + ", ".join(sorted(full)) + " on every path" if not miss
                      else f"not stored on some path: {miss}")


def _b4_deletion_problems(h: Any, p: Any, contract: Any) -> list[str]:
    """V15 for a ``b4_nop_store`` patch (WP25): the old bytes are exactly one
    plain env store (``mov [rbp+d], imm/reg``) whose written bytes lie in one
    field of a deletable class of ``contract`` (D1/D2, D3 only with the
    RuntimeIdentity fact), and the new bytes are NOPs only."""
    from .analysis.hostops import OpKind

    a, b = p.host_off, p.host_off + len(p.old_bytes)
    out: list[str] = []
    ops = [o for o in h.ops if o.off == a and o.end == b]
    if len(ops) != 1:
        return ["b4 deletion is not exactly one host instruction"]
    o = ops[0]
    w = [x for x in o.env if "w" in x.rw]
    if not o.is_env_store or o.kind not in (OpKind.ENV_STORE_IMM, OpKind.ENV_STORE_REG) or \
            len(w) != 1 or any("r" in x.rw for x in o.env):
        out.append(f"field_not_deletable_class (not a plain env store: {o.text})")
    else:
        fld = w[0].field
        if not w[0].classified or contract.deletable_class(fld) is None:
            out.append(f"{contract.not_deletable_reason(fld) or 'field_not_deletable_class'} "
                       f"({fld})")
    xs = sweep(bytes(p.new_bytes), 0)
    if not xs or any(x.bad or not x.mnemonic.startswith("nop") for x in xs) or \
            sum(x.size for x in xs) != len(p.new_bytes):
        out.append("b4 replacement is not NOPs only")
    return out


def _b4_pair_problems(unit: Any, hostops: Any, patch: Any, contract: Any,
                      anchors: frozenset[int]) -> list[str]:
    from .analysis.syncdead import b4_pair_allowed, b4_widen_move, nop_bytes

    start, end = patch.host_off, patch.host_off + len(patch.old_bytes)
    if not b4_pair_allowed(unit, start, end, anchors):
        return ["b4 pair must have no independent interior target"]
    ops = [op for op in hostops.ops if start <= op.off and op.end <= end]
    if not (len(ops) == 2 and ops[0].off == start
            and ops[0].end == ops[1].off and ops[1].end == end):
        return ["b4 pair must cover two consecutive host instructions"]
    if patch.template_id == "b4_absorb_nop":
        side = patch.justification.rsplit(":", 1)[-1]
        if side not in ("left", "right"):
            return ["b4 absorption must identify the dead store"]
        victim, keep = ops if side == "left" else reversed(ops)
        expected = b4_widen_move(unit.code[keep.off:keep.end], victim.end - victim.off)
        if expected is None or patch.new_bytes != expected:
            return ["b4 absorption must preserve the neighboring MOV"]
        ops = [victim]
    elif patch.new_bytes != nop_bytes(end - start):
        return ["b4 pair must be one canonical NOP"]
    problems = []
    classes = []
    for op in ops:
        original = unit.code[op.off:op.end]
        part = type(patch)(patch.target, op.off, original, nop_bytes(len(original)) or b"",
                           "b4_nop_store", "")
        problems.extend(_b4_deletion_problems(hostops, part, contract))
        classes.append(contract.deletable_class(op.store_field))
    claim = [part.split(":", 1)[0] for part in patch.justification.split("|")]
    if classes != claim:
        problems.append("b4 pair admission classes do not match the original stores")
    return problems


def validate_firmware_v7(snapshot: Any, link: Any, art_dir: str | os.PathLike, *,
                         sidecar: Mapping[str, Any] | None = None,
                         runtime: Mapping[str, Any] | None = None,
                         v7_exes: Iterable[str] = (),
                         trusted_v7_exes: Iterable[str] = (),
                         skip_reimport: bool = False) -> tuple[Validation, Any]:
    """Structural, recovery and reimport checks for firmware-region artifacts."""
    from .formats.supercache import (build_directory, decode_directory, loader_requirement,
                                read_region_directory, region_snapshot_id)

    v = Validation()
    path = Path(art_dir) / "cache.sc"
    try:
        directory = read_region_directory(path)
        out = read_sc(path)
    except (OSError, ScFormatError, ValueError) as exc:
        v.add("V1", "firmware_directory", False, str(exc), "sc7_directory")
        return v, None
    v.add("V1", "firmware_directory", True,
          f"{directory.n_regions} regions, {directory.n_members} members, "
          f"{directory.n_edges} internal edges")
    trusted = directory.trusted
    v.add("V1", "version", out.header.version == 7 and out.header.reserved == 1,
          f"version={out.header.version} features={out.header.reserved:#x}")
    public_ok = (out.record_bytes == tuple(u.record for u in link.units) and
                 [u.body for u in out.units()] == [u.body for u in link.units])
    v.add("V1", "public_records", public_ok,
          "public records and independently reachable TB bytes preserved")
    linked_members = [m for r in link.firmware_regions for m in r.members]
    v.add("V1", "member_count", len(linked_members) == directory.n_members,
          f"linked {len(linked_members)}, directory {directory.n_members}")
    expected_directory = build_directory(link, {u.uid: u.new_tb_offset for u in link.units})
    directory_matches = directory == expected_directory
    v.add("V1", "firmware_directory_matches_link", directory_matches,
          "directory header, arrays, hashes and artifact identity match the linked plan"
          if directory_matches else "directory differs from the linked plan")
    bad_edges = []
    bad_descriptors = []
    from .formats.enums import Encoding, SiteKind

    for region in link.firmware_regions:
        for member in region.members:
            for exit_id, field, target in member.patched_edges:
                disp = int.from_bytes(member.code[field:field + 4], "little", signed=True)
                actual = member.tc_offset + field + 4 + disp
                expected = region.members[target].tc_offset + (
                    region.trusted_entry_offset if region.trusted else 0)
                if actual != expected:
                    bad_edges.append(f"{member.source_uid}/{exit_id}: {actual:#x}!={expected:#x}")
            unit = member.effective_unit
            if unit is None:
                continue
            for site in unit.sites:
                if site.kind != SiteKind.MOVI_EXIT_TB_PTR:
                    continue
                expected = snapshot.header.code_address + member.tb_offset + site.aux
                if site.enc == Encoding.RIPREL32 and site.width == 4:
                    disp = int.from_bytes(member.code[site.field_off:site.field_off + 4],
                                          "little", signed=True)
                    actual = (snapshot.header.code_address + member.tc_offset +
                              site.field_off + 4 + disp)
                elif site.enc == Encoding.IMM64 and site.width == 8:
                    actual = int.from_bytes(member.code[site.field_off:site.field_off + 8],
                                            "little")
                else:
                    bad_descriptors.append(
                        f"{member.source_uid}/+{site.field_off:#x}: unsupported encoding")
                    continue
                if actual != expected:
                    bad_descriptors.append(
                        f"{member.source_uid}/+{site.field_off:#x}: "
                        f"{actual:#x}!={expected:#x}")
    v.add("V4", "internal_edges", not bad_edges,
          f"{directory.n_edges} internal transfers target private members"
          if not bad_edges else _few(bad_edges))
    shared = sum(1 for r in link.firmware_regions
                 if r.trusted and not getattr(r, "member_descriptors", False))
    v.add("V4", "private_descriptor_refs", not bad_descriptors,
          ("every EXIT_TB result names its own member descriptor with its original "
           "exit index" if trusted and not shared else
           "every EXIT_TB result names the region's shared descriptor (legacy layout) or "
           "its own member descriptor, with its original exit index" if trusted else
           "every EXIT_TB result names its actual private member descriptor")
          if not bad_descriptors else _few(bad_descriptors))
    # QEMU arms each residual goto_tb slot of a member descriptor from the
    # member source's OUTPUT record and dies at load unless the copied slot is
    # a reset, 4-byte aligned goto_tb.  Mirror that check here.  Skip flags
    # must name exactly the slots the output record gained over the source
    # the member copied (always 0 here: this path validates firmware-only v7).
    from .link import added_goto_tb_slots, residual_goto_tb_slots

    out_records = {u.uid: u.record for u in link.units}
    snapshot_units = {u.uid: u for u in snapshot.units()}
    bad_slots: list[str] = []
    chainable_slots = 0
    skipped_slots = 0
    md_regions = 0
    for ri, region in enumerate(link.firmware_regions):
        if not getattr(region, "member_descriptors", False):
            continue
        md_regions += 1
        for mi, member in enumerate(region.members):
            record = out_records.get(member.source_uid)
            if record is None:
                bad_slots.append(f"region {ri} member {mi}: no output record")
                continue
            skip = getattr(member, "skip_slots", 0)
            source = snapshot_units.get(member.source_uid)
            want = 0 if source is None else added_goto_tb_slots(source.record, record)
            if skip != want:
                bad_slots.append(f"region {ri} member {mi} ({member.source_uid}): skip flags "
                                 f"{skip:#x} != added slots {want:#x}")
            skipped_slots += bin(skip).count("1")
            count, problems = residual_goto_tb_slots(
                record, member.code, member.tc_offset,
                internal_fields=(field for _, field, _ in member.patched_edges),
                code_address=snapshot.header.code_address, skip_slots=skip)
            chainable_slots += count
            bad_slots += [f"region {ri} member {mi} ({member.source_uid}): {p}"
                          for p in problems]
    v.add("V4", "residual_exit_slots", not bad_slots,
          (f"{chainable_slots} chainable residual goto_tb slots in {md_regions} "
           f"member-descriptor regions ({skipped_slots} B3 slots skipped)"
           if trusted else "no trusted regions")
          if not bad_slots else _few(bad_slots))
    by_uid = {u.uid: u for u in snapshot.units()}
    changed_members = [m for m in linked_members if m.patches]
    if changed_members:
        from .formats.layouts import SC_CODE_OFFSET
        failures = []
        with path.open("rb") as stream:
            for member in changed_members:
                original = by_uid.get(member.source_uid)
                for patch in member.patches:
                    a = patch.host_off
                    stream.seek(SC_CODE_OFFSET + member.tc_offset + a)
                    if (original is None or original.code[a:a + len(patch.old_bytes)] != patch.old_bytes
                            or stream.read(len(patch.new_bytes)) != patch.new_bytes):
                        failures.append(f"{member.source_uid}/{member.inline_context}/+{a:#x}")
        v.add("V4", "private_rewrites", not failures,
              _few(failures) if failures else f"{len(changed_members)} rewritten member copies")
    bad_origin = [m.source_uid for m in linked_members
                  if m.source_uid not in by_uid or
                  by_uid[m.source_uid].content_hash != m.source_hash or
                  m.effective_unit is None or
                  m.effective_unit.key != by_uid[m.source_uid].key]
    if trusted and linked_members:
        from .link import trusted_firmware_entry_problem

        # Translation context must agree within each private region.  Separate
        # captured call sites may legitimately have different flags/cs_base/
        # cflags, so comparing every region with the first region's entry
        # falsely rejects otherwise exact source identities.
        for region in link.firmware_regions:
            entry = region.members[region.entry_member]
            if entry.effective_unit is None:
                continue
            entry_key = entry.effective_unit.key
            entry_context = (entry_key.flags, entry_key.cs_base, entry_key.cflags)
            bad_origin += [m.source_uid for m in region.members
                           if m.effective_unit is not None and
                           (m.effective_unit.key.flags, m.effective_unit.key.cs_base,
                            m.effective_unit.key.cflags) != entry_context]
        bad_origin += [f"{m.source_uid}:{trusted_firmware_entry_problem(m.effective_unit)}"
                       for m in linked_members if m.effective_unit is not None and
                       trusted_firmware_entry_problem(m.effective_unit) is not None]
        from .formats.enums import RunInfoFlag

        if snapshot.run_info is None or snapshot.run_info.flags & RunInfoFlag.ICOUNT_ENABLED:
            bad_origin.append("trusted_icount_active")
    v.add("V5", "source_identity", not bad_origin,
          "every private member binds its exact source content hash and full key"
          if not bad_origin else _few(bad_origin))
    bad_recovery = []
    recovered = 0
    for member in linked_members:
        if trusted:
            if member.search:
                bad_recovery.append(f"{member.source_uid}: trusted member has search data")
            continue
        unit = member.effective_unit
        if unit is None:
            bad_recovery.append(f"{member.source_uid}: missing effective unit")
            continue
        try:
            search = decode_search(member.search, unit.icount, is_pcrel(unit.key.cflags),
                                   pc=ScRecord.from_bytes(unit.record).pc)
        except ValueError as exc:
            bad_recovery.append(f"{member.source_uid}: {exc}")
            continue
        for point in unit.recovery:
            recovered += 1
            got = unwind(search, point.host_return_offset)
            if got is None or got[0] != point.insn or tuple(got[1]) != tuple(point.words):
                bad_recovery.append(f"{member.source_uid}/{point.id}")
    v.add("V6", "private_recovery", not bad_recovery,
          ("trusted contract deliberately omits live recovery metadata" if trusted else
           f"{recovered} recovery points preserved")
          if not bad_recovery else _few(bad_recovery))
    lr = None if sidecar is None else sidecar.get("loader_requirement")
    required_loader = loader_requirement(directory)
    v.add("V7", "loader_requirement", lr == required_loader,
          f"{lr} (expected {required_loader})")
    ri = runtime if runtime is not None else snapshot.runtime
    exe = _ri_exe(ri)
    caps = (trusted_v7_capable_exes(trusted_v7_exes) if trusted else
            v7_capable_exes(v7_exes))
    v.add("V7", "v7_capable_runtime", exe is not None and exe in caps,
          f"RuntimeIdentity exe {exe} {'is' if exe in caps else 'is not'} a v7-capable "
          f"firmware-region binary ({len(caps)} known)", "v7_runtime_required")
    result = None
    if not skip_reimport:
        try:
            result = reimport(art_dir, snapshot)
            decoded = decode_directory(directory)
            expected_regions = [
                {**row,
                 "members": decoded["members"][row["first_member"]:
                                                   row["first_member"] + row["n_members"]],
                 "origins": decoded["origins"][row["first_member"]:
                                                   row["first_member"] + row["n_members"]],
                 "edges": decoded["edges"][row["first_edge"]:
                                             row["first_edge"] + row["n_edges"]]}
                for row in decoded["regions"]]
            ok = (result.snapshot.snapshot_id == region_snapshot_id(path) and
                  list(result.snapshot.firmware_regions) == expected_regions)
            v.add("V8", "reimport", ok,
                  f"snapshot {result.snapshot.snapshot_id}; "
                  f"{len(result.snapshot.firmware_regions)} firmware regions")
        except Exception as exc:  # noqa: BLE001 - validation records importer refusal
            v.add("V8", "reimport", False, str(exc), "reimport_failed")
    else:
        v.add("V8", "reimport", None, "explicitly skipped")
    v.add("V24", "firmware_region_contract",
          not bad_edges and not bad_descriptors and not bad_origin and not bad_recovery
          and not bad_slots,
          "copied members, guarded fallbacks, internal targets and recovery validated")
    return v, result


def _account_helper_slots(unit, linked, code_address, allowed):
    """Account for the exact before/after words of captured pool-indirect calls in V2."""
    from .formats.enums import Encoding, SiteKind

    issues = []
    seen = set()
    sites = {site.field_off: site for site in unit.sites
             if site.kind == SiteKind.HELPER_CALL and site.enc == Encoding.POOL_INDIRECT}
    def owns_word(entry, slot, before):
        if (entry.slot_off, entry.nlong, entry.rtype, entry.addend, entry.data0) != (slot, 1, 2, -4, before):
            return False
        field = entry.user_field_off
        site = sites.get(field)
        if (site is None or site.value != before or site.width != 4 or site.insn_off + 2 != field
                or not 0 <= site.insn_off <= unit.ldst_end - 6):
            return False
        for code in (unit.code, linked.body):
            displacement = int.from_bytes(code[field:field + 4], "little", signed=True)
            if code[site.insn_off:field] != b"\xff\x15" or field + 4 + displacement != slot:
                return False
        return True

    for slot, before, after in linked.rebound_helper_slots:
        if (slot in seen or unit.pool_start is None or not unit.pool_start <= slot <= unit.pool_end - 8
                or (code_address + unit.tc_offset + linked.delta + slot) % 8
                or slot + 8 > len(linked.body) or not 0 < after < 1 << 64 or before == after
                or int.from_bytes(unit.code[slot:slot + 8], 'little') != before
                or int.from_bytes(linked.body[slot:slot + 8], 'little') != after):
            issues.append(f"{unit.uid}: invalid helper pool word @{slot}")
            continue
        seen.add(slot)
        users = [p for p in unit.pool if p.slot_off < slot + 8 and slot < p.slot_off + 8 * p.nlong]
        if not users or not all(owns_word(p, slot, before) for p in users):
            issues.append(f"{unit.uid}: unowned helper pool word @{slot}")
            continue
        allowed[slot:slot + 8] = b"\1" * 8
    return issues


def validate_b3(snapshot: Any, link: Any, art_dir: str | os.PathLike, *,
                plan: Any = None, sidecar: Mapping[str, Any] | None = None,
                layout: Any = None, semantic_exes: Iterable[str] = (),
                v7_exes: Iterable[str] = (),
                trusted_v7_exes: Iterable[str] = (),
                runtime: Mapping[str, Any] | None = None, scparse: Any = None,
                sc6parse: Any = None, regions: Sequence[Mapping[str, Any]] | None = None,
                hot_set_bytes: int | None = None, growth_fraction: float = 0.10,
                need_d2: bool = False, need_d3: bool = False,
                passes_byte_delta: Mapping[str, int] | None = None,
                skip_reimport: bool = False,
                summaries: Sequence[Mapping[str, Any]] | None = None,
                hostsym: Mapping[str, Any] | Any | None = None
                ) -> tuple[Validation, Any]:
    """V1-V9 (relaxed for declared B3/B4 edits), V11, V13 (structural), V15-V17,
    V19, V21, V23 on the files in ``art_dir`` written from ``link`` (a
    :class:`~scopt.link.LinkResultV2`), plus V20 (WP17 body) and skip rows for
    the bodies other WPs own (V12, V14, V18: WP19/WP20; V22: WP23).

    ``runtime`` overrides the snapshot's RuntimeIdentity (the identity the
    artifact targets; V7/V20). ``layout`` is the EnvLayout (default: found for
    the identity's exe, else the snapshot's). ``regions`` are the output
    CacheRegion rows (tb_singleton + multi_tb) to check (V19); default: built
    from the re-import.

    ``hostsym`` carries the WP19 inputs (the caller runs the kernel): ``equiv``
    ((label, Verdict) per changed unit, V12), ``entailment`` ((label, Verdict)
    per guarded R', V13 path part), ``facts`` (V14 items) and ``selftest`` (the
    V18 self-test document). Without it, V12/V14/V18 (and V13 when the link has a
    guarded slot) are ``not_run`` rows and :func:`package_b3` refuses an edited plan
    (``certification_not_run``). With it, the V12/V13/V14 ``coverage`` rows
    (:func:`coverage_rows`) require a certifying verdict for every label the link
    needs (:func:`scopt.validate_sym.link_check.required_hostsym`); verdicts for
    labels the link does not need never count.
    ``hostsym`` may also be a callable ``(snapshot, link) -> mapping``
    (:func:`scopt.validate_sym.link_check.hostsym_inputs`), which runs the
    kernel on this ``link``; :func:`package_b3` passes it through.
    """
    if getattr(link, "firmware_regions", ()) and getattr(link, "ext", None) is not None:
        # The composed subtype (sc6 + trusted regions) is published compile-only;
        # neither auditor below understands both payloads, so refuse rather
        # than give a verdict on half of the file.
        v = Validation()
        v.add("V1", "composed_v7_audit", False,
              "composed v7 (semantic extension + firmware regions) has no auditor",
              "composed_v7_audit_unsupported")
        return v, None
    if getattr(link, "firmware_regions", ()):
        return validate_firmware_v7(snapshot, link, art_dir, sidecar=sidecar,
                                    runtime=runtime, v7_exes=v7_exes,
                                    trusted_v7_exes=trusted_v7_exes,
                                    skip_reimport=skip_reimport)
    from .formats.envlayout_v1 import find_envlayout
    from .formats.sc_semantic import KIND_SPEC, read_semantic_cache, semantic_snapshot_id, sc6parse_compare
    from .guard import GuardError, GuardOffsets, decode_guard, guard_key
    from .link import lookup_tails, tb_ret_abs_of

    v = Validation()
    art = Path(art_dir)
    out_path = art / "cache.sc"
    t0 = time.monotonic()
    h_in = snapshot.header
    in_units = {u.uid: u for u in snapshot.units()}
    eff = dict(getattr(link, "effective", {}) or {})
    grown = dict(getattr(link, "grown", {}) or {})
    rewritten = dict(getattr(link, "rewritten", {}) or {})
    ri = dict(runtime) if runtime is not None else (
        dict(snapshot.runtime) if snapshot.runtime is not None else None)
    if layout is None:
        layout = find_envlayout((ri or {}).get("qemu_sha256")) or \
            find_envlayout((snapshot.runtime or {}).get("qemu_sha256"))
    ca, cs = h_in.code_address, h_in.code_size

    # ---- V1 structural (v6-aware) -------------------------------------------------
    f6 = read_semantic_cache(out_path)
    out = f6.sc
    has_ext = f6.has_ext
    want_v = 7
    hdr_fields = [k for k in h_in.__dataclass_fields__
                  if k not in ("checksum", "record_count", "version", "reserved")]
    diff = [k for k in hdr_fields if getattr(out.header, k) != getattr(h_in, k)]
    v.add("V1", "header_equal", not diff,
          "header equal except checksum/record_count (and version/feature_flags for v6)"
          if not diff else _few(diff))
    expected_reserved = ((1 << 31) | (0 if f6.ext is None else f6.ext.features(
        rewritten=bool(grown or rewritten)))) if getattr(link, "ext", None) is not None else 0
    v.add("V1", "version", out.header.version == want_v and
          out.header.reserved == expected_reserved,
          f"version {out.header.version} (expected {want_v}), feature_flags "
          f"{out.header.reserved:#x}")
    v.add("V1", "record_count", out.header.record_count == len(link.units),
          f"{out.header.record_count} records for {len(link.units)} units")
    v.add("V1", "header_valid", out.loadable, _few(out.header_problems) or "valid_header ok")
    v.add("V1", "records_valid", out.loadable and not out.skipped and
          len(out.valid_slots) == len(link.units),
          f"{len(out.valid_slots)}/{len(link.units)} records pass load_records")
    sf = f6.structural_findings() if out.loadable else []
    v.add("V1", "canonical", out.loadable and not sf,
          "tb%64, tc-tb, disjoint, >= prologue, zero outside records/ext/variants, exact size"
          if not sf else _few([f"{x.code} {x.detail}" for x in sf]))
    lim = arena_limit(h_in)
    v.add("V1", "max_end_bound", f6.max_end < lim,
          f"max_end (records and variants) {f6.max_end:#x} < {lim:#x}")
    out_uids = out.unit_ids() if out.loadable else []
    in_uids = [u.uid for u in snapshot.units()]
    v.add("V1", "slot_order", out_uids == in_uids, f"{len(out_uids)} units in input slot order"
          if out_uids == in_uids else "UnitId order differs")
    rec_eq = out.loadable and [out.record_bytes[i] for i in out.valid_slots] == \
        [u.record for u in link.units] and \
        [out.bodies[i] for i in out.valid_slots] == [u.body for u in link.units] and \
        list(f6.variant_bodies) == [x.body for x in getattr(link, "variants", ())]
    v.add("V1", "written_equals_linked", rec_eq, "records, arena bytes and variant bodies read "
          "back equal the linker output")
    ok2, det2 = scparse_compare(out_path, out, script=scparse)
    v.add("V1", "second_parser", ok2, det2)

    # ---- V2 byte diff, relaxed ---------------------------------------------------------
    bad2 = []
    has_rebindings = any(lu.rebound_helper_slots for lu in link.units)
    for lu in link.units:
        u = in_units[lu.uid]
        if lu.uid in grown:
            g = grown[lu.uid]
            if lu.rebound_helper_slots:
                bad2.append(f"{lu.uid}: unexpected helper rebinding in a grown unit")
            allowed = bytearray(len(lu.body))
            for f in g.unit.reloc.fixups:
                allowed[f.field_off:f.field_off + f.width] = b"\1" * f.width
            for spec, _st in g.stubs:
                allowed[spec.tail_off:spec.tail_off + 11] = b"\1" * 11
            allowed[u.tc_size:g.unit.tc_size] = b"\1" * (g.unit.tc_size - u.tc_size)
            for p in rewritten.get(lu.uid, ()):
                allowed[p.host_off:p.host_off + len(p.old_bytes)] = b"\1" * len(p.old_bytes)
            new_code = lu.body[:g.unit.tc_size]
            d = [i for i in range(u.tc_size) if new_code[i] != u.code[i] and not allowed[i]]
            if d:
                bad2.append(f"{lu.uid}: grown unit differs outside declared ranges at {d[:4]}")
            if lu.body[g.unit.tc_size:] != u.search:
                bad2.append(f"{lu.uid}: search bytes changed")
            continue
        old = u.code + u.search
        if len(old) != len(lu.body):
            bad2.append(f"{lu.uid}: length")
            continue
        allowed = bytearray(len(old))
        if lu.rebound_helper_slots:
            bad2.extend(_account_helper_slots(u, lu, ca, allowed))
        if lu.moved:
            for f in u.reloc.fixups:
                allowed[f.field_off:f.field_off + f.width] = b"\1" * f.width
        for p in rewritten.get(lu.uid, ()):
            allowed[p.host_off:p.host_off + len(p.old_bytes)] = b"\1" * len(p.old_bytes)
        d = [i for i, (a, b) in enumerate(zip(old, lu.body)) if a != b and not allowed[i]]
        if d:
            bad2.append(f"{lu.uid}: bytes differ outside declared edits at {d[:4]}")
    v.add("V2", "byte_diff", not bad2,
          f"{len(grown)} grown, {len(rewritten)} rewritten, "
          f"{sum(lu.moved for lu in link.units)} relocated units differ only in declared ranges "
          "(fixups, tails, stubs, patches, helper pool words)" if not bad2
          else _few(bad2))

    # ---- V3 / V4 --------------------------------------------------------------------------
    bad3, bad4 = [], []
    nfix = 0
    for lu in link.units:
        if not lu.moved and lu.uid not in grown:
            continue
        e = eff.get(lu.uid, in_units[lu.uid])
        probs, targets = decode_compare(e, lu, ca, cs)
        bad3 += [f"{lu.uid} {p}" for p in probs]
        for f in e.reloc.fixups:
            if e.pool_start is not None and f.field_off >= e.pool_start:
                continue  # stub fixups: checked by the stub decode below
            nfix += 1
            t = targets.get(f.field_off)
            if t is None:
                bad4.append(f"{lu.uid} fixup @{f.field_off}: no decoded reference")
            elif f.rule == "rel_minus_delta" and t[0] != t[1]:
                bad4.append(f"{lu.uid} fixup @{f.field_off}: target {t[0]:#x} -> {t[1]:#x}")
            elif f.rule == "abs_plus_delta" and t[1] != t[0] + lu.delta:
                bad4.append(f"{lu.uid} fixup @{f.field_off}: abs {t[0]:#x} -> {t[1]:#x}")
        if lu.uid in grown:  # the stubs decode to the same guard after the move
            g = grown[lu.uid]
            for _spec, st in g.stubs:
                try:
                    r0 = ScRecord.from_bytes(g.unit.record)
                    rec = ScRecord.from_bytes(lu.record)
                    reg0 = {n: (r0.jmp_insn_offset[n], r0.jmp_reset_offset[n]) for n in (0, 1)
                            if r0.jmp_insn_offset[n] != NONE16}
                    reg1 = {n: (rec.jmp_insn_offset[n], rec.jmp_reset_offset[n])
                            for n in (0, 1) if rec.jmp_insn_offset[n] != NONE16}
                    a = decode_guard(g.unit.code, st.off, tc_abs=ca + g.unit.tc_offset,
                                     struct_off=g.unit.tb_offset - g.unit.tc_offset,
                                     registered=reg0)
                    b = decode_guard(lu.body[:g.unit.tc_size], st.off,
                                     tc_abs=ca + rec.tc_offset,
                                     struct_off=rec.tb_offset - rec.tc_offset, registered=reg1)
                    if (a.atoms, a.slots, a.pool_slot_off, a.tb_ret_abs, a.end) != \
                            (b.atoms, b.slots, b.pool_slot_off, b.tb_ret_abs, b.end):
                        bad4.append(f"{lu.uid} stub @{st.off}: differs after the move")
                except GuardError as ge:
                    bad3.append(f"{lu.uid} stub @{st.off}: {ge}")
    v.add("V3", "redecode", not bad3,
          "moved units: same tiling, mnemonics and semantic targets; stubs decode" if not bad3
          else _few(bad3))
    v.add("V4", "fixup_targets", not bad4, f"{nfix} fixup fields keep their targets; stubs keep "
          "tb_ret and pool targets" if not bad4 else _few(bad4))
    bad4b = []
    for lu in link.units:
        e = eff.get(lu.uid, in_units[lu.uid])
        rec = ScRecord.from_bytes(lu.record)
        tc_abs = ca + rec.tc_offset
        for off in rec.jmp_insn_offset:
            if off != NONE16 and ((tc_abs + off) % 4 or lu.body[off:off + 4] != b"\0\0\0\0"):
                bad4b.append(f"{lu.uid} jump field @{off}")
        if e.pool_start is not None and (tc_abs + e.pool_start) % 8:
            bad4b.append(f"{lu.uid} pool @{e.pool_start} not 8-aligned")
    v.add("V4", "goto_tb_and_pool_alignment", not bad4b,
          "registered jump fields 4-aligned and zero; pools 8-aligned" if not bad4b
          else _few(bad4b))

    # ---- V5 identity (relaxed) ----------------------------------------------------------
    def ident(uid: str, rec: ScRecord) -> tuple:
        return (uid, rec.page_addr0, rec.page_addr1, rec.flags, rec.cs_base, rec.cflags,
                rec.guest_hash, rec.guest_size, rec.icount)
    mi = Counter(ident(u.uid, ScRecord.from_bytes(u.record)) for u in snapshot.units())
    mo = Counter(ident(uid, out.records[i]) for uid, i in zip(out_uids, out.valid_slots))
    v.add("V5", "unit_multiset", mi == mo, f"{sum(mo.values())} units, none added or dropped"
          if mi == mo else "unit multiset differs")
    bad5 = []
    for uid, i in zip(out_uids, out.valid_slots):
        if uid not in in_units:  # e.g. a duplicated record (the unit multiset fails too)
            bad5.append(f"{uid}: not an input unit")
            continue
        r_in = ScRecord.from_bytes(in_units[uid].record)
        r_out = out.records[i]
        declared = set()
        if uid in grown and grown[uid].registered:
            declared = {si.slot_n for _, st in grown[uid].stubs for si in st.slots}
        for n in (0, 1):
            if n in declared:
                if r_in.jmp_insn_offset[n] != NONE16:
                    bad5.append(f"{uid}: declared slot {n} was registered in the input")
                continue
            if (r_out.jmp_insn_offset[n], r_out.jmp_reset_offset[n]) != \
                    (r_in.jmp_insn_offset[n], r_in.jmp_reset_offset[n]):
                bad5.append(f"{uid}: jump offsets of slot {n} changed")
        if out.bodies[i][r_out.tc_size:] != in_units[uid].search:
            bad5.append(f"{uid}: search data")
    vb = list(getattr(link, "variants", ()))
    nvar_ext = 0 if f6.ext is None else len(f6.ext.variants)
    if nvar_ext != len(vb) or (plan is not None and len(vb) != len(plan.variants)):
        bad5.append(f"variants: ext {nvar_ext}, linked {len(vb)}, declared "
                    f"{None if plan is None else len(plan.variants)}")
    v.add("V5", "identity_relaxed", not bad5,
          f"every original unit present (key, guest hash/size, icount, jump offsets except "
          f"declared guarded slots, search data); {len(vb)} declared variants" if not bad5
          else _few(bad5))

    # ---- V6 recovery ------------------------------------------------------------------------
    bad6, npts = [], 0
    for lu in link.units:
        e = eff.get(lu.uid, in_units[lu.uid])
        if not e.recovery:
            continue
        rec = ScRecord.from_bytes(lu.record)
        try:
            rows = decode_search(lu.body[rec.tc_size:], e.icount, is_pcrel(rec.cflags), pc=rec.pc)
        except ValueError as ex:
            bad6.append(f"{lu.uid}: search {ex}")
            continue
        for p in e.recovery:
            npts += 1
            got = unwind(rows, p.host_return_offset)
            if got is None or got[0] != p.insn or tuple(got[1]) != tuple(p.words):
                bad6.append(f"{lu.uid} {p.id}")
    v.add("V6", "unwind", not bad6, f"{npts} recovery points unwind at the new placement"
          if not bad6 else _few(bad6))

    # ---- V7 compat (v6 clause) ---------------------------------------------------------------
    rt = ("runtime_signature", "code_address", "code_size", "prologue_end", "tb_size",
          "target_page_bits", "host_page_size")
    d7 = [k for k in rt if getattr(out.header, k) != getattr(h_in, k)]
    v.add("V7", "runtime_fields_copied", not d7, _few(d7) or ", ".join(rt))
    b = snapshot.bundle
    v.add("V7", "bundle", b is not None and b.get("bundle_id") == _bundle_id(b),
          f"bundle_id {None if b is None else b.get('bundle_id')}", "identity_missing:bundle")
    v.add("V7", "runtime_identity", ri is not None and ri.get("runtime_identity_id") ==
          content_id(ri, "runtime_identity_id"), f"{None if ri is None else ri.get('runtime_identity_id')}",
          "identity_missing:runtime_identity")
    if ri is not None:
        v.add("V7", "supercache_flat", ri.get("supercache_flat") is False,
              f"supercache_flat={ri.get('supercache_flat')!r}", "unsupported_flat")
    lr = None if sidecar is None else sidecar.get("loader_requirement")
    from .formats.supercache import LOADER_V7_CANONICAL
    want_lr = LOADER_V7_CANONICAL
    v.add("V7", "loader_requirement", None if sidecar is None else lr == want_lr,
          f"{lr} (expected {want_lr})" if sidecar is not None
          else f"no sidecar given (checked by package_b3; expected {want_lr})")
    if has_ext:
        exe = _ri_exe(ri)
        caps = semantic_capable_exes(semantic_exes)
        v.add("V7", "v6_capable_runtime", exe is not None and exe in caps,
              f"RuntimeIdentity exe {exe} {'is' if exe in caps else 'is not'} a v6-capable "
              f"(qint-v6) binary ({len(caps)} known)", "v6_runtime_required")

    # ---- V8 provenance / re-import ------------------------------------------------------------
    out_sid = semantic_snapshot_id(f6) if out.loadable else None
    res = None
    if not skip_reimport:
        try:
            res = reimport(art, snapshot)
        except Exception as ex:  # noqa: BLE001 - fail closed
            v.add("V8", "reimport", False, f"{type(ex).__name__}: {ex}", "reimport_failed")
    if res is not None:
        v.add("V8", "reimport_snapshot_id", res.snapshot.snapshot_id == out_sid,
              f"{res.snapshot.snapshot_id}")
        bad8, bad3b = [], []
        linked_units = link.by_uid()
        for u2 in res.snapshot.units():
            e = eff.get(u2.uid) or in_units.get(u2.uid)
            if e is None:
                bad8.append(f"{u2.uid}: not in input")
                continue
            if (_status(u2), u2.reloc.reasons, u2.origin) != (_status(e), e.reloc.reasons,
                                                              e.origin):
                bad8.append(f"{u2.uid}: {_status(e)}{list(e.reloc.reasons)} -> "
                            f"{_status(u2)}{list(u2.reloc.reasons)}")
            lu = linked_units[u2.uid]
            rebased_fixups = [
                (*row[:5], row[5] + lu.delta
                 if row[2] == "abs_plus_delta" and row[5] is not None else row[5])
                for row in _fixup_rows(e)
            ]
            if _fixup_rows(u2) != rebased_fixups:
                bad3b.append(f"{u2.uid}: fixups differ")
            if (u2.native_fragments, u2.splice_applied, u2.inline_start) != (
                    e.native_fragments, e.splice_applied, e.inline_start):
                bad8.append(f"{u2.uid}: reimported native provenance differs")
            if (u2.stub_start, [(p.host_return_offset, p.insn) for p in u2.recovery]) != \
                    (e.stub_start, [(p.host_return_offset, p.insn) for p in e.recovery]):
                bad3b.append(f"{u2.uid}: stub_start {e.stub_start}->{u2.stub_start} or recovery "
                             f"points {len(e.recovery)}->{len(u2.recovery)} differ")
        v.add("V8", "reimport_status", not bad8,
              f"{len(res.snapshot.units())} units keep status, reasons and origin" if not bad8
              else _few(bad8))
        v.add("V3", "two_sided_reimport", not bad3b and not bad8,
              "re-import: same fixups, stub starts and recovery points; 0 unexplained/missing "
              "references" if not (bad3b or bad8) else _few(bad3b + bad8))
        vbad = [r for r in res.variants if not r.get("ok")]
        v.add("V8", "reimport_variants", not vbad and len(res.variants) == nvar_ext,
              f"{len(res.variants)} variants re-imported (VARIANT chunks: bytes == relocate(C) "
              "+ patches)" if not vbad else _few([f"{r['variant_index']}: {r['problems']}"
                                                  for r in vbad]))
    if sidecar is not None:
        errs = A.sidecar_errors(sidecar)
        v.add("V8", "sidecar_schema", not errs, _few(errs) or "artifact_sidecar.v1")
        required_features = ["bmi2"] if any(
            p.template_id == "tlb_index_rorx" for ps in rewritten.values() for p in ps) else []
        if required_features or "x_required_host_features" in sidecar:
            v.add("V8", "host_features", sidecar.get("x_required_host_features", []) == required_features,
                  "host ISA requirement matches the emitted TLB index folds")
        if "x_helper_spec" in sidecar or captured_helper_spec(snapshot.run_info):
            mode_matches = sidecar.get("x_helper_spec", False) == captured_helper_spec(snapshot.run_info)
            v.add("V8", "helper_spec_matches_capture", mode_matches, "captured helper specialization")

    # ---- V9 / V9' ---------------------------------------------------------------------------
    no_edit = plan is not None and plan.empty and not has_rebindings
    if no_edit and not has_ext:
        same = out.loadable and [out.record_bytes[i] for i in out.valid_slots] == \
            [u.record for u in snapshot.units()] and \
            [out.bodies[i] for i in out.valid_slots] == [u.code + u.search
                                                        for u in snapshot.units()]
        v.add("V9", "identity_v7", same,
              "canonical identity: public records and code bytes equal; v7 has no payload",
              "identity_v7_mismatch")
    elif no_edit and has_ext:
        same = out.loadable and [out.record_bytes[i] for i in out.valid_slots] == \
            [u.record for u in snapshot.units()] and \
            [out.bodies[i] for i in out.valid_slots] == [u.code + u.search
                                                        for u in snapshot.units()] and \
            f6.ext is not None and not (f6.ext.variants or f6.ext.slots or f6.ext.links)
        v.add("V9", "identity_v6", same, "V9': identity-v6: every record and code byte equal, "
              "empty extension table" if same else "identity-v6 differs", "identity_v6_mismatch")
    else:
        v.add("V9", "identity_sha256", None, "not an identity candidate")

    # ---- V11 ext table -----------------------------------------------------------------------
    if has_ext:
        v.add("V11", "ext_rules", f6.problem is None,
              "every §5.3/§5.4 rule (+ WP22 additions) holds offline" if f6.problem is None
              else f"loader would die: {f6.problem[0]}: {f6.problem[1]}",
              None if f6.problem is None else f6.problem[0])
        ok11, det11, _doc = sc6parse_compare(out_path, f6, script=sc6parse)
        v.add("V11", "independent_parser", ok11, det11)
        v.add("V11", "max_end_bound", f6.max_end < lim,
              f"max_end' {f6.max_end:#x} < code_size - host_page - 1024 = {lim:#x}")
        aid = None if f6.ext is None else bytes(f6.ext.artifact_id8).hex()
        side_aid = None if sidecar is None else sidecar.get("x_ext_artifact_id8")
        v.add("V11", "artifact_id", aid not in (None, "0" * 16) and
              (sidecar is None or side_aid == aid),
              f"ext artifact_id8 {aid}; sidecar x_ext_artifact_id8 {side_aid}")
    else:
        v.add("V11", "ext_rules", None, "canonical public-only artifact: no extension table")

    # ---- V13 guarded-chain contract (structural) ------------------------------------------------
    off = None
    try:
        off = GuardOffsets.from_layout(layout)
    except GuardError as ge:
        v.add("V13", "envlayout", False if grown else None, str(ge), "guard_layout_unbound")
    if off is not None:
        adm_lay = ((ri or {}).get("admission") or {}).get("envlayout_id")
        v.add("V13", "envlayout_id", adm_lay is None or adm_lay == off.envlayout_id,
              f"stub EnvLayout {off.envlayout_id}; RuntimeIdentity {adm_lay}",
              "guard_layout_unbound")
    bad13, nst = [], 0
    tb_ret = tb_ret_abs_of(getattr(getattr(snapshot, "working_set", snapshot), "base", snapshot))
    ext_by_src: dict[tuple[int, int], Any] = {}
    if f6.ext is not None:
        ext_by_src = {(s.src_tb_offset, s.slot_n): s for s in f6.ext.slots}
    out_by_uid = {lu.uid: lu for lu in link.units}
    for uid, g in grown.items():
        lu = out_by_uid[uid]
        rec = ScRecord.from_bytes(lu.record)
        src = g.source
        reg = {n: (rec.jmp_insn_offset[n], rec.jmp_reset_offset[n]) for n in (0, 1)
               if rec.jmp_insn_offset[n] != NONE16}
        tails = {t.off: t for t in lookup_tails(src)}
        for spec, st in g.stubs:
            nst += 1
            try:
                dg = decode_guard(lu.body[:rec.tc_size], st.off, tc_abs=ca + rec.tc_offset,
                                  struct_off=rec.tb_offset - rec.tc_offset, offsets=off,
                                  registered=reg)
            except GuardError as ge:
                bad13.append(f"{uid} stub @{st.off}: {ge.detail}")
                continue
            names = [a for a, _, _ in dg.atoms]
            mandatory = ["g_bp", "g_thumb", "g_cond", "g_flags", "g_flags2"]
            predicate = next((t.predicate for t in spec.targets if t.predicate is not None), None)
            if predicate and len(spec.targets) == 2:
                mandatory.extend(("g_pc", predicate.atom))
            else:
                if predicate:
                    mandatory.append(predicate.atom)
                mandatory.extend(["g_pc"] * len(spec.targets))
            if predicate and off is not None:
                wanted = (predicate.atom, off.register_offset(predicate.register), predicate.value)
                if wanted not in dg.atoms:
                    bad13.append(f"{uid}: value check differs from the declared register or constant")
            if names != mandatory:
                bad13.append(f"{uid}: atoms {names}")
            try:
                kf, kf2 = guard_key(spec.key_flags, spec.key_cs_base)
            except GuardError as ge:
                bad13.append(f"{uid}: key_C {ge}")
                kf = kf2 = None
            if (dg.kf, dg.kf2) != (kf, kf2):
                bad13.append(f"{uid}: Kf/Kf2 {dg.kf:#x}/{dg.kf2:#x} != key_C")
            if [x.vaddr for x in dg.slots] != [x.vaddr for x in spec.targets]:
                bad13.append(f"{uid}: g_pc constants {dg.vaddrs}")
            for si, ra in zip(dg.slots, dg.tb_ret_abs):
                if si.reset_kind == "exit_tb" and (tb_ret is None or ra != tb_ret):
                    bad13.append(f"{uid} slot {si.slot_n}: reset jmp {ra} != the snapshot's "
                                 f"tb_ret_addr {tb_ret}")
            t = tails.get(spec.tail_off)
            if t is None:
                bad13.append(f"{uid}: no original tail at +{spec.tail_off:#x}")
                continue
            if dg.f_bytes[:5] != t.raw[:5] or dg.f_bytes[9:] != t.raw[9:] or \
                    dg.pool_slot_off != t.pool_slot_off:
                bad13.append(f"{uid}: F != the original tail (same pool slot)")
            if lu.body[spec.tail_off:spec.tail_off + 11] != b"\xe9" + \
                    (st.off - spec.tail_off - 5).to_bytes(4, "little", signed=True) + b"\xcc" * 6:
                bad13.append(f"{uid}: tail is not jmp S; int3 x6")
            for si, tg in zip(dg.slots, spec.targets):
                want_reset = "exit_tb" if (tg.kind == "GENERAL" and g.registered) else "jmp_F"
                if si.reset_kind != want_reset:
                    bad13.append(f"{uid} slot {tg.slot_n}: reset {si.reset_kind} != {want_reset}")
                if g.registered:
                    if reg.get(tg.slot_n) != (si.field_off, si.reset_off):
                        bad13.append(f"{uid} slot {tg.slot_n}: record jump offsets")
                    se = ext_by_src.get((rec.tb_offset, tg.slot_n))
                    if se is None or se.target_vaddr != tg.vaddr or se.guard_off != dg.off or \
                            se.guard_len != dg.end - dg.off or \
                            (se.kind == KIND_SPEC) != (tg.kind == "SPEC"):
                        bad13.append(f"{uid} slot {tg.slot_n}: ext slot entry disagrees")
            xs = sweep(lu.body[dg.off:dg.end], ca + rec.tc_offset + dg.off)
            calls = [x for x in xs if x.is_call]
            if [x.address - (ca + rec.tc_offset) for x in calls] != [dg.f_off + 3] or \
                    any(x.mnemonic not in ("cmp", "jne", "je", "jmp", "nop", "lea", "movabs",
                                           "mov", "call") for x in xs):
                bad13.append(f"{uid}: stub has a store/call/LDST beyond F's lookup call")
            if layout is not None:
                need = ["regs[15]", "thumb"] if spec.exit_class == "return" else ["regs[15]"]
                ok, det = _must_stores(src, layout, ca, need, spec.tail_off)
                if not ok:
                    bad13.append(f"{uid}: {det}")
    # SPEC key binding, from the written file only (not the plan): for every link,
    # the guard bytes of the SPEC slot must test exactly the lookup key of the
    # general C whose clone it enters (invariant 2). The loader checks only Vc's
    # page offset and the arm-time probe only Vc's ram address and C's MMU index.
    bad13k, nkey = [], 0
    if f6.ext is not None and f6.ext.links and out.loadable and f6.problem is not None:
        # the loader refuses the table (V11 fails with its reason): the entries
        # cannot be trusted to index each other
        v.add("V13", "spec_key_binding", False, f"ext table refused by the loader: "
              f"{f6.problem[0]}", "guard_contract_violation")
    elif f6.ext is not None and f6.ext.links and out.loadable:
        rec_of = {}
        for i in out.valid_slots:
            rec_of[out.records[i].tb_offset] = (out.records[i], out.bodies[i])
        uid_at = {ScRecord.from_bytes(lu.record).tb_offset: lu.uid for lu in link.units}
        for li, lk in enumerate(f6.ext.links):
            nkey += 1
            if not (0 <= lk.slot_index < len(f6.ext.slots)
                    and 0 <= lk.variant_index < len(f6.ext.variants)):
                bad13k.append(f"link {li}: slot/variant index out of range")
                continue
            se = f6.ext.slots[lk.slot_index]
            ve = f6.ext.variants[lk.variant_index]
            p13 = f"link {li} (slot {lk.slot_index} -> variant {lk.variant_index})"
            rr, cr = rec_of.get(se.src_tb_offset), rec_of.get(ve.general_tb_offset)
            if rr is None or cr is None:
                bad13k.append(f"{p13}: R or C record missing")
                continue
            rrec, rbody = rr
            crec = cr[0]
            regr = {n: (rrec.jmp_insn_offset[n], rrec.jmp_reset_offset[n]) for n in (0, 1)
                    if rrec.jmp_insn_offset[n] != NONE16}
            try:
                dk = decode_guard(rbody[:rrec.tc_size], se.guard_off,
                                  tc_abs=ca + rrec.tc_offset,
                                  struct_off=rrec.tb_offset - rrec.tc_offset, offsets=off,
                                  registered=regr)
            except GuardError as ge:
                bad13k.append(f"{p13}: guard does not decode: {ge.detail}")
                continue
            si = next((x for x in dk.slots if x.slot_n == se.slot_n), None)
            if si is None or si.kind != "SPEC" or si.vaddr != se.target_vaddr:
                bad13k.append(f"{p13}: slot {se.slot_n} not a SPEC compare of "
                              f"{se.target_vaddr:#x} in the guard")
                continue
            try:
                want = guard_key(crec.flags, crec.cs_base)
            except GuardError as ge:
                bad13k.append(f"{p13}: C's key not admissible: {ge.detail}")
                continue
            if (dk.kf, dk.kf2) != want:
                bad13k.append(f"{p13}: guard Kf/Kf2 {dk.kf:#x}/{dk.kf2:#x} != C's key "
                              f"{want[0]:#x}/{want[1]:#x}")
            cu = in_units.get(uid_at.get(crec.tb_offset, ""))
            vas = {x & ~1 for x in (getattr(cu, "vaddrs", None) or ())}
            if not vas:
                bad13k.append(f"{p13}: C has no known virtual address")
            elif si.vaddr not in vas:  # exact: a Vc with bit 0 set is not C's pc
                bad13k.append(f"{p13}: Vc {si.vaddr:#x} is not a virtual address of C")
    if nkey:
        v.add("V13", "spec_key_binding", not bad13k,
              f"{nkey} SPEC links: the guard bytes test C's own key (Kf/Kf2 == "
              "guard_key(C.flags, C.cs_base)) and Vc is one of C's virtual addresses"
              if not bad13k else _few(bad13k), "guard_contract_violation")
    if grown or nst:
        v.add("V13", "guard_template", not bad13,
              f"{nst} stubs match a supported guard template with every atom; constants equal the slot "
              "entries and key_C; F equals the tail; resets by kind; R15/thumb stored on every "
              "path; no store/call/LDST but F's call. Rule 6 (no DISAS_EXIT R) holds by "
              "construction: such TBs end in exit_tb(NULL,0) and have no lookup tail"
              if not bad13 else _few(bad13), "guard_contract_violation")
    else:
        v.add("V13", "guard_template", None, "no guarded slot")

    # ---- V15 edit placement -------------------------------------------------------------------
    bad15, npat = [], 0
    from .analysis.hostops import build_hostops
    from .analysis.obs_contract import build_contract

    contract15 = build_contract(layout, ri)
    # close-out (design/closeout-logreg.md §A.2 rule 7): one coverage ring per process, so
    # every matched LOG_REG block of the input snapshot must share one (IDX, CONS, BUF)
    # triple; otherwise no unit with a block may be edited (fail closed)
    from .decode.logreg import blocks_by_uid

    log15 = blocks_by_uid(in_units.values(), layout, ca) if layout is not None else {}
    triples15 = {lb.triple for lb in log15.values()}
    edited15 = set(rewritten) | set(grown) | {vl.src_uid for vl in getattr(link, "variants", ())}
    if len(triples15) > 1:
        for uid in sorted(edited15 & set(log15)):
            bad15.append(f"{uid} (rule 7, {len(triples15)} distinct LOG_REG triples in the "
                         "snapshot): edit_inside_log_block")

    pc_targets = None

    address_roots = None

    def placement(u: Any, patches: Sequence[Any], who: str, body: bytes) -> None:
        nonlocal pc_targets
        pc_folds = {}
        if any(p.template_id == "pc_update_mem_add" for p in patches):
            from .analysis.pc_update import folded_exits, recorded_targets
            from .validate_sym.program import world_of
            if pc_targets is None:
                pc_targets = recorded_targets(snapshot)
            pc_folds = folded_exits(u, world_of(snapshot, layout), pc_targets)
        nonlocal npat, need_d2, need_d3
        if not patches:
            return
        if u.native_fragments:
            from .splice_layout import caller_patch_problem, integer_certificate_ranges

            try:
                protected = integer_certificate_ranges(u)
                for patch in patches:
                    problem = caller_patch_problem(u, patch, protected)
                    if problem:
                        bad15.append(f"{who} @{patch.host_off}: {problem}")
            except ValueError as exc:
                bad15.append(f"{who}: {exc}")
        h = build_hostops(u, layout, ca)
        nonlocal address_roots
        available = {}
        if any(p.template_id == "available_address" for p in patches):
            from .manager_b3 import analysis_unit
            from .passes.reuse_addresses import address_rewrites, placed_address_entries

            if address_roots is None:
                address_roots = placed_address_entries(snapshot, link)
            # A later pass can change a reaching definition or start using a
            # previously dead flag. Recheck with all other rewrites installed.
            before = bytearray(u.code)
            for other in patches:
                if other.template_id != "available_address":
                    off = other.host_off
                    before[off:off + len(other.new_bytes)] = other.new_bytes
            prior = analysis_unit(u, bytes(before))
            available = address_rewrites(prior, build_hostops(prior, layout, ca), ca, address_roots)
        blocks = h.blocks
        pair_anchors = None
        merged_words = None
        for p in patches:
            npat += 1
            a, b = p.host_off, p.host_off + len(p.old_bytes)
            if len(p.old_bytes) != len(p.new_bytes):
                bad15.append(f"{who} @{a}: not same-length")
            if any(lb.overlaps(a, b) for lb in h.log_blocks):
                bad15.append(f"{who} @{a}: edit_inside_log_block")
            kinds = {bl.kind for bl in blocks if bl.start < b and a < bl.end}
            if p.template_id == "available_address" and available.get(a) != (p.old_bytes, p.new_bytes):
                bad15.append(f"{who} @{a}: address register differs on a reaching path")
            if p.template_id == "pc_update_mem_add" and pc_folds.get(a) != (p.old_bytes, p.new_bytes):
                bad15.append(f"{who} @{a}: invalid ARM PC update or unproved exit")
            if p.template_id == "irq_entry_mem_compare":
                from .analysis.irq_entry import matches_irq_patch
                if (len(patches) != 1 or "prefix" not in kinds
                        or not matches_irq_patch(u, p, ca, tb_ret)):
                    bad15.append(f"{who} @{a}: interrupt entry proof failed")
            if "prefix" in kinds:
                ok_d2 = p.template_id == "b4_nop_store" and any(
                    o.off == a and o.end == b and o.is_env_store and
                    o.store_field == "neg.can_do_io" for o in h.ops)
                if not ok_d2 and p.template_id != "irq_entry_mem_compare":
                    bad15.append(f"{who} @{a}: edit_in_prefix")
            tlb_ok = False
            if p.template_id == "tlb_index_rorx":
                # The whole-link check below also verifies the source, target ISA and every placed copy.
                tlb_ok = ("ldst_fast" in kinds and who == u.uid
                          and body[a:a + 13] == p.new_bytes + u.code[b:a + 13])
                if not tlb_ok:
                    bad15.append(f"{who} @{a}: invalid TLB index fold")
            for k, code in (("ldst_fast", "edit_inside_ldst_block"),
                            ("ldst_slow", "edit_inside_ldst_block"),
                            ("exit_stub", "edit_in_exit_stub"), ("pool", "edit_in_exit_stub")):
                if k in kinds and not (k == "ldst_fast" and tlb_ok):
                    bad15.append(f"{who} @{a}: {code}")
            if u.stub_start is not None and b > u.stub_start:
                bad15.append(f"{who} @{a}: edit_in_exit_stub (guard stub)")
            ins = [i for i in u.insns if i.host_start < b and a < i.host_end]
            if len(ins) > 1 or (ins and not (ins[0].host_start <= a and b <= ins[0].host_end)):
                bad15.append(f"{who} @{a}: edit_on_insn_boundary")
            if not any(o.off == a for o in h.ops) or not any(o.end == b for o in h.ops):
                bad15.append(f"{who} @{a}: patch does not cover whole host instructions")
            if p.template_id == "b4_nop_store":
                # WP25: "deletions only of deletable classes" (§9.1 V15, §7.2, §7.5)
                bad15.extend(f"{who} @{a}: {e}" for e in _b4_deletion_problems(h, p, contract15))
            elif p.template_id == "merge_state_words":
                from .analysis.hcfg import build_hcfg
                from .passes.merge_state_stores import store_pairs

                if pc_targets is None:
                    from .analysis.pc_update import recorded_targets
                    pc_targets = recorded_targets(snapshot)
                if merged_words is None:
                    merged_words = {q.host_off: (q.old_bytes, q.new_bytes)
                                    for q in store_pairs(u, h, build_hcfg(h), ca, pc_targets)}
                if merged_words.get(a) != (p.old_bytes, p.new_bytes):
                    bad15.append(f"{who} @{a}: invalid aligned immediate store pair")
            elif p.template_id in ("b4_nop_pair", "b4_absorb_nop"):
                from .analysis.syncdead import b4_pair_anchors

                if pair_anchors is None:
                    pair_anchors = b4_pair_anchors(u, ca)
                problems = _b4_pair_problems(u, h, p, contract15, pair_anchors)
                bad15.extend(f"{who} @{a}: {e}" for e in problems)
                if not problems:
                    # The checker matched each declared class against the actual
                    # store. Require its runtime conditions even for a raw plan.
                    classes = {part.split(":", 1)[0] for part in p.justification.split("|")}
                    need_d2 |= "D2" in classes
                    need_d3 |= "D3" in classes
        # re-decode tiles
        code = bytearray(u.code)
        for p in patches:
            code[p.host_off:p.host_off + len(p.new_bytes)] = p.new_bytes
        end = u.pool_start if u.pool_start is not None else len(code)
        xs = sweep(bytes(code[:end]), 0)
        if not tiles(xs, 0, end):
            bad15.append(f"{who}: patched code does not re-decode")
        else:
            old = {x.address for x in sweep(u.code[:end], 0)}
            new = {x.address for x in xs}
            spans = [(p.host_off, p.host_off + len(p.new_bytes)) for p in patches]
            outside = {o for o in old ^ new if not any(s <= o < e for s, e in spans)}
            if outside:
                bad15.append(f"{who}: insn boundaries changed outside the patches")
    for uid, ps in rewritten.items():
        placement(in_units[uid], ps, uid, out_by_uid[uid].body)
    for vl in getattr(link, "variants", ()):
        placement(eff.get(vl.src_uid, in_units[vl.src_uid]), vl.patches, f"variant {vl.index}", vl.body)
    if any(p.template_id == "tlb_index_rorx" for ps in rewritten.values() for p in ps):
        from .validate_sym.tlb_index import checked_projections, missing_projections

        missing = missing_projections(snapshot, link, checked_projections(snapshot, link, layout))
        bad15.extend(f"{uid} at {base:#x}+{off:#x}: unproved TLB index" for uid, base, off in missing)
    v.add("V15", "placement", not bad15,
          f"{npat} patches: same-length, outside prefix and LDST blocks except verified entry and TLB index edits, "
          "LOG_REG blocks, exit stubs, pool and guard stubs, inside one insn, whole "
          "instructions, re-decode tiles"
          if not bad15 else _few(bad15), (bad15[0].split(": ")[-1] if bad15 else None))

    # ---- V16 recovery and clone bindings ---------------------------------------------------------
    bad16, nv16 = [], 0
    for vl in getattr(link, "variants", ()):
        nv16 += 1
        c = eff.get(vl.src_uid, in_units[vl.src_uid])
        cl = out_by_uid[vl.src_uid]
        crec = ScRecord.from_bytes(cl.record)
        if vl.body[vl.tc_size:] != cl.body[crec.tc_size:] or vl.tc_size != crec.tc_size:
            bad16.append(f"variant {vl.index}: rows not byte-identical to C")
        try:
            rows = decode_search(vl.body[vl.tc_size:], c.icount, is_pcrel(crec.cflags), pc=crec.pc)
            if len(rows) != c.icount:
                bad16.append(f"variant {vl.index}: {len(rows)} rows != icount {c.icount}")
            crows = decode_search(cl.body[crec.tc_size:], c.icount, is_pcrel(crec.cflags), pc=crec.pc)
            for p in c.recovery:
                if unwind(rows, p.host_return_offset) != unwind(crows, p.host_return_offset):
                    bad16.append(f"variant {vl.index} {p.id}: unwind differs")
        except ValueError as ex:
            bad16.append(f"variant {vl.index}: search {ex}")
        want = bytearray(relocate_unit_body(c, vl.tb_offset))
        for p in vl.patches:
            want[p.host_off:p.host_off + len(p.new_bytes)] = p.new_bytes
        if bytes(want) != vl.body:
            bad16.append(f"variant {vl.index}: bytes != relocate(C) + declared patches")
        # embedded pointers: decode-compare the variant with C carrying the same
        # declared patches in place, so every finding counts (none is discarded)
        cp = c
        if vl.patches:
            pc_ = bytearray(c.code)
            for p in vl.patches:
                pc_[p.host_off:p.host_off + len(p.new_bytes)] = p.new_bytes
            from dataclasses import replace as _dc_replace
            cp = _dc_replace(c, code=bytes(pc_))
        fake = UnitLink(vl.src_uid, 0, c.tb_offset, vl.tb_offset, b"", vl.body)
        probs, _t = decode_compare(cp, fake, ca, cs)
        if probs:
            bad16.append(f"variant {vl.index}: {probs[:2]}")
    v.add("V16", "variants", not bad16,
          f"{nv16} variants: rows byte-identical, icount rows, unwind equal, bytes == "
          "relocate(C) + declared patches, embedded pointers equal C's bindings" if not bad16
          else _few(bad16))

    # ---- V17 reachability ------------------------------------------------------------------------
    bad17 = []
    if f6.ext is not None and f6.ext.variants:
        vr = [(x.tb_offset, x.end_offset) for x in f6.ext.variants]
        lk_per_var = Counter(lk.variant_index for lk in f6.ext.links)
        for i, _x in enumerate(f6.ext.variants):
            if lk_per_var.get(i, 0) != 1:
                bad17.append(f"variant {i}: {lk_per_var.get(i, 0)} links")
        for s_ in f6.ext.slots:
            if any(a <= s_.src_tb_offset < b_ for a, b_ in vr):
                bad17.append(f"slot names variant at {s_.src_tb_offset:#x} as R")
        for i in out.valid_slots:
            r_ = out.records[i]
            if any(r_.tb_offset < b_ and a < r_.end_offset for a, b_ in vr):
                bad17.append(f"record {i} overlaps a variant")
        targets = []
        for lu in link.units:
            e = eff.get(lu.uid, in_units[lu.uid])
            d = lu.delta
            for s_ in e.sites:
                tv = s_.value + d if ca + e.tb_offset <= s_.value < ca + e.end_offset else s_.value
                targets.append((lu.uid, tv))
        for uid, tv in targets:
            if any(ca + a <= tv < ca + b_ for a, b_ in vr):
                bad17.append(f"{uid}: a reference targets a variant")
        v.add("V17", "reachability", not bad17,
              f"{len(vr)} variants: one link each, no slot/record/reference targets C' (its "
              "only entry is the armed SPEC slot), no variant is a record" if not bad17
              else _few(bad17))
    else:
        bad17 = []
        if f6.ext is not None:
            recs = {out.records[i].tb_offset for i in out.valid_slots}
            bad17 = [f"slot names {s_.src_tb_offset:#x}, not a record" for s_ in f6.ext.slots
                     if s_.src_tb_offset not in recs]
        v.add("V17", "reachability", not bad17,
              "no variant: every slot names a record; nothing else is reachable"
              if not bad17 else _few(bad17))

    # ---- V19 summary / region consistency, derived .scm, graph --------------------------------
    if res is not None:
        regs = list(regions) if regions is not None else \
            list(res.regions) + multi_tb_rows(res, link, layout=layout, runtime=ri)
        rbad = [str(r.get("region_id")) for r in regs if validate_region(r)]
        multi = [r for r in regs if r.get("kind") == "multi_tb"]
        bad19 = []
        if f6.ext is not None:
            for li, lk in enumerate(f6.ext.links):
                se = f6.ext.slots[lk.slot_index]
                ve = f6.ext.variants[lk.variant_index]
                rows = [r for r in multi if int(r["members"][0]["origin"]["tb_offset"], 16) ==
                        se.src_tb_offset and r.get("x_slot") == se.slot_n and
                        int(r["members"][1]["origin"]["tb_offset"], 16) == ve.tb_offset]
                if len(rows) != 1:
                    bad19.append(f"link {li}: {len(rows)} multi_tb rows")
                    continue
                r = rows[0]
                cur = {u.uid for u in res.snapshot.units()}
                if any(x not in cur for x in r["dependencies"]["units"]):
                    bad19.append(f"link {li}: stale dependency units")
        v.add("V19", "regions", not rbad and not bad19,
              f"{len(regs)} CacheRegion rows validate; {len(multi)} multi_tb rows, one per SPEC "
              "link, with current dependency units" if not (rbad or bad19)
              else _few(rbad + bad19))
        from .graph import b3_edges, check_graph, export_graph, graph_bytes, load_graph

        gdoc = export_graph(res.snapshot, variants=res.variants)
        data = graph_bytes(gdoc)
        bad_g = []
        try:
            back = load_graph(data)
            if graph_bytes(back) != data:
                bad_g.append("export -> import -> export not byte-identical")
            errs = check_graph(back, res.snapshot, variants=res.variants)
            bad_g += errs[:3]
            e3 = b3_edges(back)
            want_gs = 0 if f6.ext is None else len(f6.ext.slots)
            want_gs += sum(len(st.slots) for g in grown.values() if not g.registered
                           for _, st in g.stubs)
            if len(e3["guarded_slot"]) != want_gs:
                bad_g.append(f"{len(e3['guarded_slot'])} guarded_slot edges != {want_gs}")
            nl = 0 if f6.ext is None else len(f6.ext.links)
            if len(e3["variant_link"]) != nl:
                bad_g.append(f"{len(e3['variant_link'])} variant_link edges != {nl}")
        except Exception as ex:  # noqa: BLE001
            bad_g.append(f"{type(ex).__name__}: {ex}")
        # a return exit's fallback lookup (F) has targets outside the guarded set:
        # the region must say so; a static exit's F has its one static target
        unk_bad = [uid for uid, g in grown.items()
                   if any(spec.exit_class == "return" for spec, _ in g.stubs) and
                   not any(x.startswith("goto_ptr") for x in
                           res.snapshot.regions[uid].get("unknowns", []))]
        v.add("V19", "graph_roundtrip", not bad_g and not unk_bad,
              "graph export -> import reproduces the guarded_slot and variant_link edges; the "
              "fallback lookup of every guarded exit is an explicit unknown"
              if not (bad_g or unk_bad) else _few(bad_g + [f"{u}: no explicit unknown"
                                                           for u in unk_bad]))
        cited = [f for vl in getattr(link, "variants", ()) for f in vl.facts]
        if summaries is None and not cited:
            v.add("V19", "callee_summaries", None, "no fact cited and no CalleeSummary rows "
                  "given (WP20 builds them; WP21's passes cite them)")
        else:
            from .formats.callee_summary_v1 import check_factref, validate_row

            bad_s = []
            rows_s = list(summaries or ())
            for row in rows_s:
                try:
                    validate_row(row)
                except Exception as ex:  # noqa: BLE001
                    bad_s.append(f"row {row.get('return_unit')}: {ex}"[:200])
            for f in cited:
                ref = f.to_json() if hasattr(f, "to_json") else dict(f)
                try:
                    check_factref(ref, rows_s)
                except Exception as ex:  # noqa: BLE001 - stale_fact
                    bad_s.append(f"fact {ref.get('fact_id')}: {ex}"[:200])
            v.add("V19", "callee_summaries", not bad_s,
                  f"{len(rows_s)} CalleeSummary rows validate; {len(cited)} cited facts are "
                  "current" if not bad_s else _few(bad_s), "stale_fact")
        v.data["graph_sha256"] = sha256_id(data)
    else:
        v.add("V19", "regions", None, "no re-import")

    # ---- V21 budgets and growth ------------------------------------------------------------------
    stub_bytes = sum(g.stub_bytes for g in grown.values())
    var_bytes = sum(x.end_offset - x.tc_offset for x in getattr(link, "variants", ()))
    per_c = Counter(x.src_uid for x in getattr(link, "variants", ()))
    bad21 = []
    max_c = getattr(plan, "max_variants_per_c", 2) if plan is not None else 2
    max_all = getattr(plan, "max_variants", 64) if plan is not None else 64
    if len(per_c) and max(per_c.values()) > max_c:
        bad21.append(f"context_budget: > {max_c} variants of one C")
    if sum(per_c.values()) > max_all:
        bad21.append(f"context_budget: > {max_all} variants")
    # §3.4 max_code_growth_bytes budgets specialization (variants + the stubs of exits
    # with a SPEC slot). GENERAL-only stubs are selected under each chain pass's
    # source-unit policy and counted here separately (WP21).
    spec_stub = sum(len(st.code) for g in grown.values() for _sp, st in g.stubs
                    if any(si.kind == "SPEC" for si in st.slots))
    budget = getattr(plan, "max_code_growth_bytes", None)
    if budget is None and hot_set_bytes is not None:
        budget = int(growth_fraction * hot_set_bytes)
    if budget is not None and spec_stub + var_bytes > budget:
        bad21.append(f"growth_budget: {spec_stub + var_bytes} > {budget} bytes")
    total_budget = getattr(plan, "max_total_growth_bytes", None)
    if total_budget is not None and stub_bytes + var_bytes > total_budget:
        bad21.append(f"growth_budget: all guard stubs and variants {stub_bytes + var_bytes} "
                     f"> {total_budget} bytes")
    v.add("V21", "budgets", not bad21,
          f"stub bytes {stub_bytes} (SPEC exits {spec_stub}), variant bytes {var_bytes}, "
          f"variants {sum(per_c.values())} "
          f"(budgets: {max_c}/C, {max_all}/artifact)"
          + (f", hot set {hot_set_bytes}" if hot_set_bytes is not None else
             " (hot-set bytes not given: growth reported only)") if not bad21 else _few(bad21),
          (bad21[0].split(":")[0] if bad21 else None), stub_bytes=stub_bytes,
          spec_stub_bytes=spec_stub, variant_bytes=var_bytes,
          pass_byte_delta=dict(passes_byte_delta or {}), hot_set_bytes=hot_set_bytes,
          max_code_growth_bytes=budget, max_total_growth_bytes=total_budget)

    # ---- V23 observation contract ------------------------------------------------------------------
    bad23 = []
    if res is not None:
        for u2 in res.snapshot.units():
            u = in_units.get(u2.uid)
            ra = snapshot.regions.get(u2.uid) if hasattr(snapshot, "regions") else None
            rb = res.snapshot.regions.get(u2.uid)
            if u is None or ra is None or rb is None:
                continue
            if u2.uid in grown:
                # the tail's lookup call moved to F: compare helper calls as a multiset
                def norm(evs: Sequence[Mapping[str, Any]]) -> tuple:
                    exact = [(e["kind"], e["insn"], e["host_offset"]) for e in evs
                             if e["kind"] != "helper_call"]
                    calls = Counter((e["kind"], e["insn"]) for e in evs
                                    if e["kind"] == "helper_call")
                    return exact, calls
                if norm(ra["maps"]["events"]) != norm(rb["maps"]["events"]):
                    bad23.append(f"{u2.uid}: observation events differ")
            elif [(e["kind"], e["insn"], e["host_offset"]) for e in ra["maps"]["events"]] != \
                    [(e["kind"], e["insn"], e["host_offset"]) for e in rb["maps"]["events"]]:
                bad23.append(f"{u2.uid}: observation events differ")
    b_out = None
    bp = art / "bundle.json"
    if bp.is_file():
        b_out = json.loads(bp.read_text())
    if b is not None and b_out is not None:
        for k in ("contract_id", "instrumentation_hash"):
            if b_out.get(k) != b.get(k):
                bad23.append(f"bundle {k} changed")
    v.add("V23", "observation_contract", not bad23 if res is not None else None,
          "contract_id/instrumentation_hash equal; no guest/plugin event added, dropped or "
          "moved in any rewritten unit" if not bad23 else _few(bad23))

    # ---- rows other WPs own --------------------------------------------------------------------------
    if callable(hostsym):
        # WP19 integration: a callable computes the inputs from this link
        # (scopt.validate_sym.link_check.hostsym_inputs), so package_b3 can
        # certify the artifact it linked itself
        hostsym = hostsym(snapshot, link)
    from .validate_sym.link_check import required_hostsym

    req = required_hostsym(link, plan)
    if hostsym is None:
        stub_rows(v, ["V12", "V14"], "not_run: no hostsym verdicts given (V12 hostsym, "
                  "V14 fact certification: WP19/WP20 kernels, run by the caller)")
        if req.entailment:
            stub_rows(v, ["V13"], "not_run: no hostsym guard entailment verdicts given "
                      f"({len(req.entailment)} grown R' with a guarded slot)")
        stub_rows(v, ["V18"], "not_run: no hostsym self-test document given")
    else:
        v12_rows(v, hostsym.get("equiv", ()), required=req.equiv)
        v13_entailment_rows(v, hostsym.get("entailment", ()), required=req.entailment)
        v14_rows(v, hostsym.get("facts", ()), required=req.links)
        v18_rows(v, hostsym.get("selftest"))
        coverage_rows(v, req)
    stub_rows(v, ["V22"], "not_run: WP23 not approved (Tier 1 ops-xcheck)")
    b3_edit = bool(grown or getattr(link, "variants", ()) or getattr(link, "rewritten", None)
                   or has_rebindings or need_d2 or need_d3)
    if b3_edit and ri is not None:
        v20_rows(v, ri, units=list(snapshot.units()), need_d3=need_d3, need_d2=need_d2)
    elif b3_edit:
        v.add("V20", "admission", False, "B3/B4 edits without a RuntimeIdentity: no admission "
              "facts (fail closed)", "guard_layout_unbound")
    else:
        v.add("V20", "admission", None, "no B3/B4 edit")
    v.data["seconds"] = round(time.monotonic() - t0, 3)
    v.data["output_snapshot_id"] = out_sid
    return v, res


def multi_tb_rows(res: Any, link: Any, *, layout: Any = None,
                  runtime: Mapping[str, Any] | None = None,
                  passes: Sequence[Mapping[str, Any]] = ()) -> list[dict[str, Any]]:
    """The manager-generated ``multi_tb`` CacheRegion rows (ADD_REGION, design §3.9)
    of a v6 artifact: one per (R, SPEC slot, C') link, from the re-import ``res``
    (its tb_singleton rows and variant rows) and the link result."""
    from .formats.region_v1 import build_multi_tb_region
    from .guard import GuardOffsets, guard_atoms, guard_key, register_guard

    ext = getattr(res, "ext", None)
    if ext is None or not ext.links:
        return []
    regions = res.snapshot.regions
    by_tb = {u.tb_offset: u for u in res.snapshot.units()}
    vrow = {r["variant_index"]: r for r in res.variants}
    grown = dict(getattr(link, "grown", {}) or {})
    off = GuardOffsets.from_layout(layout)  # GuardError (guard_layout_unbound): no fallback
    exe = _ri_exe(runtime)
    rows = []
    for lk in ext.links:
        se = ext.slots[lk.slot_index]
        ve = ext.variants[lk.variant_index]
        r = by_tb.get(se.src_tb_offset)
        c = by_tb.get(ve.general_tb_offset)
        vr = vrow.get(lk.variant_index, {})
        if r is None or c is None:
            raise ValueError(f"multi_tb: link {lk.slot_index}->{lk.variant_index}: R or C "
                             "not in the re-import")
        g = grown.get(r.uid)
        kf = kf2 = None
        facts: tuple = ()
        if g is not None:
            for spec, st in g.stubs:
                if any(si.slot_n == se.slot_n for si in st.slots):
                    kf, kf2 = guard_key(spec.key_flags, spec.key_cs_base)
        vl = next((x for x in getattr(link, "variants", ()) if x.index == lk.variant_index),
                  None)
        if vl is not None:
            facts = tuple(f.to_json() if hasattr(f, "to_json") else dict(f) for f in vl.facts)
        if kf is None or kf2 is None:
            raise ValueError(f"multi_tb: R {r.uid} slot {se.slot_n} is not a grown SPEC slot "
                             "of this link result (guard key unknown)")
        atoms = guard_atoms(off, kf, kf2, [se.target_vaddr],
                            predicate=register_guard(facts))
        body = vl.body if vl is not None else None
        rows.append(build_multi_tb_region(
            regions[r.uid], regions[c.uid], slot_n=se.slot_n,
            variant={"variant_id": vr.get("variant_key") or (vl.key if vl else None),
                     "tb_offset": ve.tb_offset, "tc_offset": ve.tc_offset,
                     "end_offset": ve.end_offset,
                     "code_sha256": sha256_id(body) if body is not None else
                     regions[c.uid]["native"]["code_sha256"],
                     "snapshot_id": res.snapshot.snapshot_id},
            r_orig_uid=r.uid, guard_atoms=atoms, facts=facts, passes=passes,
            envlayout_id=off.envlayout_id, runtime_exe_sha256=exe))
    return rows


def relocate_unit_body(u: Any, new_tb: int) -> bytes:
    """``[tc', end')`` of ``u`` moved to ``new_tb`` (NativeLinker v1 rules)."""
    from .link import relocate_unit

    return relocate_unit(u, new_tb).body


__all__ += ["STATIC_CODES", "static_not_applicable", "V_ROWS", "validate_b3", "semantic_capable_exes", "v7_capable_exes", "trusted_v7_capable_exes", "member_skip_capable_exes", "member_slot_skip_decision", "MEMBER_SLOT_SKIP_MODES", "QEMU_CAPABILITIES", "QEMU_CAPABILITIES_JSON", "qemu_capability_table", "qemu_capability", "known_capable_exes", "known_incapable_exes", "stub_rows", "relocate_unit_body",
            "multi_tb_rows"]


# ---------------------------------------------------------------------------
# B3/B4 packaging (NativeLinker v2 -> files -> validate_b3 -> publish/reject)
# ---------------------------------------------------------------------------

def write_b3_files(stage: str | os.PathLike, snapshot: Any, link: Any) -> None:
    """Write canonical top-level-v7 ``cache.sc``, derived captures and identity
    files of a :class:`~scopt.link.LinkResultV2` into ``stage``."""
    from .formats.supercache import write_public_cache, write_semantic_cache

    st = Path(stage)
    st.mkdir(parents=True, exist_ok=True)
    parts = [(u.record, u.body) for u in link.units]
    from .formats.sc_semantic import FEAT_MEMORY_SPECIALIZATION

    specialization = getattr(link, "memory_specialization", None)
    header = snapshot.header
    if specialization is not None:
        header = header.replace(reserved=header.reserved | FEAT_MEMORY_SPECIALIZATION)
        A.write_json_file(st / "memory-specialization.json", specialization)
    has_extension = getattr(link, "ext", None) is not None
    rewritten = has_extension and bool(link.grown or link.rewritten or link.rebound_lookup_slots
                                       or link.pure_static_slots or link.folded_helper_slots or link.relaxed_helper_calls or link.multi_bl_slots or link.ram_bl_slots or link.memory_bl_slots
                                       or link.ram_return_lookup_slots or link.multi_ram_return_lookup_slots or link.grouped_stack_load_sites
                                       or link.direct_b_slots or link.fallthrough_slots or link.conditional_b_slots or link.fp_bl_slots or link.spill_bl_slots or link.icount_entry_sites)
    if getattr(link, "firmware_regions", ()) and has_extension:
        from .formats.supercache import write_composed_cache

        write_composed_cache(st / "cache.sc", header, parts, link,
                           [x.body for x in link.variants],
                           rewritten=rewritten)
    elif getattr(link, "firmware_regions", ()):
        from .formats.supercache import write_region_cache

        write_region_cache(st / "cache.sc", header, parts, link)
    elif has_extension:
        write_semantic_cache(st / "cache.sc", header, parts, link.ext,
                           [x.body for x in link.variants],
                           rewritten=rewritten)
    else:
        if specialization is not None:
            from .formats.sc_semantic import ExtTable

            identity = sha256_id(canonical_json(specialization)).split(":")[1]
            write_semantic_cache(st / "cache.sc", header, parts,
                                 ExtTable(artifact_id8=bytes.fromhex(identity)[:8]))
        else:
            write_public_cache(st / "cache.sc", header, parts)
    for name, data in link.derived_scms:
        (st / name).write_bytes(data)
    if snapshot.bundle is not None:
        A.write_json_file(st / "bundle.json", dict(snapshot.bundle))
    if snapshot.runtime is not None:
        A.write_json_file(st / "runtime_identity.json", dict(snapshot.runtime))


@dataclass
class B3PackageResult:
    status: str  # published | rejected
    candidate_id: str
    reason: str | None = None
    artifact_id: str | None = None
    artifact_dir: str | None = None
    rejection_path: str | None = None
    validation: Validation | None = None
    link: Any = None
    reimport: Any = None
    publish_status: str | None = None  # created | exists (published only)
    lookup_state_reuse: dict | None = None
    specialize_helper_calls: dict | None = None
    fold_helper_tails: dict | None = None
    relax_helper_calls: dict | None = None
    relax_region_helper_calls: dict | None = None
    icount_entry_sfb: dict | None = None
    chain_multi_bl: dict | None = None
    chain_pure_static: dict | None = None
    chain_ram_bl: dict | None = None
    lookup_ram_returns: dict | None = None
    chain_memory_bl: dict | None = None
    chain_direct_b: dict | None = None
    chain_page_fallthrough: dict | None = None
    chain_conditional_b: dict | None = None
    chain_fp_bl: dict | None = None
    chain_spill_bl: dict | None = None
    lookup_multi_ram_returns: dict | None = None
    group_stack_loads: dict | None = None


#: V-rows whose body certifies B3/B4 edits (hostsym, facts, mutation suite). They
#: run when validate_b3 is given ``hostsym`` inputs (WP19 bodies v12_rows,
#: v14_rows, v18_rows); without them they are ``not_run`` stubs and package_b3
#: refuses to publish an edited artifact unless the caller passes
#: ``allow_uncertified=True`` (structural tests only); V22 (WP23, not approved)
#: never blocks. V13's path part (guard entailment) is certifying too whenever the
#: link has a grown R' with a guarded slot (:func:`certifying_rows`).
CERTIFYING_ROWS = ("V12", "V14", "V18")

#: The row check names of one hostsym label per certifying code.
_COVER_CHECKS = {"V12": ("equiv",), "V13": ("guard_entailment",),
                 "V14": ("certified", "proposer_equal", "provenance")}


def certifying_rows(link: Any = None, plan: Any = None) -> tuple[str, ...]:
    """:data:`CERTIFYING_ROWS` plus V13 when ``link`` has a guarded slot (``link``
    unknown: V13 too, fail closed)."""
    if link is None:
        return ("V12", "V13", "V14", "V18")
    from .validate_sym.link_check import required_hostsym

    return ("V12", "V13", "V14", "V18") if required_hostsym(link, plan).entailment \
        else CERTIFYING_ROWS


def hostsym_coverage(val: Validation, req: Any) -> dict[str, list[tuple[str, str]]]:
    """Per certifying code, the required labels (``req``, a
    :class:`~scopt.validate_sym.link_check.HostsymRequired`) without a certifying
    verdict in ``val``: ``(label, "missing" | "uncertified")``. A label is certified
    when every check of :data:`_COVER_CHECKS` for it has a ``pass`` row and none a
    ``fail`` row; rows for labels the link does not require never count."""
    res: dict[tuple[str, str], set[str]] = {}
    for r in val.rows:
        res.setdefault((r["code"], r["check"]), set()).add(r["result"])

    def state(code: str, label: str) -> str | None:
        seen = [res.get((code, f"{c}:{label}")) for c in _COVER_CHECKS[code]]
        if all(x is None for x in seen):
            return "missing"
        if any(x is None or "fail" in x or "pass" not in x for x in seen):
            return "uncertified"
        return None

    out: dict[str, list[tuple[str, str]]] = {}
    for code, labels in (("V12", req.equiv), ("V13", req.entailment), ("V14", req.facts)):
        bad = [(lab, st) for lab in labels if (st := state(code, lab)) is not None]
        out[code] = bad
    return out


def coverage_rows(v: Validation, req: Any) -> bool:
    """V12/V13/V14 ``coverage`` rows: every label the link requires has a certifying
    verdict (B3/B4 design §9.1: V12 every changed unit, V13 every guarded R', V14
    every SPEC link). A missing label fails with ``hostsym_coverage_missing:<label>``,
    a present but not certified one with ``hostsym_coverage_uncertified:<label>``."""
    ok = True
    gaps = hostsym_coverage(v, req)
    for code, labels in (("V12", req.equiv), ("V13", req.entailment), ("V14", req.facts)):
        for lab, st in gaps[code]:
            ok &= v.add(code, f"coverage:{lab}", False,
                        f"required hostsym verdict for {lab} is {st}",
                        f"hostsym_coverage_{st}:{lab}")
        if not gaps[code]:
            what = {"V12": "changed units", "V13": "grown R' with a guarded slot",
                    "V14": "SPEC-link facts"}[code]
            v.add(code, "coverage", True if labels else None,
                  f"{len(labels)} required {what} certified" if labels
                  else f"no {what}", required=list(labels))
    return bool(ok)


def uncertified_rows(val: Validation, link: Any = None, plan: Any = None) -> list[str]:
    """Certifying rows that did not certify the artifact (fail closed).

    Coverage is computed from ``link`` (and ``plan``) — never from what hostsym
    happened to return: V12 needs a passing ``equiv`` verdict for every changed unit
    (grown R', rewritten U', every variant C' per entering link), V13 a passing
    ``guard_entailment`` for every grown R' with a guarded slot, V14 a certified,
    proposer-equal, provenanced fact for every fact of every SPEC link, V18 a pass.
    A row is also uncertified when it is missing or has a ``not_run`` stub. With
    ``link`` unknown, V12/V13/V14 are uncertified (coverage cannot be decided)."""
    codes = certifying_rows(link, plan)
    gaps: dict[str, list[tuple[str, str]]] = {}
    req = None
    if link is not None:
        from .validate_sym.link_check import required_hostsym

        req = required_hostsym(link, plan)
        gaps = hostsym_coverage(val, req)
    out = []
    for c in codes:
        rows = [r for r in val.rows if r["code"] == c]
        if c == "V13":
            rows = [r for r in rows if r["check"] == "not_run" or
                    r["check"].split(":")[0] in ("guard_entailment", "coverage")]
        if not rows or any(r["check"] == "not_run" for r in rows):
            out.append(c)
        elif c == "V18":
            if not any(r["result"] == "pass" for r in rows) or \
                    any(r["result"] == "fail" for r in rows):
                out.append(c)
        elif req is None or gaps.get(c):
            out.append(c)
        elif c == "V12" and not req.equiv:
            out.append(c)  # an edited plan always changes a unit
    return out


def certification_problems(sidecar: Mapping[str, Any], validation: Mapping[str, Any]
                           ) -> list[str]:
    """Publish-time re-check of a B3/B4 artifact's certification from its sidecar
    (``x_b3``) and ``validation.json`` rows (``scopt publish``): every grown and
    rewritten unit and every variant needs its own certifying verdict, and the
    ``coverage`` rows (written by :func:`validate_b3` from the link) must pass and
    name them. Empty for an artifact without B3/B4 edits."""
    xb = sidecar.get("x_b3")
    if not isinstance(xb, Mapping):
        return []
    grown = list(xb.get("grown") or ())
    rewritten = [u for u in (xb.get("rewritten") or ()) if u not in grown]
    variants = list(xb.get("variants") or ())
    if not (grown or rewritten or variants):
        return []
    rows = [r for r in validation.get("rows", ()) if isinstance(r, Mapping)]
    passed = {(r.get("code"), r.get("check")) for r in rows if r.get("result") == "pass"}
    failed = {(r.get("code"), r.get("check")) for r in rows if r.get("result") == "fail"}
    probs: list[str] = []
    if failed:
        probs.append(f"{len(failed)} failing rows")
    if any(r.get("check") == "not_run" and r.get("code") in ("V12", "V13", "V14", "V18")
           for r in rows):
        probs.append("certifying row not_run")
    cov = {r.get("code"): r for r in rows if r.get("check") == "coverage"}

    def need(code: str, labels: Sequence[str]) -> None:
        row = cov.get(code)
        if row is None or row.get("result") != "pass":
            probs.append(f"{code}: no passing coverage row")
            return
        req = set(row.get("required") or ())
        for lab in labels:
            if lab not in req:
                probs.append(f"{code}: coverage does not name {lab}")
            elif (code, f"{_COVER_CHECKS[code][0]}:{lab}") not in passed:
                probs.append(f"{code}: no passing verdict for {lab}")

    from .validate_sym.link_check import r_label, u_label

    need("V12", [r_label(u) for u in grown] + [u_label(u) for u in rewritten])
    n_c = sum(1 for x in (cov.get("V12") or {}).get("required") or () if x.startswith("C':"))
    if n_c < len(variants):
        probs.append(f"V12: coverage names {n_c} C' verdicts for {len(variants)} variants")
    if grown:
        need("V13", grown)
    if variants and (cov.get("V14") or {}).get("result") not in ("pass", "skip"):
        probs.append("V14: no coverage row")
    if not any(r.get("code") == "V18" and r.get("result") == "pass" for r in rows):
        probs.append("V18: no passing self-test row")
    return probs


def package_b3(snapshot: Any, plan: Any, store: str | os.PathLike, *, candidate_id: str,
               pipeline: Sequence[Mapping[str, Any]] | None = None,
               profile_ids: Sequence[Mapping[str, Any]] = (), layout: Any = None,
               semantic_exes: Iterable[str] = (), v7_exes: Iterable[str] = (),
               trusted_v7_exes: Iterable[str] = (),
               member_skip_exes: Iterable[str] = (),
               runtime: Mapping[str, Any] | None = None,
               scparse: Any = None, sc6parse: Any = None, allow_uncertified: bool = False,
               ledger_rows: Iterable[LedgerRow] = (),
               sidecar_extra: Mapping[str, Any] | None = None,
               placement: Any = None, compile_only: bool = True, lookup_bindings=None, multi_bl=None, pure_static=None, ram_bl=None, ram_returns=None, multi_ram_returns=None, grouped_loads=None, icount_entries=None,
               memory_bl=None, helper_tails=None, helper_calls=None, region_calls=None, offline_helpers=None,
               guarded_profiles=(), **vkw: Any) -> B3PackageResult:
    """Link ``plan`` (NativeLinker v2), check compiler/linker invariants and
    publish into ``store`` or write ``store/rejections/<candidate>.json``.

    Normal callers use ``compile_only=True`` and do not derive captures,
    reimport output, construct HostSym proofs, or invoke :func:`validate_b3`.
    ``compile_only=False`` is retained only for the explicit legacy audit/test
    machinery while specialized artifact audit reconstruction is implemented.

    ``pipeline`` are the sidecar pipeline rows (default: one row describing the
    plan). The sidecar's ``loader_requirement`` is ``qemu-sc-v7``;
    ``x_ext_artifact_id8`` carries the semantic-extension id; ``move_map``
    lists moved units; ``regions.jsonl`` has the tb_singleton rows
    of the re-import plus the manager-generated multi_tb rows.

    Fail closed: an edited plan is published only when every
    :func:`certifying_rows` row certified it with full coverage of the link
    (:func:`uncertified_rows`: a verdict for every changed unit, guarded R' and
    SPEC-link fact, computed from the link), or with ``allow_uncertified=True``
    (structural tests; the sidecar then lists them in ``x_uncertified``).
    A table the loader would refuse is rejected with its ``ext_problem`` code.

    ``ledger_rows`` (WP21) start the artifact ledger (the PassManager's pass rows);
    ``sidecar_extra`` adds ``x_`` keys to the sidecar (the manager's B3 report).

    A plan with ``member_slot_skip`` (composed member skip flags) is rejected
    with ``failed:member_slot_skip_unsupported_runtime`` before linking unless
    the target RuntimeIdentity exe is in :func:`member_skip_capable_exes`
    (``member_skip_exes``)."""
    from .formats.envlayout_v1 import find_envlayout
    from .formats.sc_semantic import ScExtRefused
    from .formats.supercache import (LOADER_V7, LOADER_V7_TRUSTED, LOADER_V7_TRUSTED_SC6,
                                LOADER_V7_TRUSTED_SC6_MEMBER_SKIP)
    from .link import NativeLinkerV2

    if not compile_only and vkw.get("skip_reimport"):
        # V8/V19 and the regions need the re-import; packaging never skips it
        raise ValueError("package_b3 always re-imports the artifact; skip_reimport is a "
                         "validate_b3-only test option")
    led = Ledger(ledger_rows)
    ri = dict(runtime) if runtime is not None else (
        dict(snapshot.runtime) if snapshot.runtime is not None else None)
    if layout is None:
        layout = find_envlayout((ri or {}).get("qemu_sha256"))
    from .guard import GuardError, GuardOffsets

    try:
        off = GuardOffsets.from_layout(layout)
    except GuardError as e:
        safe_firmware = any(not region.trusted for region in plan.firmware_regions)
        if plan.grow or safe_firmware:
            return _reject_b3(store, candidate_id, f"{e.reason}", led, None, None)
        off = GuardOffsets()
    if getattr(plan, "member_slot_skip", False):
        exe = _ri_exe(ri)
        if exe is None or exe not in member_skip_capable_exes(member_skip_exes):
            return _reject_b3(store, candidate_id, "failed:member_slot_skip_unsupported_runtime",
                              led, None, None, f"RuntimeIdentity exe {exe} is not allowlisted "
                              "for v7 member skip flags")
    link = NativeLinkerV2(snapshot, plan, offsets=off, placement=placement,
                          derive_captures=not compile_only).link()
    if not link.ok:
        f = link.failures[0]
        led.emit("artifact", candidate_id, "compiled", "fail", f.reason, f.uid)
        return _reject_b3(store, candidate_id, f"failed:{f.reason}", led, link, None)
    guarded_rows = {}
    guarded_passes = [("chain-multi-bl", multi_bl, "call"),
                      ("chain-pure-static", pure_static, "pure_static"),
                      ("chain-ram-bl", ram_bl, "ram_call")]
    if memory_bl is not None:
        for enabled, name, kind in (
                (memory_bl.chain_calls, "chain-memory-bl", "memory_call"),
                (memory_bl.chain_branches, "chain-direct-b", "branch"),
                (memory_bl.chain_fallthroughs, "chain-page-fallthrough", "fallthrough"),
                (memory_bl.chain_conditional_branches, "chain-conditional-b", "conditional"),
                (memory_bl.fp_helpers, "chain-fp-bl", "fp_call"),
                (memory_bl.chain_spills, "chain-spill-bl", "spill_call")):
            if enabled:
                guarded_passes.append((name, memory_bl, kind))
    guarded_passes = [(name, binding, kind) for name, binding, kind in guarded_passes
                      if binding is not None and binding.witness is None]
    from .analysis.helper_hot_loop import exact_loop_profile

    source = guarded_passes[0][1].source if guarded_passes else None
    guarded_profile = None
    if source is not None and plan.register_slots and all(b.source is source for _, b, _ in guarded_passes):
        guarded_profile = next((view for view in guarded_profiles
                                if view.profile is not None and view.target.snapshot_id == source.snapshot_id
                                and exact_loop_profile(view, source.snapshot_id, "steady")), None)
    initial_plan = plan
    guarded_index = None
    for name, binding, kind in guarded_passes:
        from .multi_bl import GuardedStaticIndex, plan_guarded_static

        if not compile_only or snapshot.runtime != binding.source.runtime or ri != binding.source.runtime:
            raise ValueError(f"{name} requires capture-matched compiler output")
        started = time.monotonic()
        if guarded_index is None or guarded_index.source is not binding.source:
            guarded_index = GuardedStaticIndex(binding.source, link)
        plan, stats = plan_guarded_static(plan, link, binding, kind=kind, index=guarded_index,
                                          defer_capacity=guarded_profile is not None)
        guarded_rows[name] = stats, time.monotonic() - started
    if guarded_profile is not None:
        from .multi_bl import rank_guarded_slots

        plan, ranked = rank_guarded_slots(initial_plan, plan, guarded_index, guarded_profile, guarded_rows)
        if ranked:
            pid = guarded_profile.profile.profile_id
            used = {row["profile_id"]: dict(row) for row in profile_ids}
            used.setdefault(pid, {"profile_id": pid})["verdict"] = "used"
            profile_ids = tuple(used.values())
            candidate_id = sha256_id(canonical_json([candidate_id, "guarded-slot-ranking", 1, pid]))
    del guarded_index
    if any(row["public_sites"] for row, _ in guarded_rows.values()):
        link = NativeLinkerV2(snapshot, plan, offsets=off, placement=placement,
                              derive_captures=False).link()
        if not link.ok:
            fail = link.failures[0]
            return _reject_b3(store, candidate_id, f"failed:{fail.reason}", led, link, None)
    for name, binding, _ in guarded_passes:
        if guarded_rows[name][0]["public_sites"] and getattr(binding, "specialization", None):
            link.memory_specialization = binding.specialization.receipt()
    private_frontier = None
    if memory_bl is not None and memory_bl.private_frontier:
        from .private_memory_bl import link_private_frontier

        if not compile_only or snapshot.runtime != memory_bl.source.runtime or ri != memory_bl.source.runtime:
            raise ValueError("private memory chaining requires capture-matched compiler output")
        def relink(candidate):
            return NativeLinkerV2(snapshot, candidate, offsets=off, placement=placement,
                                  derive_captures=False).link()
        plan, link, private_frontier = link_private_frontier(plan, link, memory_bl, relink, multi_bl)
    if region_calls is not None and region_calls is not helper_calls:
        raise ValueError("private helper calls require the active public helper-call binding")
    if icount_entries is not None and placement is not None and icount_entries.observed:
        pinned = {uid for uid, _ in placement.pinned()}
        icount_entries = replace(icount_entries, observed=icount_entries.observed - pinned)
    public_rows = {}
    if any(binding is not None for binding in (lookup_bindings, multi_bl, pure_static, ram_bl, memory_bl, helper_tails, helper_calls, offline_helpers, ram_returns, multi_ram_returns, grouped_loads, icount_entries)):
        from .o4_icount import rewrite_public_icount
        from .helper_spec.offline import specialize_helper_calls
        from .helper_tail import fold_helper_tails
        from .helper_relax import relax_helper_calls
        from .region_helper_relax import relax_region_helper_calls
        from .lookup_state_reuse import rebind_public
        from .multi_bl import chain_public, chain_pure_static_public
        from .ram_bl import chain_ram_public
        from .grouped_stack_loads import group_stack_loads
        from .ram_returns import rebind_multi_ram_returns, rebind_ram_returns

        # Chaining proves against the untouched source body. Remaining exact
        # public lookups can then be rebound independently.
        passes = [("chain-multi-bl", multi_bl, chain_public),
                  ("chain-pure-static", pure_static, chain_pure_static_public)]
        if memory_bl is not None:
            from .memory_bl import chain_branch_public, chain_conditional_public, chain_fallthrough_public, chain_fp_public, chain_memory_public, chain_spill_public

            if memory_bl.chain_calls:
                passes.append(("chain-memory-bl", memory_bl, chain_memory_public))
            if memory_bl.chain_branches:
                passes.append(("chain-direct-b", memory_bl, chain_branch_public))
            if memory_bl.chain_fallthroughs:
                passes.append(("chain-page-fallthrough", memory_bl, chain_fallthrough_public))
            if memory_bl.chain_conditional_branches:
                passes.append(("chain-conditional-b", memory_bl, chain_conditional_public))
            if memory_bl.fp_helpers:
                passes.append(("chain-fp-bl", memory_bl, chain_fp_public))
            if memory_bl.chain_spills:
                passes.append(("chain-spill-bl", memory_bl, chain_spill_public))
        passes.extend((("chain-ram-bl", ram_bl, chain_ram_public),
                       ("lookup-ram-returns", ram_returns, rebind_ram_returns),
                       ("group-stack-loads", grouped_loads, group_stack_loads),
                       ("lookup-multi-ram-returns", multi_ram_returns, rebind_multi_ram_returns),
                       ("lookup-state-reuse", lookup_bindings, rebind_public),
                       ("specialize-helper-calls", offline_helpers, specialize_helper_calls),
                       ("fold-helper-tails", helper_tails, fold_helper_tails),
                       ("icount-entry-sfb", icount_entries, rewrite_public_icount),
                       ("relax-helper-calls", helper_calls, relax_helper_calls),
                       ("relax-region-helper-calls", region_calls, relax_region_helper_calls)))
        for name, binding, apply in passes:
            if binding is None:
                continue
            if not compile_only or snapshot.runtime != binding.source.runtime or ri != binding.source.runtime:
                raise ValueError(f"{name} requires capture-matched compiler output")
            if name in guarded_rows:
                stats, duration_s = guarded_rows[name]
            else:
                started = time.monotonic()
                stats = apply(link, binding)
                duration_s = time.monotonic() - started
            if name == "chain-memory-bl" and private_frontier is not None:
                if not {s["uid"] for s in private_frontier["sites"]} <= set(stats["affected"]):
                    raise ValueError("private frontier lost a proved public slot")
                stats["private_frontier"] = private_frontier
            digest = stats.pop("edit_digest")
            params = {"relocate_packed_bl": True} if name == "chain-multi-bl" and binding.append_packed else {}
            if name == "chain-memory-bl" and binding.preserve_layout:
                params["preserve_memory_bl_layout"] = True
            if name == "icount-entry-sfb":
                params.update(binding.placement_parameters)
            if name == "group-stack-loads":
                params["live_thumb"] = binding.live_thumb
            if name == "specialize-helper-calls" and "proved_callers" in stats:
                params["prove_helper_calls"] = True
            stats.update(params)
            kind = {"chain-pure-static": "exits", "icount-entry-sfb": "entries", "lookup-ram-returns": "returns", "lookup-multi-ram-returns": "returns", "group-stack-loads": "returns", "chain-direct-b": "branches", "chain-page-fallthrough": "fallthroughs",
                    "chain-conditional-b": "conditional_branches"}.get(name, "calls")
            scope = "private" if name == "relax-region-helper-calls" else "public"
            count = stats[scope + "_sites"]
            reason = f"proved_{scope}_{kind}" if count else f"no_proved_{scope}_{kind}"
            row = {"pass": name, "version": 1, "params_sha256": sha256_id(canonical_json(params)),
                   "outcome": "candidate" if count else "no_change",
                   "reason": reason,
                   "affected": stats.pop("affected"), "edit_digest": digest,
                   "n_edits": count, "duration_s": duration_s,
                   "stats": stats}
            public_rows[name.replace("-", "_")] = row
            led.emit("artifact", candidate_id, "compiled", row["outcome"], row["reason"], digest)
    helper_receipts = public_rows.get("specialize_helper_calls", {}).get("stats", {}).get("proved_callers", {})
    if helper_receipts:
        from .validate_sym.helper_rebinding import foreign_targets

        source = offline_helpers.source
        foreign = foreign_targets(source, link)
        placed_units = link.by_uid()
        for uid, receipt in helper_receipts.items():
            unit = placed_units.get(uid)
            start = source.header.code_address + source.unit(uid).tc_offset
            if (unit is None or sha256_id(unit.record + unit.body) != receipt["caller_sha256"]
                    or foreign.enters(start, unit.delta, len(unit.body))):
                return _reject_b3(store, candidate_id, "failed:helper_caller_changed_after_proof",
                                  led, link, None, uid)
    tlb_indices = any(p.template_id == "tlb_index_rorx" for ps in link.rewritten.values() for p in ps)
    if tlb_indices:
        from .validate_sym.tlb_index import checked_projections, missing_projections

        proofs = checked_projections(snapshot, link, layout)
        missing = missing_projections(snapshot, link, proofs)
        if missing:
            return _reject_b3(store, candidate_id, "failed:tlb_index_proof", led, link, None, _few(missing))
    stage = A.staging_dir(store)
    try:
        try:
            write_b3_files(stage, snapshot, link)
        except ScExtRefused as e:
            return _reject_b3(store, candidate_id, f"failed:{e.code}", led, link, None, str(e))
        except ScFormatError as e:
            return _reject_b3(store, candidate_id, "write_sc", led, link, None, str(e))
        if ri is not None and runtime is not None:
            A.write_json_file(stage / "runtime_identity.json", ri)
        from .formats.supercache import canonical_snapshot_id

        out_sid = canonical_snapshot_id(stage / "cache.sc")
        if pipeline is None:
            pdoc = {"grow": sorted(plan.grow), "variants": len(plan.variants),
                    "rewrites": sorted(plan.rewrites)}
            pipeline = [{"pass": "b3-plan", "version": 1,
                         "params_sha256": sha256_id(canonical_json(pdoc)),
                         "outcome": "candidate" if not plan.empty else "no_change",
                         "reason": "", "affected": sorted(set(plan.grow) | set(plan.rewrites)),
                         "edit_digest": None, "duration_s": 0.0}]
        from .importer.warm_origin import compiled_sealed_fields

        try:
            sealed_fields = compiled_sealed_fields(snapshot, stage / "cache.sc")
        except (OSError, ValueError) as exc:
            return _reject_b3(store, candidate_id, "sealed_capture_binding", led, link, None, str(exc))
        sidecar: dict[str, Any] = {
            **sealed_fields,
            "schema": "fastdyn.artifact_sidecar", "version": 1,
            "input_snapshot_id": snapshot.snapshot_id, "output_snapshot_id": out_sid,
            "bundle_id": None if snapshot.bundle is None else snapshot.bundle.get("bundle_id"),
            "runtime_identity_id": None if ri is None else ri.get("runtime_identity_id"),
            "profile_ids": list(profile_ids), "pipeline": list(pipeline),
            "move_map": link.move_map(),
            "pinned": [{"unit": u, "reasons": list(reasons)} for u, reasons in placement.pinned()]
            if placement is not None else [],
            "validation_sha256": "sha256:" + "0" * 64, "tool_versions": A.tool_versions(),
            "loader_requirement": ((((LOADER_V7_TRUSTED_SC6_MEMBER_SKIP if any(
                                         m.skip_slots for r in link.firmware_regions
                                         for m in r.members) else LOADER_V7_TRUSTED_SC6)
                                      if link.ext is not None else LOADER_V7_TRUSTED)
                                     if link.firmware_regions[0].trusted else LOADER_V7)
                                    if link.firmware_regions else A.LOADER_V7),
            "x_candidate_id": candidate_id,
            "x_b3": {"grown": sorted(link.grown), "rewritten": sorted(link.rewritten),
                     "variants": [x.key for x in link.variants],
                     "firmware_regions": [r.region_id for r in link.firmware_regions],
                     "member_slot_skip": bool(getattr(plan, "member_slot_skip", False)),
                     "firmware_region_links": [
                         {"region_id": r.region_id,
                          "member_descriptors": r.member_descriptors,
                          "member_descriptor_refusal": r.member_descriptor_refusal,
                          "skipped_b3_slots": r.skipped_b3_slots,
                          "chainable_residual_slots": r.chainable_residual_slots}
                         for r in link.firmware_regions]},
        }
        for key, row in public_rows.items():
            sidecar["pipeline"].append({k: v for k, v in row.items() if k not in ("stats", "n_edits")})
            sidecar[f"x_{key}"] = row["stats"]
        if captured_helper_spec(snapshot.run_info):
            sidecar["x_helper_spec"] = True
        if link.ext is not None:
            sidecar["x_ext_artifact_id8"] = bytes(link.ext.artifact_id8).hex()
        if link.firmware_regions:
            from .formats.supercache import build_directory, read_region_directory

            directory = read_region_directory(stage / "cache.sc")
            if region_calls is not None:
                # Check the emitted member code and search hashes, edge fields
                # and SC7 identity even on the compile-only publication path.
                offsets = {unit.uid: unit.new_tb_offset for unit in link.units}
                expected = replace(build_directory(link, offsets), composed=link.ext is not None)
                if directory != expected:
                    return _reject_b3(store, candidate_id, "failed:private_member_readback",
                                      led, link, None)
            sidecar["x_firmware_artifact_id8"] = directory.artifact_id8.hex()
        if tlb_indices:
            sidecar["x_required_host_features"] = ["bmi2"]
        for k, x in (sidecar_extra or {}).items():
            if not k.startswith("x_"):
                raise ValueError(f"sidecar_extra key {k!r} must start with 'x_'")
            if k == "x_required_host_features":
                raise ValueError("host feature requirements are derived from the placed code")
            if k == "x_helper_spec":
                raise ValueError("x_helper_spec belongs to the captured translation mode")
            sidecar[k] = x
        if compile_only:
            public = read_sc(stage / "cache.sc")
            compiler_ok = (public.loadable and not public.skipped
                           and len(public.valid_slots) == len(link.units)
                           and [public.record_bytes[i] for i in public.valid_slots]
                           == [unit.record for unit in link.units]
                           and [public.bodies[i] for i in public.valid_slots]
                           == [unit.body for unit in link.units])
            if not compiler_ok:
                return _reject_b3(store, candidate_id,
                                  "failed:output_format_or_linker_mismatch", led, link, None)
            receipt = {
                "schema": "scopt.compile-receipt", "version": 1,
                "assurance": "compiler-produced/user-vouched", "audited": False,
                "input_snapshot_id": snapshot.snapshot_id,
                "output_snapshot_id": out_sid, "candidate_id": candidate_id,
                "units": len(link.units), "variants": len(link.variants),
                "firmware_regions": len(link.firmware_regions),
                "checks": ["format", "version", "bounds", "overlap", "branch_ranges",
                           "relocation_encoding", "continuations", "linker_readback"],
                "audit_command": ("scopt audit <artifact> --dynamic --baseline <input-snapshot> "
                                  "-c <config.toml> --out <audit-dir>"),
            }
            if tlb_indices:
                receipt["checks"].append("tlb_index_equivalence")
                receipt["tlb_index_proofs"] = {
                    "placed_sites": sum(len(spans) for spans in proofs.values()),
                    "placed_bodies": len(proofs),
                    "required_host_feature": "bmi2",
                }
            receipt.update(public_rows)
            receipt_bytes = A.write_json_file(stage / "compile-receipt.json", receipt)
            sidecar["validation_sha256"] = sha256_id(receipt_bytes)
            sidecar["x_assurance"] = receipt["assurance"]
            sidecar["x_audited"] = False
            sidecar["x_receipt"] = "compile-receipt.json"
            A.write_json_file(stage / A.SIDECAR, sidecar)
            A.write_json_file(stage / A.PROFILES, {"profiles": list(profile_ids)})
            led.emit("artifact", candidate_id, "accepted", "pass",
                     "compiler-produced/user-vouched", sidecar["validation_sha256"])
            led.write(stage / A.LEDGER)
            try:
                aid, final, status = A.publish(stage, store)
            except A.ArtifactError as exc:
                return _reject_b3(store, candidate_id, f"publish:{exc.code}", led, link,
                                  None, exc.detail)
            return B3PackageResult("published", candidate_id, None, aid, str(final),
                                   validation=None, link=link, reimport=None,
                                   publish_status=status, **public_rows)
        val, res = validate_b3(snapshot, link, stage, plan=plan, sidecar=sidecar, layout=layout,
                               semantic_exes=semantic_exes, v7_exes=v7_exes,
                               trusted_v7_exes=trusted_v7_exes,
                               runtime=ri, scparse=scparse,
                               sc6parse=sc6parse, **vkw)
        if not val.accepted:
            return _reject_b3(store, candidate_id, val.first_reason() or "validation", led,
                              link, val)
        if res is None:  # cannot happen when V8 passed; fail closed anyway
            return _reject_b3(store, candidate_id, "reimport_failed", led, link, val)
        unc = ([]) if link.firmware_regions else (
            uncertified_rows(val, link, plan) if not plan.empty or any(
                lu.rebound_helper_slots for lu in link.units) else [])
        if unc and not allow_uncertified:
            return _reject_b3(store, candidate_id, "certification_not_run", led, link, val,
                              f"edited artifact without {', '.join(unc)}")
        if unc:
            sidecar["x_uncertified"] = unc
            led.emit("artifact", candidate_id, "accepted", "skip",
                     "allow_uncertified: " + ",".join(unc))
        try:
            regions = list(res.regions) + multi_tb_rows(res, link, layout=layout, runtime=ri)
        except (ValueError, GuardError) as e:
            return _reject_b3(store, candidate_id, "failed:multi_tb_region", led, link, val,
                              str(e))
        vb = A.write_json_file(stage / A.VALIDATION, val.to_json(
            candidate_id=candidate_id, input_snapshot_id=snapshot.snapshot_id,
            output_snapshot_id=out_sid))
        sidecar["validation_sha256"] = sha256_id(vb)
        A.write_json_file(stage / A.SIDECAR, sidecar)
        (stage / A.REGIONS).write_bytes(b"".join(canonical_json(r) + b"\n" for r in regions))
        if link.firmware_regions:
            (stage / "firmware-regions.jsonl").write_bytes(
                b"".join(canonical_json(r) + b"\n" for r in res.firmware_regions))
        A.write_json_file(stage / A.PROFILES, {"profiles": list(profile_ids)})
        led.emit("artifact", candidate_id, "accepted", "pass", "V1-V24 (static)",
                 sidecar["validation_sha256"])
        led.write(stage / A.LEDGER)
        aid, final, st = A.publish(stage, store)
        return B3PackageResult("published", candidate_id, None, aid, str(final), None, val,
                               link, res, publish_status=st)
    finally:
        if stage.exists():
            A.remove_tree(stage)


def _reject_b3(store: Any, cid: str, reason: str, led: Ledger, link: Any, val: Any,
               detail: str = "") -> B3PackageResult:
    led.emit("artifact", cid, "accepted", "fail", reason)
    doc = {"candidate_id": cid, "reason": reason, "detail": detail,
           "link": None if link is None else link.to_json(),
           "validation": None if val is None else val.to_json(),
           "ledger": [r.to_json() for r in led.rows]}
    p = A.write_rejection(store, cid, doc)
    return B3PackageResult("rejected", cid, reason, rejection_path=str(p), validation=val,
                           link=link)


__all__ += ["write_b3_files", "package_b3", "B3PackageResult", "CERTIFYING_ROWS",
            "uncertified_rows", "certifying_rows", "hostsym_coverage", "coverage_rows",
            "certification_problems"]


# ---------------------------------------------------------------------------
# V12, V13 (entailment), V14, V18: hostsym rows (B3/B4 design §9.1-9.3, WP19)
# ---------------------------------------------------------------------------

def _verdict_row(v: Validation, code: str, check: str, verdict: Any) -> bool:
    if verdict.status == "equivalent":
        return v.add(code, check, True, verdict.detail, paths=[verdict.o_paths, verdict.n_paths])
    return v.add(code, check, False, verdict.detail, verdict.reason or "validation_mismatch",
                 verdict=verdict.status, paths=[verdict.o_paths, verdict.n_paths])


def v12_rows(v: Validation, checks: Iterable[tuple[str, Any]], *,
             required: Sequence[str] | None = None) -> bool:
    """V12: one row per changed unit, from :func:`scopt.validate_sym.check_equiv` (or
    :func:`~scopt.validate_sym.check_guarded_chain`) verdicts ``(label, Verdict)``.

    ``equivalent`` passes; ``mismatch`` fails with its failed code
    (``validation_mismatch``, ``edit_inside_ldst_block``, ``recovery_rows_changed``,
    ``host_abs_aliases_env``, ``guard_contract_violation``); ``inconclusive``
    fails with ``validation_inconclusive`` (the candidate is skipped_unknown).

    ``required`` (:func:`scopt.validate_sym.link_check.required_hostsym`) are the
    labels the link needs; the "no changed unit" skip is only written when it is
    empty (coverage itself: :func:`coverage_rows`).
    """
    ok = True
    n = 0
    for label, verdict in checks:
        n += 1
        ok &= _verdict_row(v, "V12", f"equiv:{label}", verdict)
    if n == 0 and not required:
        v.add("V12", "equiv", None, "no changed unit")
    return bool(ok)


def v13_entailment_rows(v: Validation, checks: Iterable[tuple[str, Any]], *,
                        required: Sequence[str] | None = None) -> bool:
    """V13, path-condition part (WP19): for every grown R', every path reaching a
    guarded slot entails each declared guard atom and the stub has no store,
    call or LDST (:func:`~scopt.validate_sym.check_guarded_chain`). The
    structural V13 checks (template bytes, reset paths, offsets) are WP18's."""
    ok = True
    n = 0
    for label, verdict in checks:
        n += 1
        ok &= _verdict_row(v, "V13", f"guard_entailment:{label}", verdict)
    if n == 0 and not required:
        v.add("V13", "guard_entailment", None, "no guarded slot")
    return bool(ok)


def v14_rows(v: Validation, facts: Iterable[Mapping[str, Any]], *,
             required: Sequence[tuple[str, Sequence[str]]] | None = None) -> bool:
    """V14: fact certification per SPEC link.

    Each item: ``label``, ``cert`` (:class:`~scopt.validate_sym.FactCert` from
    hostsym on R'), ``proposed`` (the ``exit-facts@1`` value) and ``provenance``
    (the ``patch-join@1`` row, or None). Rows: ``certified`` (else
    ``fact_not_constant`` / ``validation_inconclusive``), ``proposer_equal``
    (else ``fact_derivation_mismatch``, a failed tool bug), ``provenance``
    (else ``provenance_unexplained``).

    ``required`` are the link's SPEC links ``(prefix, fact labels)``: a link whose
    variant declares no fact gets a ``no_fact:<prefix>`` skip row (its ``P`` is the
    guard atoms, certified by V13 entailment and V12 on the C' context); the "no
    SPEC link" skip is only written when there is no SPEC link.
    """
    ok = True
    n = 0
    for f in facts:
        n += 1
        lab = f["label"]
        cert = f["cert"]
        reason = {"not_constant": "fact_not_constant", "unreached": "fact_not_constant",
                  "inconclusive": "validation_inconclusive"}.get(cert.status, "fact_not_constant")
        ok &= v.add("V14", f"certified:{lab}", cert.certified,
                    f"{cert.status} value {cert.value} on {cert.paths} paths: {cert.detail}",
                    reason, cert_hash=cert.cert_hash)
        if cert.certified:
            ok &= v.add("V14", f"proposer_equal:{lab}", cert.value == f.get("proposed"),
                        f"certifier {cert.value} proposer {f.get('proposed')}",
                        "fact_derivation_mismatch")
        prov = f.get("provenance")
        ok &= v.add("V14", f"provenance:{lab}", prov is not None,
                    str(prov) if prov is not None else "no patch-join row",
                    "provenance_unexplained")
    for prefix, labels in (required or ()):
        if not labels:
            v.add("V14", f"no_fact:{prefix}", None, "the variant declares no fact: P = the "
                  "guard atoms (V13 guard_entailment on R', V12 on the C' context)")
    if n == 0 and not required:
        v.add("V14", "facts", None, "no SPEC link")
    return bool(ok)


def v18_rows(v: Validation, selftest: Mapping[str, Any] | None) -> bool:
    """V18: the hostsym self-test document (:func:`scopt.validate_sym.selftest.run_selftest`)
    passed for this kernel (``kernel_id`` = hash of the validate_sym sources) and
    capstone version: native ``ctypes``+``mmap(PROT_EXEC)`` check of every concrete
    form and the synthetic mutation suite 100 % rejected."""
    import capstone

    from .validate_sym.selftest import kernel_id

    if selftest is None:
        return v.add("V18", "selftest", False, "no hostsym self-test document",
                     "hostsym_selftest_missing")
    cur = kernel_id()
    if selftest.get("kernel_id") != cur or \
            selftest.get("capstone_version") != capstone.__version__:
        return v.add("V18", "selftest", False,
                     f"self-test of kernel {selftest.get('kernel_id')} / capstone "
                     f"{selftest.get('capstone_version')}; current {cur} / {capstone.__version__}",
                     "hostsym_selftest_stale")
    nat = selftest.get("native", {})
    mut = selftest.get("mutants", {})
    oracle = selftest.get("x_oracle", {"kind": "execution-host-x86-64", "arch": selftest.get("host")})
    ok = v.add("V18", "native_semantics", nat.get("status") == "pass",
               f"{nat.get('forms')} forms, {nat.get('trials')} trials, "
               f"{nat.get('n_failures')} failures ({nat.get('status')})", "hostsym_selftest_failed",
               oracle=oracle)
    ok &= v.add("V18", "mutation_suite", bool(mut.get("all_rejected")) and
                bool(mut.get("controls_ok")),
                f"{mut.get('rejected')}/{mut.get('mutants')} rejected, controls_ok "
                f"{mut.get('controls_ok')}", "hostsym_selftest_failed")
    return bool(ok)


__all__ += ["v12_rows", "v13_entailment_rows", "v14_rows", "v18_rows"]
