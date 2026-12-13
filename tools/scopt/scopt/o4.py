"""scopt O4: one recorded decision per pass, firmware mode, speed knob and runtime setting.

The rule, in the user's words: "we should have one config that include all of our good
things let's call it O4.  Do that! and O4 remains the best.  Note it down as well.
Whatever the best speed optimizations are there MUST BE included in O4~!"
Refined by the user on 2026-11-26: "We can't have a perfect configuration, that always win.
Since its workload dependent. Win in most cases is fine" and "the key is to have all our
optimizations in recursive manner".

The current rule is task-local: an important affected-task win with regression
controls qualifies even if mission timing is neutral. ``docs/O4.md`` documents
this policy; the manifest tests enforce explicit included/eligible/excluded
status and retain historical measurements under MEASURED_REVISION. New compiler
code is never claimed measured by reusing an older revision's evidence.
Ratios are time(reference) / time(arm); triples are packet / uart / cli; R1 and R2 are the
round-1 (/data/scfix-campaign/TIMING.md) and round-2 (/data/scfix-r2/TIMING.md) campaigns.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping

INCLUDED, EXCLUDED, ELIGIBLE = "included", "excluded", "eligible"
ELIGIBLE_REASONS = frozenset({"task_evidence_pending"})
INCLUDE_REASONS = frozenset({"measured_best", "bundle", "required", "reference", "default",
                             "fidelity"})
EXCLUDE_REASONS = frozenset({"measured_slower", "measured_neutral", "same_bytes",
                             "not_applicable_sealed", "not_composable", "superseded", "unsafe",
                             "control", "unmeasured", "unmeasured_low",
                             "diagnostic"})   # instrumentation, never a speed setting
MARGINALS = frozenset({"PROVEN_GAIN", "NEUTRAL", "HARMFUL", "UNMEASURED", None})
HARDWARE_TARGET_HELP = ("O4-hw produces a firmware ELF. Use FirmBOLT for the hardware target. "
                        "Use scopt optimize -O4-emu for a FastDyn emulator cache.")
MEASURED_REVISION = "O4-r3"
REFERENCE = "sealed-pgo-7-b3"          # loaded from PIPELINES_DIR, never $SCOPT_PIPELINES_DIR
WORKLOADS = ("packet", "uart", "cli")
EVIDENCE = "docs/o4-evidence.json"


@dataclass(frozen=True)
class Decision:
    status: str                        # INCLUDED | EXCLUDED | ELIGIBLE
    reason: str                        # reason set matching status
    evidence: str                      # docs/O4.md section, then the numbers; never empty
    params: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    enabled: bool = False              # INCLUDED default-disabled pass: O4 sets enabled = true
    arm: str | None = None             # the campaign arm that decides or decided it
    marginal: str | None = None        # the item's own effect inside O4


def _inc(reason, evidence, *, params=None, enabled=False, arm=None, marginal=None):
    return Decision(INCLUDED, reason, evidence, MappingProxyType(dict(params or {})), enabled,
                    arm, marginal)


def _exc(reason, evidence, *, params=None, arm=None, marginal=None):
    return Decision(EXCLUDED, reason, evidence, MappingProxyType(dict(params or {})), False,
                    arm, marginal)


def _eligible(evidence, *, arm=None, marginal=None):
    return Decision(ELIGIBLE, "task_evidence_pending",
                    "O4.md#task-level-selection: unmeasured or aggregate-neutral passes remain eligible; "
                    "await affected-task coverage, throughput and regression guards. Historical: " + evidence,
                    arm=arm, marginal=marginal)


_IN = "O4.md#historical-pass-measurements"
_OUT = "O4.md#what-is-not-in-o4-and-why"
_CAND = "O4.md#candidates-and-their-status"
_RUN = "O4.md#using-o4"
_B3 = ("B3 GENERAL chaining is the gain: s6/s6b3 R2 1.1782 / 1.1850 / 1.2089, R1 1.151 / "
       "1.189 / 1.225, all above_floor; p7/c7b3 R2 1.0596 / 1.0839 / 1.0584")
_SPEC = ("B3 SPEC bundle: c7b3 makes 0 / 9 / 1 variants (0 / 6 / 1 constant-propagation "
         "patches); kept, as O4 has every optimization; its removal X4 o4_nospec was neutral "
         "(A2 +0.32% [-0.24%, +0.88%])")

PASSES: Mapping[str, Decision] = MappingProxyType({
    # -- in O4 (revision 3 = revision 1, c7b3, with recursive priced exhaustive regions and
    #    net-work ranked chain-static; every pass of revision 1 stays) -------------------
    "chain-returns": _inc("measured_best", f"{_IN}: {_B3}", enabled=True, marginal="PROVEN_GAIN"),
    "chain-static": _inc("measured_best", f"{_IN}: {_B3}", enabled=True, marginal="PROVEN_GAIN"),
    "firmware-inline": _inc(
        "measured_best", f"{_IN}: recursive regions; part of c7b3; alone s6/p7 R2 1.1259 / 1.1094 / 1.1690. "
        "Without regions O4 is slower: X3 o4_noregions cli -1.65% (A2), F -1.38% pooled. On top "
        "of B3 NEUTRAL: s6b3/c7b3 R1 1.013 / 1.023 / 1.020 (R1's c7b3 had no member skip), R2 "
        "1.0167 / 0.9901 / 1.0148, all within_noise (mean about +1.3%)", arm="o4_noregions",
        marginal="NEUTRAL"),
    "host-inline": _inc(
        "bundle", f"{_IN}: sealed-pgo-7 parameters, part of c7b3; applies 1 / 0 / 0 sites "
        "(packet helper_shl_cc); costs a gdb counted replay. Kept: O4 has every optimization; "
        "its removal X1 was neutral (A2 +0.24% [-0.30%, +0.77%]) and F ties O4-r3's form with "
        "o4r3d, which drops it and the SPEC bundle (+0.10% [-0.60%, +0.80%])", arm="o4_nohi",
        marginal="NEUTRAL"),
    "specialize-returns": _inc("bundle", f"{_IN}: {_SPEC}", enabled=True, arm="o4_nospec",
                               marginal="NEUTRAL"),
    "constant-propagation": _inc(
        "bundle", f"{_IN}: {_SPEC}; HARMFUL on the fixture (0.943x prefix, 0.960x ablation)",
        arm="o4_nocp", marginal="HARMFUL"),
    "branch-folding": _inc("bundle", f"{_IN}: {_SPEC}; fixture prefix 0.985x [0.951, 0.999]",
                           arm="o4_nospec", marginal="NEUTRAL"),
    "dead-host-ops": _inc("bundle", f"{_IN}: {_SPEC}; fixture prefix 1.022x, ablation 0.982x",
                          arm="o4_nospec", marginal="NEUTRAL"),
    # -- not in O4 ----------------------------------------------------------------------
    "icount-entry-sfb": _exc(
        "not_applicable_sealed", f"{_OUT}: sealed icount-off TBs have no entry debit; --o4-runtime irq can opt in with --icount-entry-sfb (the ordinary "
        "tier's SFB+B3, c5, compute 1.161x)"),
    "irq-entry-mem-compare": _exc(
        "not_applicable_sealed", f"{_OUT}: its shape check needs the can_do_io=0 store that "
        "sealed hot TBs do not have, and a rewritten poll fails trusted_irq_prefix_shape (P15)"),
    "align-trace-pages": _eligible( f"{_OUT}: page-offset placement now composes with regions. Its marginal "
        "effect on sealed O4 is unmeasured (P1 was measured separately)", arm="align-trace-pages"),
    "page-aware-local-layout": _eligible( f"{_OUT}: page-aware placement now composes with regions. Its marginal "
        "effect on sealed O4 is unmeasured", arm="page-aware-local-layout"),
    "llvm-cache-layout": _eligible( f"{_OUT}: alternative to cluster-hot. Earlier C2 used B3 alone. "
        "Its LLVM order with firmware regions has no O4 timing", arm="b3l"),
    "cluster-hot": _eligible( f"{_OUT}: O4-layout public placement bundle, "
                        "paired packet/UART/CLI ratios 0.9874/1.0007/0.9879", arm="O4-layout"),
    "order-cold": _eligible( f"{_OUT}: O4-layout public placement bundle, "
                       "all three comparisons within the A/A noise band", arm="O4-layout"),
    "hotcold-partition": _eligible( f"{_OUT}: classifier used by O4-layout's "
                              "public placement bundle", arm="O4-layout"),
    "specialize-edges": _exc("measured_slower", f"{_OUT}: fixture ablation 0.927x "
                             "[0.902, 0.992] (P26)"),
    "eliminate-state-sync": _eligible( f"{_OUT}: compute +0.14% "
                                 "[-0.05%, +0.56%] (P8)"),
    "local-scalar-cleanup": _eligible( f"{_OUT}: FreeRTOS 0.992x "
                                 "[0.967, 1.009] (P17)"),
    "native-scalar-cleanup": _eligible( f"{_OUT}: ablation 0.964x "
                                  "[0.939, 1.011] (P19)"),
    "region-state-dse": _eligible( f"{_OUT}: fixture 0.977x [0.940, 1.001] (P22)"),
    "region-state-forward": _eligible( f"{_OUT}: 0.987x prefix, 0.976x "
                                 "ablation (P23)"),
    "fold-exit-pc-update": _eligible( f"{_OUT}: 0.999x, 0.996x (P10)"),
    "retire-ordinary-exits": _exc("unmeasured_low", f"{_OUT}: returns direct exits to "
                                  "dispatch, which works against chaining (P24)"),
    "move-units": _exc("control", f"{_OUT}: explicit placements, a tool, not a policy (P18)"),
    "identity": _exc("control", f"{_OUT}: round-trip control (P14)"),
    "reverse-layout": _exc("control", f"{_OUT}: linker stress test (P25)"),
})

FIRMWARE_MODES: Mapping[str, Decision] = MappingProxyType({
    "exhaustive": _inc(
        "measured_best", f"{_IN}: priced (cost_model profile) exhaustive selection expands every "
        "call of a region recursively (expand_nested); A5 o4_pwhopr against O4-r1 (H) pooled "
        "+0.93% [+0.44%, +1.42%]; O4-r3 (o4r3c) against O4-r1 (R3) pooled +1.06% (LB +0.61%), "
        "packet +0.76%, uart +0.43%, cli +1.74%. The unpriced w7 arms were slower (s6/w7 0.8513 / "
        "0.6921 / 0.9109) but also copied unbounded helper graphs", arm="o4_pwhopr",
        marginal="PROVEN_GAIN"),
    "hot-loop": _exc(
        "superseded", f"{_OUT}: O4-r1's mode (p7 against s6 R2 1.1259 / 1.1094 / 1.1690); "
        "superseded by priced exhaustive selection in O4-r3 (R3 +1.06% pooled; F: O4-r1 -1.01% "
        "against o4r3d)", arm="o4_pwhopr"),
    "firmlooper": _exc("superseded", f"{_OUT}: v1, superseded by v2 and v3 (F3)"),
    "firmlooper-v2": _exc("superseded", f"{_OUT}: superseded by v3; s6/fl2 R2 1.0134 / "
                          "0.9892 / 1.0037 (F4)"),
    "firmlooper-v3": _exc(
        "measured_slower", f"{_OUT}: alone p7/fl3 0.9580 / 0.9505 / 0.8736 (cli below_floor); "
        "composed with B3 it is challenger C1 (fl3b3) and, priced, C1p (fl3b3p)",
        arm="fl3b3p"),
    "hot-loop-tasks": _exc(
        "measured_neutral", f"{_CAND}: A2a, hot-loop's roots plus the FirmLooper v3 task-loop "
        "roots the profile did not nominate; packet +1 region (memset 0x48ec), uart and cli "
        "O4-r1's bytes; A2 against O4-r1 p 0.10 (not shown faster), F -0.56% pooled; priced "
        "exhaustive selection already admits every profitable root", arm="o4_tasks"),
})

_CAL = "never swept; calibrated on the a1bdec6 packet run (F14)"
_NOT_BINDING = "H1: the hot sites are refused by selected_root_unsupported, not by this limit"
_B3_DEFAULT = "never run on sealed with another value (B4-B6); no admission refusal it causes"


def _knobs():
    k = {}

    def put(pass_name, names, decision):
        for name in names.split():
            k[(pass_name, name)] = decision

    fw = "firmware-inline"
    k[(fw, "mode")] = _inc("measured_best", f"{_IN}: priced exhaustive, recursive (A5; R3 "
                           "+1.06% pooled against O4-r1)", params={"mode": "exhaustive"},
                           arm="o4_pwhopr", marginal="PROVEN_GAIN")
    for name in ("private_member_cleanup", "private_member_layout"):
        k[(fw, name)] = _inc("bundle", "O4.md#private-firmware-members: specialize and place "
                             "private copies after region admission", params={name: True}, arm="O4-r6")
    k[(fw, "private_branch_threading")] = _inc(
        "default", "O4.md#private-firmware-members: redirect a private Jcc directly to its existing "
        "internal branch destination. The isolated CRC loop improved, and the complete "
        "Packet screening interval includes parity.", params={"private_branch_threading": False})
    k[(fw, "private_read_forwarding")] = _inc(
        "measured_best", "O4.md#private-read-translation-reuse: +1.27% full Packet throughput "
        "with a linked helper catalog and identical cache bytes on Kernbench and Libbench.",
        params={"private_read_forwarding": True}, arm="O4-private-reads", marginal="PROVEN_GAIN")
    k[(fw, "nested")] = _inc("default", f"{_IN}: exhaustive always expands nested calls "
                             "recursively (expand_nested=True, depth 5 / 5 / 5; 7,052 / 1,228 / "
                             "1,470 members in A5's regions)")
    k[(fw, "cost_model")] = _inc("measured_best", f"{_IN}: 'profile' prices each recursive "
                                 "closure from the sealed steady profile (A5 against O4-r1, "
                                 "H pooled +0.93%; the unpriced w7 arms, which also copied "
                                 "unbounded helper graphs, were slower: s6/w7 0.85 / 0.69 / 0.91)",
                                 params={"cost_model": "profile"}, arm="o4_pwhopr")
    k[(fw, "m4_private_guard")] = _inc(
        "default", f"{_IN}: enable the capture-bound Cortex-M4 private FP context guard explicitly.",
        params={"m4_private_guard": False})
    k[(fw, "call_coverage_percent")] = _inc(
        "default", f"{_IN}: the sealed exhaustive policy considers every candidate. IRQ hot-loop "
        "selection ranks observed calls by volume.", params={"call_coverage_percent": 100})
    k[(fw, "min_call_count")] = _exc(
        "superseded", f"{_CAND}: O4-r1's hot-loop gate (1000); priced exhaustive selection "
        "prices every call instead (A7 at 2 on hot-loop: +0.10%, not shown)",
        params={"min_call_count": 1000}, arm="o4_min2")
    k[(fw, "residual_goto_tb")] = _inc(
        "default", f"{_CAND}: 'auto' prices B3-grown members unchainable; A1 ('chained') is "
        "workload dependent: A2 packet +1.82%, uart -0.99%, pooled -0.09%", arm="o4_chained")
    k[(fw, "isb_boundary")] = _inc(
        "default", f"{_CAND}: absent, so regions defer PendSV at their ISB edges under the "
        "trusted contract; I1 o4_isb +0.19% alone (A2), but O4-r2 (A5 + I1 + X1 + X4) lost on "
        "packet (B1 -1.21%), so the rule stays off", arm="o4_isb")
    k[(fw, "planner")] = _inc(
        "reference", f"{_CAND}: 'whopr' as c7b3; its partition order is the pricing order and "
        "changes admission (legacy on O4-r1: packet roots differ, +0x82066 / -0x828da; uart and "
        "cli O4-r1's bytes)",
        params={"planner": "whopr"}, arm="o4_legacy")
    k[(fw, "partitions")] = _inc("reference", f"{_CAND}: 4 as c7b3 (WHOPR planner)",
                                 params={"partitions": 4}, arm="o4_legacy")
    k[(fw, "workers")] = _inc("reference", f"{_CAND}: 4 as c7b3 (WHOPR planner; compile time)",
                              params={"workers": 4}, arm="o4_legacy")
    k[(fw, "member_slot_skip")] = _inc(
        "required", f"{_IN}: 'on' refuses a QEMU without member skip at optimize time. "
        "c7b3_noskip/c7b3 1.0131 / 1.0274 / 0.9769 within_noise; residual exits 10 to 1, 7,673 "
        "to 2, 10,488 to 3 (NEUTRAL, enabling)", params={"member_slot_skip": "on"},
        marginal="NEUTRAL")
    for name, value in (("trust", "user"), ("interrupts", "disabled"), ("icount", "ignored")):
        k[(fw, name)] = _inc("required", f"{_IN}: the trusted contract (Q1, F6; trusted / safe "
                             "1.038x [1.021, 1.092] on boot)", params={name: value})
    k[(fw, "phase")] = _inc("required", f"{_IN}: the sealed steady profile's phase (B9, F9)",
                            params={"phase": "steady"})
    k[(fw, "entry_chain")] = _inc("default", f"{_IN}: 'auto'; sealed captures are exact-PC, "
                                  "so it has no effect (F13)")
    put(fw, "cost_byte_ns cost_dispatch_ns cost_guard_ns cost_lookup_ns cost_margin "
        "cost_min_net_per_call_ns cost_poll_ns", _inc("default", f"{_IN}: {_CAL}"))

    for cp in ("chain-returns", "chain-static"):
        k[(cp, "targets_per_exit")] = _inc(
            "reference", f"{_IN}: 2 as c7b3; limited by the two goto_tb slots (B1)",
            params={"targets_per_exit": 2})
        put(cp, "c_lookup c_guard c_fail c_link min_pass_share min_target_hits compact_guard "
            "reverse_general_pair max_total_growth_bytes", _inc("default", f"{_IN}: {_B3_DEFAULT}"))
        k[(cp, "max_units")] = _inc(
            "default", f"{_IN}: the 256-unit cap binds only on packet chain-static (27 exits "
            "refused slot_budget under O4-r1, 16 under O4-r3's ranking); O4-layout uses -1 "
            "for chain-static, admitting 272 packet sources. See the packet ablation")
    k[("chain-returns", "min_return_share")] = _inc("default", f"{_IN}: {_B3_DEFAULT}")
    for name, value in (("rank_by_net_work", True), ("c_target_check", 0.0)):
        k[("chain-static", name)] = _inc(
            "measured_best", f"{_IN}: A3 ranks chain-static slots by net work; A2 against O4-r1 "
            "packet +1.51% [+0.48%, +2.54%] (uart and cli same bytes); in O4-r3 (o4r3c) R3 packet "
            "+0.76% against o4_pwhopr's -0.36%", params={name: value}, arm="o4_rank")
    put("chain-returns", "rank_by_net_work c_target_check", _inc(
        "default", f"{_IN}: {_B3_DEFAULT}; its unit cap does not bind (47 / 43 / 28 slots), so "
        "no ranking arm (design 5, finding 10)"))

    sr = "specialize-returns"
    for name, value in (("targets_per_exit", 2), ("max_variants_per_c", 2), ("max_variants", 64),
                        ("growth_fraction", 0.10)):
        k[(sr, name)] = _inc("reference", f"{_IN}: as c7b3; not binding (no growth_budget "
                             "refusal, B7)", params={name: value})
    put(sr, "c_fail c_guard c_lookup max_code_growth_bytes min_pass_share",
        _inc("default", f"{_IN}: {_B3_DEFAULT}"))

    hi = "host-inline"
    for name, value in (("mode", "maximal"), ("trusted_all_helpers", True),
                        ("trusted_rank_by", "frequency"), ("trusted_selected_root", True),
                        ("hot_loop_only", True), ("min_site_calls", 1000)):
        k[(hi, name)] = _inc("reference", f"{_CAND}: sealed-pgo-7's host-inline policy (H1), "
                             "as c7b3; ablation X1, alternatives A4 and A6",
                             params={name: value}, arm="o4_nohi")
    k[(hi, "trusted_helper_switches")] = _inc(
        "default", "O4.md#helper-switch-resolution: opt-in ELF jump table resolution",
        params={"trusted_helper_switches": False})
    k[(hi, "trusted_trim_return_clears")] = _inc(
        "default", "O4.md#helper-switch-resolution: opt-in dead register clears at private returns",
        params={"trusted_trim_return_clears": False})
    k[(hi, "trusted_switch_call_frame")] = _inc(
        "default", "O4.md#helper-switch-resolution: opt-in matched CALL/RET for framed switch roots",
        params={"trusted_switch_call_frame": False})
    k[(hi, "trusted_switch_direct_return")] = _inc(
        "default", "O4.md#helper-switch-resolution: opt-in private return with a proven stack slot",
        params={"trusted_switch_direct_return": False})
    k[(hi, "trusted_caller_arguments")] = _inc(
        "default", "O4.md#caller-argument-specialization: opt-in specialization of a private helper root",
        params={"trusted_caller_arguments": False})
    k[(hi, "trusted_preserve_root_frame")] = _inc(
        "default", "O4.md#frame-preserving-helper-inlining: opt-in O4-frames candidate; "
        "downstream B3 does not yet model framed fragments", params={"trusted_preserve_root_frame": False})
    k[(hi, "preserve_chaining")] = _inc(
        "default", "O4.md#frame-preserving-helper-inlining: O4-fixedpoint conservatively retains "
        "dispatcher tails; frozen r5 keeps its original selection", params={"preserve_chaining": False})
    k[(hi, "trusted_inline_growth_budget")] = _inc(
        "required", "O4.md#iterative-host-inlining: alternate expansion and native analysis to a fixed point; "
        "64 KiB cumulative helper-graph growth budget per selected site", params={"trusted_inline_growth_budget": 65536})
    k[(hi, "inline_scalar_fp_paths")] = _inc(
        "default", f"{_IN}: scalar FP paths are opt-in for IRQ O4.", params={"inline_scalar_fp_paths": False})
    k[(hi, "trusted_max_source_graph_bytes")] = _inc(
        "default", f"{_CAND}: no source-graph cutoff; emitted iterative growth is bounded "
        "separately. Historical A4 and A6 source limits were 32768", arm="o4_hotgraph")
    k[(hi, "hot_site_policy")] = _inc(
        "required", "O4.md#hot-site-nomination: union of exact trace-hot sites and FirmLooper v3 task-loop instructions; "
        "inference selects candidates without weakening helper proofs", params={"hot_site_policy": "trace-or-firmlooper"})
    k[(hi, "hot_loop_kinds")] = _inc(
        "default", f"{_CAND}: 'transfer'; A4 follows the firmware loop kinds with full graphs "
        "(13 / 20 / 2 sites)", arm="o4_hotgraph")
    k[(hi, "allow_partial")] = _inc(
        "default", f"{_CAND}: off; A6 is bounded unrestricted host-inline (1,005 / 1,455 / "
        "1,472 sites)", arm="o4_hostall")
    put(hi, "allow_faulting bridge compact_frame include_hot_shared_wrappers max_callee_bytes "
        "max_cfg_insns max_growth_per_unit max_inline_depth max_sites max_sites_per_unit "
        "max_total_growth min_tb_entries static_max_callee_bytes trusted_allow_tb_entry_proxy "
        "trusted_max_total_growth trusted_min_tb_entries trusted_root_wrapper_only udiv_mode "
        "udiv_only", _inc("default", f"{_IN}: {_NOT_BINDING}"))
    k[(hi, "phase")] = _inc("default", f"{_IN}: which helper-PGO phase ranks sites; the "
                            "counted replay is whole-run either way (C2)")
    for name in ("constant-propagation", "branch-folding", "dead-host-ops"):
        k[(name, "max_patches")] = _inc("default", f"{_IN}: no max_patches refusal in c7b3's "
                                        "receipts")
    return MappingProxyType(k)


KNOBS: Mapping[tuple[str, str], Decision] = _knobs()

NON_SPEED: Mapping[tuple[str, str], str] = MappingProxyType({
    ("firmware-inline", "policy_options"): "read only by the firmlooper modes and "
                                           "hot-loop-tasks (task-loop discovery)",
    ("host-inline", "site_profile_path"): "input plumbing: set by --pgo-launch training",
    ("host-inline", "site_profile_sha256"): "input plumbing: set by --pgo-launch training",
    ("host-inline", "max_wall_s"): "a wall-clock guard on compile time",
    ("constant-propagation", "record_encoding_sites"): "diagnostic receipt detail",
    ("branch-folding", "record_encoding_sites"): "diagnostic receipt detail",
})

RUNTIME: Mapping[str, Decision] = MappingProxyType({
    "QEMU_TCG_HELPER_SPECIALIZE": _inc(
        "default", f"{_RUN}: O4 selects LLVM helper variants when the linked catalog is "
        "available. --no-helper-spec selects the generic targets for capture and replay."),
    "QEMU_TCG_HELPER_SPECIALIZE_STATS": _exc(
        "diagnostic", f"{_OUT}: counts variant selections during translation, disabled during timing."),
    "QEMU_SC_IMMUTABLE_FIRMWARE": _inc(
        "default", f"{_RUN}: the workload may declare immutable guest code to omit redundant "
        "guest byte checks. Both arms of the helper specialization study use that contract."),
    "QEMU_SC_SEALED": _inc("required", f"{_RUN}: =1, the sealed whole-firmware tier (S1; "
                           "compute sealed against ordinary warm 1.0455x [1.0209, 1.0667])",
                           marginal="PROVEN_GAIN"),
    "QEMU_SC_TRUSTED": _inc("required", f"{_RUN}: =1, trusted record input, needed for "
                            "trusted v7 (S5)"),
    "icount off (no -icount)": _inc("required", f"{_RUN}: the trusted contract "
                                    "(trusted_icount_active refusal, S3)"),
    "QEMU in scopt/data/qemu_capabilities.json": _inc(
        "required", f"{_RUN}: counters revision 4 and member skip (aacca05); a1bdec6 rejects "
        "member flags (Q8, Q14)"),
    "artifact qemu_sha256 = launched QEMU": _inc(
        "required", f"{_RUN}: the v7 runtime_signature hashes the executable's identity, so "
        "a sealed run on another QEMU refuses the cache; the -O4 preflight requires "
        "--runtime-identity to be the capturing QEMU's"),
    "QEMU_SC_SEALED_SKIP_IRQ": _exc("unsafe", f"{_OUT}: changes the interrupt contract and "
                                    "disables trusted exit and T->T chaining (S6)"),
    "QEMU_SC_V7_EXPERIMENT": _exc(
        "superseded", f"{_OUT}: every token restores an older behaviour or ablates a measured "
        "default (Q2-Q12: linear-source-scan 1.822x slower, no-regions, disable-chaining); "
        "no-sealed-sc6 is also unsafe (Q9) and no-tree neutral (Q5)"),
    "QEMU_SC_*_STATS": _exc("diagnostic", f"{_OUT}: counters, off in timing (Q15)"),
    "QEMU_SC_PROFILE*": _exc("diagnostic", f"{_OUT}: qprof collection for training, off in "
                             "timing (Q15)"),
    "QEMU_SC_CAPTURE*": _exc("diagnostic", f"{_OUT}: capture instrumentation for the "
                             "prerequisite sealed capture, off at an O4 launch"),
    "QEMU_SC_RESTORE_*": _exc("unmeasured_low", f"{_OUT}: restore hints for exception "
                              "restore lookups; O4 artifacts ship no .restore-hints and sealed "
                              "runs were never timed with one"),
})

#: Reference passes O4 dropped under the removal rule, with evidence.
REMOVED: Mapping[str, str] = MappingProxyType({})


def all_decisions() -> list[Decision]:
    return [*PASSES.values(), *FIRMWARE_MODES.values(), *KNOBS.values(), *RUNTIME.values()]


def matches_o4_receipt(o4: Mapping[str, Any], runtime_mode: str) -> bool:
    """Match emulator publications, including receipts written before target naming."""
    if runtime_mode not in {"irq", "ordinary", "sealed"}:
        return False
    pipeline, recorded = o4.get("pipeline"), o4.get("runtime_mode")
    if pipeline == "O4-emu":
        return recorded == runtime_mode
    if pipeline == "O4-irq":
        return runtime_mode == "irq" and recorded in (None, "irq")
    if pipeline != "O4" or recorded not in (None, "sealed"):
        return False
    # Earlier icount-off receipts used the same pipeline and runtime_mode in both cases.
    sealed = o4.get("snapshot", {}).get("sealed", True)
    return runtime_mode == ("sealed" if sealed else "ordinary")
