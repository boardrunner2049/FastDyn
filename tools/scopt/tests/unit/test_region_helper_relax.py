from dataclasses import replace

import pytest

from scopt.canon import sha256_id
from scopt.decode.x86 import decode_one
from scopt.formats.enums import SiteKind
from scopt.formats.sc_records import ScRecord
from scopt.helper_relax import relax_helper_calls
from scopt.link import FirmwareMemberLink, FirmwareRegionLink, relocate_unit
from scopt.region_helper_relax import relax_region_helper_calls
from tests.unit.test_helper_relax import fixture, link_for


def private_fixture(prefix=b"", *, base=None):
    u, _, binding = fixture(prefix, **({} if base is None else {"base": base}))
    header = binding.source.header
    link = link_for(u, header)
    tc = 0x8000
    private = relocate_unit(u, tc - (u.tc_offset - u.tb_offset))
    member = FirmwareMemberLink(u.uid, (), 0x7000, tc, u.tc_size, tc + u.tc_size,
                                len(u.search), bytes(header.tb_size), private.body[:u.tc_size],
                                u.search, u.content_hash, u.vaddrs[0], (), u)
    region = FirmwareRegionLink("region", "callsite", 0, (member,), (u.uid,),
                                member.tb_offset, member.search_offset + member.search_size)
    link.firmware_regions = (region,)
    return link, binding, u, member


def test_same_private_ra_and_target_and_unchanged_public():
    link, binding, unit, old = private_fixture()
    public_bytes = link.units[0].body
    assert not relax_helper_calls(link, binding)["public_sites"]
    outcome = relax_region_helper_calls(link, binding)
    assert outcome["private_sites"] == outcome["private_members"] == 1
    member = link.firmware_regions[0].members[0]
    site, = [s for s in unit.sites if s.kind == SiteKind.HELPER_CALL]
    addr = binding.source.header.code_address + member.tc_offset + site.insn_off
    oldcall = decode_one(old.code[site.insn_off:], addr)
    newcall = decode_one(member.code[site.insn_off:], addr)
    assert oldcall.end == newcall.end == addr + 6 and newcall.branch_target == site.value
    assert oldcall.raw.startswith(b"\xff\x15") and newcall.raw.startswith(b"\x67\xe8")
    assert replace(member, code=old.code) == old and link.units[0].body == public_bytes


@pytest.mark.parametrize("change", (
    "source_hash", "source_generation", "effective_guest", "pool", "code", "search",
    "descriptor", "edge", "loader_field", "loader_reset", "foreign_code", "foreign_read",
    "foreign_read_overlapping_pool",
))
def test_private_refusals(change):
    link, binding, source, member = private_fixture()
    region = link.firmware_regions[0]
    site = next(s for s in source.sites if s.kind == SiteKind.HELPER_CALL)
    offset = site.insn_off
    if change == "source_hash":
        member = replace(member, source_hash="stale")
    elif change == "source_generation":
        member = replace(member, effective_unit=replace(source, splice_applied=True))
    elif change == "effective_guest":
        member = replace(member, guest_vaddr=member.guest_vaddr + 2)
    elif change == "pool":
        code = bytearray(member.code)
        code[source.pool_start] ^= 1
        member = replace(member, code=bytes(code))
    elif change == "code":
        member = replace(member, code=b"\xcc" + member.code[1:])
    elif change == "search":
        member = replace(member, search=member.search + b"\0")
    elif change == "descriptor":
        member = replace(member, descriptor=b"\1" + member.descriptor[1:])
    elif change == "edge":
        member = replace(member, patched_edges=(("unknown", offset + 2, 0),))
    elif change in ("loader_field", "loader_reset"):
        public = link.units[0]
        record = ScRecord.from_bytes(public.record)
        field = "jmp_insn_offset" if change == "loader_field" else "jmp_reset_offset"
        record = record.replace(**{field: (offset + 2, 0xffff)})
        link.units = (replace(public, record=record.to_bytes(fix_checksum=True)),)
    else:
        public = link.units[0]
        start = ScRecord.from_bytes(public.record).tc_offset
        if change == "foreign_code":
            opcode = b"\xe9"
            target = member.tc_offset + offset + 1
        else:
            opcode = b"\x48\x8b\x05"
            target = member.tc_offset + (offset + 2 if change == "foreign_read"
                                         else source.pool_start - 3)
        displacement = target - (start + len(opcode) + 4)
        code = opcode + displacement.to_bytes(4, "little", signed=True)
        link.units = (replace(public, body=code + public.body[len(code):]),)
    link.firmware_regions = (replace(region, members=(member,)),)
    assert relax_region_helper_calls(link, binding)["private_sites"] == 0
    assert link.firmware_regions[0].members[0] == member


def test_far_private_entries_remain_pooled():
    link, binding, _, old = private_fixture(base=0x700000000000)
    assert relax_region_helper_calls(link, binding)["private_sites"] == 0
    assert link.firmware_regions[0].members[0] == old


@pytest.mark.parametrize("hash_source,expected", (("native", 1), ("forged", 0)))
def test_compiler_snapshot_generation_hash(hash_source, expected):
    link, binding, source, member = private_fixture()
    digest = sha256_id(source.record + source.code + source.search)
    materialized = replace(source, content_hash=digest if hash_source == "native" else "forged")
    member = replace(member, effective_unit=materialized, source_hash=materialized.content_hash)
    link.firmware_regions = (replace(link.firmware_regions[0], members=(member,)),)
    assert relax_region_helper_calls(link, binding)["private_sites"] == expected


@pytest.mark.parametrize("field", ("call", "pool"))
def test_private_absolute_reference_in_its_own_prefix(field):
    # MOVABS can expose bytes of the same private member even if its original
    # lookup does not use a RIP-relative load for that address.
    prefix = b"\x48\xb8" + bytes(8)
    _, binding, unit, member = private_fixture(prefix)
    site = next(s for s in unit.sites if s.kind == SiteKind.HELPER_CALL)
    offset = site.insn_off + 1 if field == "call" else unit.pool_start + 1
    target = binding.source.header.code_address + member.tc_offset + offset
    link, binding, _, member = private_fixture(b"\x48\xb8" + target.to_bytes(8, "little"))
    assert relax_region_helper_calls(link, binding)["private_sites"] == 0
    assert link.firmware_regions[0].members[0] == member


def test_instruction_looking_helper_address_stays_pool_data():
    # The matched release helper_ldul_mmu address starts with E0 03. Decoding
    # those literal bytes as LOOPNE would manufacture a target into the word.
    from scopt.region_helper_relax import _foreign_references

    link, binding, source, member = private_fixture()
    word = source.pool_start
    code = bytearray(member.code)
    code[word:word + 8] = bytes.fromhex("e003000000000000")
    member = replace(member, code=bytes(code))
    link.firmware_regions = (replace(link.firmware_regions[0], members=(member,)),)
    target = binding.source.header.code_address + member.tc_offset + word + 5
    assert target not in _foreign_references(link, binding)


def test_private_scalar_patch_composes_with_final_helper_relaxation():
    from scopt.link import firmware_patch_problem, rewrite_unit
    from scopt.model.firmware_region import FirmwareMemberPatch

    # An example of the redundant tracked-reg load in the scalar pass.
    prefix = bytes.fromhex("8b 5d 1c")
    link, binding, src, member = private_fixture(prefix)
    patch = FirmwareMemberPatch(0, prefix, bytes.fromhex("31 db 90"), "cp_xor_zero")
    assert firmware_patch_problem(src, patch) is None
    private = replace(member, effective_unit=rewrite_unit(src, (patch,)),
                      patches=(patch,), code=patch.new_bytes + member.code[len(prefix):])
    region, = link.firmware_regions
    link.firmware_regions = (replace(region, members=(private,)),)
    assert relax_region_helper_calls(link, binding)["private_sites"] == 1
    fused, = link.firmware_regions[0].members
    assert fused.code[:len(prefix)] == patch.new_bytes
    assert fused.patches == (patch,)
    assert link.units[0].body.startswith(prefix)

    link.firmware_regions = (replace(region, members=(replace(private, patches=()),)),)
    assert relax_region_helper_calls(link, binding)["private_sites"] == 0
