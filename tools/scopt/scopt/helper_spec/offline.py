"""Bind proved helper arguments to native implementations when SCOPT links a cache."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from io import BytesIO
import json
from pathlib import Path
import re

from elftools.elf.elffile import ELFFile

from ..model.cache_snapshot import CacheSnapshot
from ..decode.symbols import ElfImage
from ..helper_tail import TailTarget, captured_helper_elf, rebind_helper_slots
from .collect import arg_types, exact_selectors, mapped_vaddr, tb_context, unit_sites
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


def prepare_offline_helpers(snapshot, qemu):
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
    for row in catalog["variants"]:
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
    return OfflineHelpers(snapshot, Path(module).name, masks, image, variants, selected, contexts)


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
        base = bindings.source.header.code_address + unit.tc_offset
        rows = unit_sites(unit, base, bindings.module, bindings.masks, bindings.image,
                          False, None, Counter(), helper_model="cortex-m3" if M3_REBUILD in bindings.variants else None)
        targets = {}
        for row in rows:
            if row["reason"] is not None:
                continue
            off = row["call_off"]
            types = arg_types(row["tcg_typemask"])
            for args, target in bindings.variants.get(row["helper"], ()):
                if bindings.selected is not None and (off not in selectors or
                        bindings.selected.get((*context, selectors[off]["ordinal"])) != target.destination):
                    continue
                if all(i < len(types) and types[i] in ((2, 3) if width == 32 else (4, 5))
                       and row["constants"].get(str(i)) == value for i, width, value in args):
                    targets[off] = target
                    break
        return targets

    return rebind_helper_slots(link, bindings, choose)
