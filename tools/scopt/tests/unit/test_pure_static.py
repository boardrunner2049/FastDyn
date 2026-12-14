from dataclasses import replace
import json
from pathlib import Path

import pytest

from scopt.canon import sha256_id
from scopt.decode.search import CF_PCREL
from scopt.formats.sc_semantic import FEAT_MEMORY_SPECIALIZATION, FEAT_REWRITTEN, read_semantic_cache
from scopt.link import B3Plan, CF_USE_ICOUNT, lookup_tails
from scopt.multi_bl import chain_pure_static_public
from scopt.validate import package_b3
from tests.unit.test_multi_bl import GUEST, candidate, linked


@pytest.mark.parametrize("pc,guest,target", [
    (0x1000, "00 bf 01 f0 00 b8", 0x2006),  # nop; b.w 0x2006
    (0x13fc, "00 bf 01 31", 0x1400),        # nop; adds r1, #1
])
def test_publish_integer_exit_with_symbolic_entry_and_live_lr(tmp_path, pc, guest, target):
    # PC is the live entry plus the decoded displacement. Neither instruction sets LR.
    displacement = (target - pc).to_bytes(4, "little").hex()
    code = f"c6 45 fc 01 8b 45 3c 05 {displacement} 89 45 3c"
    u, b = candidate(code, pc=pc, guest=bytes.fromhex(guest), target=target,
                     cflags=CF_PCREL | CF_USE_ICOUNT)
    result = package_b3(b.source, B3Plan(force_semantic_table=True), tmp_path,
                        candidate_id=sha256_id(b"pure-static"), pure_static=b)
    assert result.status == "published" and result.link.pure_static_slots == 1
    assert result.chain_memory_bl is None and result.chain_multi_bl is None
    ad = Path(result.artifact_dir)
    rc = json.loads((ad / "compile-receipt.json").read_bytes())["chain_pure_static"]
    assert rc["reason"] == "proved_public_exits" and rc["affected"] == [u.uid]
    assert json.loads((ad / "cache.sc.scopt.json").read_bytes())["x_chain_pure_static"] == rc["stats"]
    features = read_semantic_cache(ad / "cache.sc").sc.header.reserved
    assert features & FEAT_REWRITTEN and not features & FEAT_MEMORY_SPECIALIZATION
    assert not (ad / "memory-specialization.json").exists()
    tail, = lookup_tails(u)
    assert result.link.units[0].body[:tail.off] == u.code[:tail.off]


@pytest.mark.parametrize("suffix", [
    "c7 45 3c 04 20 00 00",  # wrong architectural target
    "89 03",                 # unclassified external memory
    "88 45 40",              # dynamic Thumb state
])
def test_static_exit_refuses_unproved_prefix(suffix):
    _, b = candidate("c6 45 fc 01 c7 45 3c 06 20 00 00 " + suffix,
                     guest=bytes.fromhex("00 bf 01 f0 00 b8"))
    assert chain_pure_static_public(linked(b), b)["public_sites"] == 0


def test_static_exit_requires_single_source_page_and_no_pc_redirect():
    u, b = candidate(guest=bytes.fromhex("00 bf 01 f0 00 b8"))
    assert not chain_pure_static_public(linked(b), replace(b, pc_modifiers=frozenset({0x1002})))["affected"]
    two_pages = replace(u, key=replace(u.key, page_addr1=0x1400))
    src = replace(b.source, _units=(two_pages, b.source.units()[1]))
    ctx = replace(b, lookup=replace(b.lookup, source=src))
    assert not chain_pure_static_public(linked(ctx), ctx)["affected"]


def test_static_option_never_chains_linking_call():
    _, b = candidate(guest=GUEST)
    assert not chain_pure_static_public(linked(b), b)["affected"]
