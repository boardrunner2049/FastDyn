"""Run native WHOPR add-ons against one linked WHOPR cache."""

import json
from collections import Counter
from dataclasses import replace
from pathlib import Path

from scopt.canon import fnv1a64
from scopt.formats.sc_records import ScRecord, sha256_sparse
from scopt.formats.supercache import read_region_directory, write_composed_cache, write_region_cache

from .instructions import rewrite


def publish(directory, name, link, stats):
    directory = Path(directory)
    stage = directory / name
    stage.mkdir(parents=True, exist_ok=True)
    cache = stage / "cache.sc"
    tmp = stage / "candidate.tmp"
    parts = [(u.record, u.body) for u in link.units]
    if link.ext is None:
        write_region_cache(tmp, link.header, parts, link)
    else:
        write_composed_cache(
            tmp, link.header, parts, link, [v.body for v in link.variants],
            rewritten=bool(link.grown or link.rewritten),
        )
    read_region_directory(tmp)
    tmp.replace(cache)
    receipt = {
        "pass": name,
        "sha256": sha256_sparse(cache),
        "stats": dict(stats),
    }
    (stage / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt


def instructions_arm(link, effective, name, wrapper_targets=None, body_edit=None):
    stats = Counter()
    records = {u.uid: ScRecord.from_bytes(u.record) for u in link.units}
    arena = link.header.code_address

    def edit(code, tc, uid, unit, member, kind):
        if body_edit is not None:
            new = body_edit(code, arena + tc, unit, stats)
        elif name == "Inliner":
            from .opportunities import inline_tail_wrappers
            new = inline_tail_wrappers(code, arena + tc, unit, wrapper_targets, stats)
        else:
            new = rewrite(code, arena + tc, unit, member, records[uid], name, stats)
        stats[kind + "_visited"] += 1
        if new != code:
            stats[kind + "_changed"] += 1
        return new

    public = []
    for u in link.units:
        r = records[u.uid]
        code = u.body[: r.tc_size]
        out = edit(code, r.tc_offset, u.uid, effective[u.uid], None, "public")
        public.append(replace(u, body=out + u.body[r.tc_size :]) if out != code else u)
    regions = []
    for region in link.firmware_regions:
        members = []
        for m in region.members:
            out = edit(m.code, m.tc_offset, m.source_uid, m.effective_unit, m, "member")
            members.append(replace(m, code=out) if out != m.code else m)
        regions.append(replace(region, members=tuple(members)))
    variants = []
    entries = []
    for v, e in zip(link.variants, link.ext.variants if link.ext else (), strict=True):
        out = edit(
            v.code, v.tc_offset, v.src_uid, effective[v.src_uid], None, "variant"
        )
        body = out + v.body[v.tc_size :]
        variants.append(replace(v, body=body))
        entries.append(replace(e, code_fnv64=fnv1a64(body)))
    return replace(
        link,
        units=tuple(public),
        firmware_regions=tuple(regions),
        variants=tuple(variants),
        ext=replace(link.ext, variants=tuple(entries)) if link.ext else None,
    ), stats


INSTRUCTION_PASSES = (
    "ShortenInstructions",
    "RemoveNops",
    "NormalizeCFG",
    "StripRepRet",
    "SimplifyRODataLoads",
    "FixupBranches",
    "Peepholes",
    "SimplifyConditionalTailCalls",
    "ReorderData",
    "RegReAssign",
    "FrameOptimizerPass",
    "Inliner",
)
LAYOUT_PASSES = (
    "IdenticalCodeFolding",
    "ReorderBasicBlocks",
    "SplitFunctions",
    "LoopInversionPass",
    "ReorderFunctions",
    "AlignerPass",
    "EliminateUnreachableBlocks",
    "TailDuplication",
    "IndirectCallPromotion",
    "RetpolineInsertion",
    "WholeCacheReorderFunctions",
    "CompactRemoveNops",
    "CompactShortenInstructions",
)


def build_study(directory, snapshot, plan, package, runtime, profiles=()):
    from scopt.formats.envlayout_v1 import find_envlayout
    from scopt.guard import GuardOffsets
    from scopt.link import NativeLinkerV2
    from scopt.passes.bolt_copy_layout import synthetic_graph

    from .audit import audit, tail_wrapper_targets
    from .layout import native_layout

    directory = Path(directory)
    link = package.link
    if (
        not link
        or not link.firmware_regions
        or any(r.trusted and not r.member_descriptors for r in link.firmware_regions)
    ):
        raise ValueError("study requires independently described firmware region members")
    runtime = runtime or snapshot.runtime
    offsets = GuardOffsets.from_layout(find_envlayout(runtime["qemu_sha256"]))
    linker = NativeLinkerV2(snapshot, plan, offsets=offsets, derive_captures=False)
    effective, _ = linker.effective_units(list(snapshot.units()))
    identity = publish(directory, "identity", link, {})
    expected = sha256_sparse(Path(package.artifact_dir) / "cache.sc")
    if identity["sha256"] != expected:
        raise ValueError("study control differs from published WHOPR cache")
    graph, _, _ = synthetic_graph(snapshot, link)
    baseline, _ = native_layout(snapshot, plan, offsets, graph, "identity")
    if (
        baseline.units != link.units
        or baseline.firmware_regions != link.firmware_regions
        or baseline.variants != link.variants
    ):
        raise ValueError("native relink differs from WHOPR placement")
    report = {
        "baseline": expected,
        "audit": audit(link, effective, runtime),
        "arms": {},
    }
    wrappers = tail_wrapper_targets(runtime, report["audit"]["resolved_host_symbols"])
    for name in (*INSTRUCTION_PASSES, *LAYOUT_PASSES):
        if name in INSTRUCTION_PASSES:
            candidate, stats = instructions_arm(link, effective, name, wrappers)
        else:
            candidate, stats = native_layout(snapshot, plan, offsets, graph, name)
        report["arms"][name] = publish(directory, name, candidate, stats)
    if all(not r.trusted for r in link.firmware_regions):
        from scopt.analysis.helper_hot_loop import exact_loop_profile
        from .layout import whole_cache_calls, observed_public_layout, observed_split_layout
        for name, mitigation in (("WholeCacheIndirectCallPromotion", False),
                                 ("WholeCacheRetpolineInsertion", True)):
            candidate, stats = whole_cache_calls(snapshot, plan, offsets, effective,
                                                 report["audit"], mitigation)
            report["arms"][name] = publish(directory, name, candidate, stats)
        for profile in profiles:
            if exact_loop_profile(profile, snapshot.snapshot_id, "boot"):
                name = "ObservedPublicReorderFunctions"
                candidate, stats = observed_public_layout(snapshot, plan, offsets, profile, "boot")
                report["arms"][name] = publish(directory, name, candidate, stats)
                name = "ObservedSplitFunctions"
                candidate, stats = observed_split_layout(snapshot, plan, offsets, profile,
                                                         "boot", graph)
                report["arms"][name] = publish(directory, name, candidate, stats)
                break
    (directory / "study.json").write_text(json.dumps(report, indent=2) + "\n")
    return {
        "directory": str(directory),
        "baseline": expected,
        "arms": len(report["arms"]),
    }
