"""Bind proved helper arguments to native implementations when SCOPT links a cache."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from io import BytesIO
import json
from pathlib import Path
import re

from elftools.elf.elffile import ELFFile

from ..analysis.helper_arguments import caller_argument_facts, recorded_call_entries
from ..model.cache_snapshot import CacheSnapshot
from ..decode.symbols import ElfImage
from ..helper_tail import TailTarget, captured_helper_elf, rebind_helper_slots
from .collect import ABI_REGS, arg_types, exact_selectors, mapped_vaddr, tb_context, unit_sites
from .link_catalog import SECTION
from . import M3_REBUILD


@dataclass
class OfflineHelpers:
    source: CacheSnapshot
    module: str
    masks: dict
    image: ElfImage
    variants: dict
    selected: dict | None
    contexts: Counter
    verifier: object | None = None


def prepare_offline_helpers(snapshot, qemu, *, proof_python=None):
    image, binary, module, masks, maps = captured_helper_elf(snapshot, qemu)
    section = ELFFile(BytesIO(binary)).get_section_by_name(SECTION)
    if section is None:
        raise ValueError("missing offline helper catalog in capture executable")
    catalog = json.loads(section.data().rstrip(b"\0"))
    if catalog["version"] != 1:
        raise ValueError("unsupported offline helper catalog")
    biases = {m.load_bias(module, image) for m in maps}
    if len(biases) != 1 or None in biases:
        raise ValueError("inconsistent helper mappings in capture")
    bias = biases.pop()
    variants = defaultdict(list)
    rows = list(catalog["variants"])
    if "selected_sites" not in catalog:
        # A training image can use other system registers but omit APSR.
        # Extend only helper families selected for this catalog. Older
        # executables without these passive entries retain their own catalog.
        helpers = {row["helper"] for row in rows}
        names = {row["symbol"] for row in rows}
        for helper, selector in (("helper_v7m_mrs", 0), ("helper_v7m_msr", 0x800)):
            name = f"scopt_spec_{helper}_a1_i32_{selector:x}"
            if helper in helpers and name not in names and image.symbol(name):
                rows.append({"helper": helper, "symbol": name, "constants": {"1": selector}})
    for row in rows:
        helper, name = row["helper"], row["symbol"]
        model = row.get("model_features", {})
        if model and model.get("admission") != "scopt_feature_guard_v1":
            raise ValueError(f"missing native feature guard on {name}")
        prefix = "scopt_spec_" + helper
        args = re.findall(r"_a([0-6])_i(32|64)_([0-9a-f]+)", name.removeprefix(prefix))
        model_only = (helper == M3_REBUILD and model.get("model") == "cortex-m3"
                      and name == prefix + "_model_cortex_m3")
        if not model_only and (not args or prefix + "".join(f"_a{i}_i{w}_{v}" for i, w, v in args) != name):
            raise ValueError(f"invalid helper variant {name}")
        constants = {i: int(v, 16) for i, _, v in args}
        if constants != row["constants"] or len(args) != len(constants):
            raise ValueError(f"invalid helper arguments for {name}")
        sym = image.symbol(name)
        if not sym or sym.type != "STT_FUNC" or not sym.size:
            raise ValueError(f"missing helper implementation {name}")
        address = bias + sym.value
        if not all(mapped_vaddr(m, address + off, module, image) == sym.value + off
                   for m in maps for off in (0, sym.size - 1)):
            raise ValueError(f"unmapped helper implementation {name}")
        bindings = [(int(i), int(w), constants[i]) for i, w, _ in args]
        variants[helper].append((bindings, TailTarget(helper, name, address)))
    for group in variants.values():
        group.sort(key=lambda entry: (-len(entry[0]), entry[1].destination))
    selected = None
    if "selected_sites" in catalog:
        selected = {}
        for site in catalog["selected_sites"]:
            key = tuple(site[k] for k in ("pc", "cs_base", "flags", "cflags", "ordinal"))
            if key in selected:
                raise ValueError("duplicate helper site")
            selected[key] = site["symbol"]
    contexts = Counter(tb_context(u) for u in snapshot.units()) if selected is not None else Counter()
    verifier = None
    if proof_python is not None:
        from ..formats.envlayout_v1 import find_envlayout
        from ..validate_sym.helper_rebinding import LeafCallVerifier

        layout = find_envlayout(snapshot.runtime["qemu_sha256"])
        if layout is None:
            raise ValueError("helper verification needs the matching CPU state layout")
        verifier = LeafCallVerifier(snapshot, qemu, proof_python, layout,
                                    capture=(image, binary, module, masks, maps))
    return OfflineHelpers(snapshot, Path(module).name, masks, image, variants, selected, contexts, verifier)


def specialize_helper_calls(link, bindings):
    def choose(unit):
        if not any(h.symbol in bindings.variants for h in unit.bindings.helpers):
            return {}
        context = tb_context(unit)
        selectors = {}
        if bindings.selected is not None:
            selectors, _ = exact_selectors(unit, context, bindings.contexts[context])
            if not selectors:
                return {}
        code_address = bindings.source.header.code_address
        base = code_address + unit.tc_offset
        captured = bindings.source.unit(unit.uid)
        capture_entries = (recorded_call_entries(captured, code_address + captured.tc_offset)
                           if captured.tc_offset != unit.tc_offset else ())
        rows = unit_sites(unit, base, bindings.module, bindings.masks, bindings.image,
                          False, None, Counter(), helper_model="cortex-m3" if M3_REBUILD in bindings.variants else None)
        targets = {}
        for row in rows:
            if row["reason"] is not None:
                continue
            off = row["call_off"]
            types = arg_types(row["tcg_typemask"])
            confirmed = None
            for args, target in bindings.variants.get(row["helper"], ()):
                if bindings.selected is not None and (off not in selectors or
                        bindings.selected.get((*context, selectors[off]["ordinal"])) != target.destination):
                    continue
                if all(i < len(types) and types[i] in ((2, 3) if width == 32 else (4, 5))
                       and row["constants"].get(str(i)) == value for i, width, value in args):
                    # Recheck the selected precondition from decoded operands.
                    # Model-only variants have no scalar caller precondition.
                    if args:
                        if confirmed is None:
                            confirmed = dict(caller_argument_facts(unit, off, code_address, extra_entries=capture_entries))
                        if any(ABI_REGS[i] not in confirmed or
                               confirmed[ABI_REGS[i]] & ((1 << width) - 1) != value
                               for i, width, value in args):
                            continue
                    targets[off] = target
                    break
        return targets

    return rebind_helper_slots(link, bindings, choose)
