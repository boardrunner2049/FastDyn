"""Globally plan ordinary edge specializations and emit serial partitions."""

from __future__ import annotations

import json
from collections import deque
from dataclasses import asdict, dataclass, replace

from ..analysis.api import ScopeRef
from ..analysis.global_values import EnvTransfer, FlowArc, bind_effect_input, field_bits, solve_program
from ..analysis.hconst import FACT_FIELDS, fact_field_names
from ..analysis.store import value_digest
from .base import Outcome, PassResult
from .specialize_returns import (PlannedSpecialization, SpecializeReturns,
                                 emit_specialization, growth_budget)


@dataclass(frozen=True, slots=True)
class Partition:
    index: int
    entries: tuple[PlannedSpecialization, ...]


@dataclass(frozen=True, slots=True)
class GlobalPlan:
    snapshot_id: str
    generation: int
    program_id: str
    summary_ids: tuple[tuple[str, str], ...]
    coverage_mode: str
    coverage_id: str | None
    growth_budget: int | None
    partitions: tuple[Partition, ...]

    @property
    def decision_id(self) -> str:
        """Content identity of global decisions independent of partition count."""
        decisions = tuple(sorted((row for p in self.partitions for row in p.entries),
                                 key=lambda r: (r.source, r.slot, r.dest)))
        return value_digest((self.snapshot_id, self.generation, self.program_id,
                             self.summary_ids, self.coverage_mode, self.coverage_id,
                             self.growth_budget, decisions))


def partition_plan(entries: tuple[PlannedSpecialization, ...], count: int) -> tuple[Partition, ...]:
    """Assign all edits for a predecessor to a single worker."""
    owner = {source: i % count for i, source in enumerate(sorted({e.source for e in entries}))}
    groups: list[list[PlannedSpecialization]] = [[] for _ in range(count)]
    for entry in entries:
        groups[owner[entry.source]].append(entry)
    return tuple(Partition(i, tuple(group)) for i, group in enumerate(groups))


class SpecializeEdges(SpecializeReturns):
    """Use independently certified predecessor-local facts on off-page static exits."""

    exit_class = "static"
    exit_stat = "static_exits"
    no_exit_reason = "no_static_exit"
    descriptor = replace(
        SpecializeReturns.descriptor, name="specialize-edges",
        requires=SpecializeReturns.descriptor.requires + (("program", 1), ("local-summary", 1),
                                                          ("obs-contract", 1), ("linked-entry-values", 1),
                                                          ("hlive", 1)),
        params_schema={**SpecializeReturns.descriptor.params_schema, "partitions": int,
                       "max_preserving_hops": int, "coverage_mode": str, "coverage_evidence": str},
    )

    def _select_target(self, row, candidate, unit):
        # Profiles can identify a profitable member of the target set. They
        # cannot override the capture's static PC or the candidate's full key.
        return row.static_dest == candidate.vaddr and candidate.vaddr in unit.vaddrs

    def run(self, view, ctx, edits):
        self.chain_comparisons = []
        self.context_comparisons = []
        count = ctx.params.get("partitions", 1)
        if not 1 <= count <= 64:
            return PassResult(Outcome.FAILED, "invalid_params", "partitions must be in [1, 64]")
        from ..formats.translation_coverage import CoverageError, select_coverage

        mode = ctx.params.get("coverage_mode", "auto")
        if mode not in ("partial", "complete", "auto"):
            return PassResult(Outcome.FAILED, "invalid_params", "invalid coverage mode")
        try:
            self.coverage = select_coverage(view.working_set.base, mode,
                                            ctx.params.get("coverage_evidence") or None)
        except CoverageError as error:
            return PassResult(Outcome.FAILED, "coverage_error", str(error))
        if ctx.b3 is not None:
            bind_effect_input(ctx.store, ctx.b3.layout)
        return super().run(view, ctx, edits)

    def _choose_context(self, options, ctx):
        if len(options) == 1 or not {"constant-propagation", "branch-folding"}.intersection(ctx.following_passes):
            return super()._choose_context(options, ctx)
        direct, guarded = options
        plain = _value_guard_work(direct, ctx.following_passes, ctx)
        checked = _value_guard_work(guarded, ctx.following_passes, ctx)
        # A mismatch takes the public successor, so only the one-slot clone
        # realizes its folds on every arrival. Only the two-slot clone pays
        # the value test. Keep the direct option if resources later tighten.
        direct_work = plain.fold_work
        guarded_work = checked.fold_work - checked.target_hits
        prefer_direct = direct_work >= guarded_work
        self.context_comparisons.append({
            "source": direct["row"].uid, "exit": direct["row"].exit_id, "target": direct["cu"].uid,
            "one_slot": asdict(plain), "two_slots": asdict(checked),
            "one_slot_work_saved": direct_work, "two_slot_net_work_saved": guarded_work,
            "preferred": "one_slot" if prefer_direct else "two_slots"})
        if prefer_direct:
            return direct
        if direct_work > 0:
            return {**guarded, "one_slot_alternative": direct}
        return guarded

    def _compare_alternatives(self, plans, view, ctx, refused):
        from ..guard import COMPACT_GUARD
        from .chain_returns import general_slots

        following = ctx.following_passes
        alternatives = [(kind, following[name]) for kind, name in (("return", "chain-returns"),
                        ("static", "chain-static")) if name in following]
        if not plans or not alternatives:
            return plans, {}
        ordinary = {}

        def remember(slot):
            key = slot.exit_id, slot.target_vaddr, slot.key_C
            ordinary.setdefault(slot.uid, {})[key] = slot.guard_template_id

        for kind, params in alternatives:
            general_slots(view, ctx, None, kind, params=params, observe=remember)
        kept = []
        compared = rejected = displaced = 0
        for choice in plans:
            row, dest = choice["row"], choice["cu"]
            key = row.exit_id, choice["c"].vaddr, dest.key
            same_source = ordinary.get(row.uid, {})
            if same_source.get(key) == COMPACT_GUARD:
                if choice.get("general_slot") is None:
                    choice = {**choice, "compact": True}
                elif "one_slot_alternative" in choice:
                    choice = {**choice, "one_slot_alternative": {**choice["one_slot_alternative"], "compact": True}}
            paired = choice.get("general_slot") is not None
            # The current linker cannot grow an outgoing stub in a variant
            # source. A value pair also consumes both slots of its predecessor.
            source_conflict = paired and bool(same_source.keys() - {key})
            if source_conflict and dest.uid not in ordinary and key in same_source and "one_slot_alternative" in choice:
                kept.append(choice["one_slot_alternative"])
                self.chain_comparisons.append({"source": row.uid, "exit": row.exit_id, "target": dest.uid,
                                               "reason": "keep_one_slot", "prefer_general": False})
                displaced += 1
                continue
            if dest.uid in ordinary or source_conflict:
                self.chain_comparisons.append({
                    "source": row.uid, "exit": row.exit_id, "target": dest.uid, "prefer_general": True,
                    "reason": "destination_has_chain" if dest.uid in ordinary else "source_slots_claimed"})
                refused["not_profitable"] += 1
                displaced += 1
                rejected += 1
                continue
            if paired and key in same_source:
                compared += 1
                estimate = _value_guard_work(choice, following, ctx)
                self.chain_comparisons.append({"source": row.uid, "exit": row.exit_id, "target": dest.uid,
                                               **asdict(estimate), "prefer_general": not estimate.improves})
                if not estimate.improves:
                    refused["not_profitable"] += 1
                    rejected += 1
                    continue
            kept.append(choice)
        return kept, {"ordinary_chains_compared": compared + displaced,
                      "ordinary_chains_preferred": rejected, "chain_conflicts_avoided": displaced}

    def _emit(self, kept, view, ctx, edits):
        selection = self.coverage
        scope = ScopeRef("snapshot", ctx.snapshot_id)
        program_result = ctx.analysis("program", scope)
        observation_result = ctx.analysis("obs-contract", scope)
        program = program_result.value
        summary_results = {}
        for unit in program.units:
            ctx.budget()
            summary_results[unit.uid] = ctx.analysis("local-summary", ScopeRef("unit", unit.uid))
        covered = frozenset(selection.covered_units) if selection.mode == "complete" else frozenset()
        roots = frozenset(selection.roots)
        reachable = program.reachable(roots, covered)
        # Every general entry is public in partial mode. Key checks alone do
        # not admit an environment value into any general entry.
        unit_ids = {u.uid: u for u in program.units}
        entries = []
        refusals = []
        chosen_sources = set()
        chosen_dests = set()
        for choice in kept:
            spec = PlannedSpecialization.from_choice(choice)
            if (unit_ids[spec.source].content_hash != spec.source_hash
                    or unit_ids[spec.dest].content_hash != spec.dest_hash
                    or spec.dest in chosen_sources or spec.source in chosen_dests
                    or spec.source in view.b3.unit_code or spec.dest in view.b3.unit_code):
                refusals.append((spec.source, spec.exit_id, "changed_or_composed_unit"))
                continue
            entries.append(spec)
            chosen_sources.add(spec.source)
            chosen_dests.add(spec.dest)
        # _emit runs after the existing shared budget fit. Mutate the local
        # selected list to ensure counters describe only emitted proposals.
        emitted = {(e.source, e.exit_id, e.dest) for e in entries}
        kept[:] = [r for r in kept if (r["row"].uid, r["row"].exit_id, r["cu"].uid) in emitted]
        plan = GlobalPlan(
            ctx.snapshot_id, view.generation, program_result.result_hash,
            tuple((uid, result.result_hash) for uid, result in sorted(summary_results.items()))
            + (("observation-contract", observation_result.result_hash),),
            selection.mode, selection.coverage_id, growth_budget(ctx.params, ctx.b3, ctx.b3.units()),
            partition_plan(tuple(entries), ctx.params.get("partitions", 1)),
        )
        layout = ctx.b3.layout
        private = []
        for entry in entries:
            facts = {}
            for fact in entry.facts:
                off = layout.offset(fact_field_names(fact.field))
                facts.update((off + i, b) for i, b in enumerate(fact.value.to_bytes(4, "little")))
            context_id = f"private:{entry.source}:{entry.slot}:{entry.dest}"
            private.append(FlowArc(entry.source, context_id,
                                   EnvTransfer(frozenset(), tuple(sorted(facts.items())))))
        values = solve_program(program, {uid: result.value for uid, result in summary_results.items()},
                               covered=covered, roots=roots, private=tuple(private))
        private_ids = {arc.target for arc in private}
        dep = (f"global-plan:{plan.decision_id}",)
        for partition in plan.partitions:
            for entry in partition.entries:
                ctx.budget()
                emit_specialization(entry, ctx.b3.offsets, edits, dep)
        info = asdict(plan)
        info["decision_id"] = plan.decision_id
        info["coverage_reason"] = selection.reason
        info["complete_unreachable"] = sorted(covered - reachable)
        info["unknown_exits"] = sum(e.dynamic for e in program.edges)
        info["global_value_entries"] = {uid: value for uid, value in values.entries
                                        if value and uid not in private_ids}
        info["private_entry_values"] = {uid: value for uid, value in values.entries
                                        if value and uid in private_ids}
        field_offsets = {f: layout.offset(fact_field_names(f)) for f in FACT_FIELDS
                         if layout.has_field(fact_field_names(f))}
        partial_bits = []
        for uid, byte_bits in values.known_bits:
            if not byte_bits:
                continue
            for field, off in field_offsets.items():
                bits = field_bits(byte_bits, off, 4)
                if 0 < bits.mask < 0xFFFFFFFF:
                    partial_bits.append({"entry": uid, "field": field, "known_mask": hex(bits.mask),
                                         "known_ones": hex(bits.value),
                                         "unsigned_bounds": bits.unsigned_bounds,
                                         "signed_bounds": bits.signed_bounds})
        info["advisory_entry_bits"] = partial_bits
        info["private_edge_contexts"] = len(entries)
        info["guarded_value_contexts"] = sum(any(f.source == "guard" for f in e.facts) for e in entries)
        info["private_context_comparisons"] = self.context_comparisons
        info["ordinary_chain_comparisons"] = self.chain_comparisons
        info["guarded_origins"] = [
            {"predecessor": d["row"].uid, "exit": d["row"].exit_id, "target": d["cu"].uid,
             **d["srow"]["x_guarded_origin"]}
            for d in kept if any(f["source"] == "guard" for f in d["facts"])
        ]
        info["value_budget_exhausted"] = values.exhausted
        info["refusals"] = refusals
        info["effect_tables"] = sorted({r.value.effect_id for r in summary_results.values()
                                        if r.value.effect_id is not None})
        return json.dumps(info, sort_keys=True)


@dataclass(frozen=True, slots=True)
class GuardWorkEstimate:
    estimated_private_entries: int
    target_hits: int
    incremental_load_folds: int
    incremental_branch_folds: int
    estimated_completed_private_entries: int
    minimum_path_load_folds: int
    minimum_path_branch_folds: int

    @property
    def fold_work(self):
        return self.estimated_completed_private_entries * max(self.minimum_path_load_folds, self.minimum_path_branch_folds)

    @property
    def improves(self):
        return self.fold_work > self.target_hits


def _minimum_path_folds(cfg, decided, folds):
    """Minimum executed folds on a completed atomic host path, including loops.

    Only a certified branch decision prunes a successor. A taken edge can
    still land on the fall-through instruction. Zero/one edge weights let us
    find the cheapest path without enumerating branch combinations.
    """
    if not folds or not cfg.ok or not cfg.n:
        return 0
    start_cost = int(cfg.entry in folds)
    distance = {cfg.entry: start_cost}
    queue = deque([(cfg.entry, start_cost)])
    while queue:
        i, cost = queue.popleft()
        if distance[i] != cost:
            continue
        if i in cfg.exits:
            if cfg.exits[i] != "exit_tb:3":
                return cost
            continue
        for j in cfg.branch_successors(i, decided.get(i)):
            next_cost = cost + int(j in folds)
            if j not in distance or next_cost < distance[j]:
                distance[j] = next_cost
                if j in folds:
                    queue.append((j, next_cost))
                else:
                    queue.appendleft((j, next_cost))
    return 0


def _completed_private_entries(profile, uid, entries):
    """An interrupted visit may have belonged to this private context."""
    if profile is None:
        return 0
    counts = [profile.count(uid, "steady", field) for field in ("aborted", "longjmp")]
    if any(not c.exact for c in counts):
        return 0
    return max(0, entries - sum(c.value for c in counts))


def _value_guard_work(choice, following, ctx):
    """Estimate incremental loads and branches against a chain to the same PC.

    One value load and one conditional run on every key match. Only matching
    values reach the private successor. Price only lowerable work on the
    cheapest feasible complete paths, subject to downstream pass caps.
    """
    from .branch_folding import fold_jcc
    from .constant_propagation import constant_rewrite

    unit, specialized = choice["cu"], choice["hconst"]
    scope = ScopeRef("unit", unit.uid)
    general = ctx.analysis("hconst", scope).value
    host = ctx.b3.hostops(unit.uid)
    cfg = ctx.b3.hcfg(unit.uid)
    loads, branches = set(), set()
    if "constant-propagation" in following:
        live = ctx.analysis("hlive", scope).value
        params = following["constant-propagation"]
        available = params.get("max_patches", 64)
        fold_consumers = params.get("fold_immediate_consumers", False)
        for i, fold in sorted(specialized.foldable.items()):
            if available <= 0:
                break
            _, value, reg = fold
            if constant_rewrite(unit, unit.code, host, cfg, live, i, reg, value,
                                fold_consumers=fold_consumers) is not None:
                available -= 1
                if fold != general.foldable.get(i):
                    loads.add(i)
    if "branch-folding" in following:
        available = following["branch-folding"].get("max_patches", 64)
        for i, taken in sorted(specialized.decided.items()):
            if available <= 0:
                break
            op = host.ops[i]
            if fold_jcc(unit.code[op.off:op.end], taken) is not None:
                available -= 1
                if taken != general.decided.get(i):
                    branches.add(i)
    return GuardWorkEstimate(choice["weight"], choice["c"].count, len(loads), len(branches),
                             _completed_private_entries(ctx.profile("steady"), unit.uid, choice["weight"]),
                             _minimum_path_folds(cfg, specialized.decided, loads),
                             _minimum_path_folds(cfg, specialized.decided, branches))


PASSES = (SpecializeEdges,)
