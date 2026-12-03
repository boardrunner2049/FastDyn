"""Count only observed immediate calls with a valid published chain slot."""
from types import SimpleNamespace

from scopt.analysis.return_edges import CONDEXEC_SHIFT, THUMB_BIT
from scopt.decode.thumb_sem import decode_one, direct_call_target
from scopt.formats.sc_records import SC_CODE_OFFSET
from screen import original_call_slots


def test_original_call_slot_counts(tmp_path):
    insn = decode_one(bytes.fromhex('00f012f8'), 0x8001000)
    target = direct_call_target(insn)
    cache = tmp_path / 'cache.sc'
    with cache.open('wb') as stream:
        stream.seek(SC_CODE_OFFSET)
        stream.write(bytes.fromhex('e90300000090909090'))
    source = SimpleNamespace(pc=insn.vaddr, guest_size=4, cs_base=THUMB_BIT, tc_offset=0, tc_size=9,
                             jmp_insn_offset=(1, 0xffff), jmp_reset_offset=(8, 0xffff))
    public = {'caller': source, 'callee': SimpleNamespace(pc=target, cs_base=THUMB_BIT)}
    edge = dict(src='caller', dst='callee', phase=1, kind='chain0', flags=[], status='exact', count=7)
    profile = {'edges': [edge, dict(edge, kind='chain1'), dict(edge, flags=['interrupted']),
                         dict(edge, status='unknown'), dict(edge, kind='lookup_hit')]}
    key = (target, insn.vaddr + insn.size)

    def count(promoted=()):
        return original_call_slots(cache, public, profile, 1, lambda uid: insn, {key: 10}, promoted)

    assert count() == {key: {'caller': 7}}
    public['callee'].cs_base |= 4
    assert not original_call_slots(cache, public, profile, 1, lambda uid: insn, {key: 10}, (), clear_fp=True)
    assert count() == {key: {'caller': 7}}
    assert not count({'caller'})
    source.cs_base |= 1 << CONDEXEC_SHIFT
    assert not count()
    source.cs_base = THUMB_BIT
    source.jmp_reset_offset = (7, 0xffff)
    assert not count()
