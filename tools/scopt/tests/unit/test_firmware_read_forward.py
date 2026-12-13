"""Only an existing read hit may carry the TLB addend into the next read."""

from dataclasses import replace
from struct import pack, unpack_from
from types import SimpleNamespace

from scopt.analysis.firmware_read_forward import read_routes
from scopt.formats.enums import Encoding, ExitKind, SiteKind
from scopt.model.firmware_region import (
    FirmwareRegionEdge,
    FirmwareRegionMember,
    FirmwareRegionPlan,
)
from scopt.model.unit import Ldst, Site

BASE = 0x10000000


class Layout:
    def classify(self, offset, width):
        name = {
            (-4, 1): "neg.can_do_io",
            (0x1C, 4): "regs[7]",
            (0xC, 4): "regs[3]",
            (0x210, 4): "CF",
            (0x214, 4): "VF",
            (0x218, 4): "NF",
            (0x21C, 4): "ZF",
        }.get((offset, width))
        return SimpleNamespace(exact=True, name=name) if name else None


def make_unit(uid, init, addr, end_addr, load, signed):
    # A captured x86 read of [guest R7+6] with a single conditional branch
    # to its out-of-line helper. This uses the actual TCG instruction forms.
    code = bytearray(15) + bytearray.fromhex(
        init + addr + "48c1ef0523bdf0feffff4803bdf8feffff" + end_addr + "81e600fcffff3b370f85"
    )
    miss = len(code)
    code += bytes(4) + bytes.fromhex("488b7f18" + load)
    raddr = len(code)
    sites = []
    if signed:
        code += bytes.fromhex(
            "895d0c899d18020000899d1c020000c7851002000001000000"
            "c7851402000000000000c645fc0185db0f8c1a0000006690"
        )
        fall = len(code)
        code += b"\xe9" + bytes(23)
        taken = len(code)
        code += b"\xe9" + bytes(35)
        sites.append(Site(fall - 6, fall - 8, 4, Encoding.REL32, SiteKind.LABEL_JCC, 0, BASE + taken, 0, 26))
    else:
        code += bytes.fromhex("c7851002000000000000") + (
            bytes.fromhex("41d1e4") if "44" in init else bytes.fromhex("d1e3")
        )
    end = len(code)
    code[miss : miss + 4] = pack("<i", end - miss - 4)
    memop = 0x5091 if signed else 0x5011
    code += (
        bytes.fromhex("8bf3488bfdba")
        + pack("<I", memop)
        + bytes.fromhex("488d0d")
        + pack("<i", raddr - end - 17)
    )
    code += bytes.fromhex("ff15000000000fbfd8e9")
    ret = len(code)
    code += pack("<i", raddr - ret - 4)
    sites.append(
        Site(ret, ret - 1, 4, Encoding.REL32, SiteKind.LDST_RET_JMP, 0, BASE + raddr, 0, raddr - ret - 4)
    )
    op = Ldst((miss, None), end, len(code), raddr, memop, 0, True)
    return SimpleNamespace(
        uid=uid,
        code=bytes(code),
        ldst=[op],
        tc_size=len(code),
        insn0_start=15,
        sites=sites,
        insns=[SimpleNamespace(host_start=15, host_end=end)],
        body_end=end,
        meta_status="ok",
        native_fragments=(),
        splice_applied=False,
        stub_start=None,
        tc_offset=0,
    )


def fixture():
    src = make_unit("src", "8b5d1c83c306", "488bfb", "8d7301", "0fbf1c3b", True)
    a = make_unit("a", "8b5d1c448d6306", "498bfc", "418d742401", "450fb7243c", False)
    b = make_unit("b", "8b5d1c83c306", "488bfb", "8d7301", "0fb71c3b", False)
    members = tuple(FirmwareRegionMember(u.uid, "", None, (), "callee") for u in (src, a, b))
    edges = tuple(FirmwareRegionEdge(0, name, "branch", j, 0x1234) for j, name in [(1, "fall"), (2, "taken")])
    plan = FirmwareRegionPlan(None, members, edges, 0, trusted=True, trusted_entry_offset=15)
    exits = [
        SimpleNamespace(id=n, kind=ExitKind.GOTO_TB, insn=0, insn_offset=off)
        for n, off in [("fall", 116), ("taken", 140)]
    ]
    units = {u.uid: u for u in (src, a, b)}

    def routes():
        return read_routes(plan, units, lambda _: exits, Layout(), BASE)

    return units, routes


def destination(code, field):
    return field + 4 + unpack_from("<i", code, field)[0]


def test_success_and_slow_paths_preserve_each_captured_access():
    units, routes = fixture()
    route = routes()[0]
    src = units["src"]
    code = bytearray(src.code)
    offsets = [0, -500, 2000]
    route.emit(code, 0, offsets)
    assert len(code) == src.tc_size + route.size
    fall = src.tc_size
    taken = destination(code, route.condition + 2)
    assert (
        route.condition
        + 8
        + int.from_bytes(code[route.condition + 7 : route.condition + 8], "little", signed=True)
        == fall
    )
    for at, hop in [(fall, route.fall), (taken, route.taken)]:
        assert code[at : at + len(hop.init)] == hop.init
        assert destination(code, at + len(hop.init) + 1) == offsets[hop.member] + hop.load
    cold = destination(code, route.slow_jump + 1)
    assert code[cold : cold + len(route.state)] == src.code[src.ldst[0].raddr_off : route.condition]
    assert destination(code, cold + len(route.state) + 2) == route.taken.slot - 1
    assert destination(code, len(code) - 4) == route.fall.slot - 1
    # The earlier RAM load, original helper, restore address and slots remain in place.
    assert code[: src.ldst[0].raddr_off] == src.code[: src.ldst[0].raddr_off]
    assert (
        code[src.ldst[0].slow_start : route.slow_jump] == src.code[src.ldst[0].slow_start : route.slow_jump]
    )
    assert all(
        code[hop.slot - 1 : hop.slot + 4] == src.code[hop.slot - 1 : hop.slot + 4]
        for hop in [route.fall, route.taken]
    )


def test_mismatched_address_or_observation_keeps_full_lookup():
    units, routes = fixture()
    a = units["a"]
    orig = a.code
    for off, value in [(17, 12), (21, 7), (42, 2), (0x3E, 0x90), (a.ldst[0].raddr_off + 10, 0x90)]:
        bad = bytearray(orig)
        bad[off] = value
        a.code = bytes(bad)
        assert routes() == {}
    a.code = orig
    a.ldst = [replace(a.ldst[0], oi=0x5001)]
    assert routes() == {}
    units, routes = fixture()
    src = units["src"]
    bad = bytearray(src.code)
    bad[src.ldst[0].slow_start + 23] = 0x90
    src.code = bytes(bad)
    assert routes() == {}


def test_incomplete_capture_or_invalid_slow_extent_keeps_full_lookup():
    units, routes = fixture()
    src = units["src"]
    access = src.ldst[0]
    src.ldst = [replace(access, slow_end=src.tc_size + 1)]
    assert routes() == {}
    src.ldst = [access]
    src.code = src.code[:40]
    assert routes() == {}


def test_packaged_read_pipeline_runs_full_o4_preflight():
    from scopt.commands.optimize import is_o4_pipeline
    from scopt.manager import PIPELINES_DIR, load_pipeline

    base, reads = (load_pipeline(PIPELINES_DIR / f"{name}.toml")
                   for name in ("O4-r7", "O4-private-reads"))
    assert is_o4_pipeline(reads)
    frozen = load_pipeline(PIPELINES_DIR / "O4-r8.toml")
    assert (frozen.passes, frozen.fixed_point, frozen.allowed_capabilities) == (
        reads.passes, reads.fixed_point, reads.allowed_capabilities)
    assert reads.allowed_capabilities == base.allowed_capabilities
    for before, after in zip(base.passes, reads.passes, strict=True):
        change = {"private_read_forwarding": True} if before.name == "firmware-inline" else {}
        assert after == replace(before, params={**before.params, **change})
