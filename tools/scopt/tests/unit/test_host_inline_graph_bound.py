from types import SimpleNamespace

from scopt.manager import load_pipeline
from scopt.model.native import NativeFrameBody
from scopt.passes.host_inline_graph import HostInlineGraph


_LOOKUP_GRAPH_BYTES = 50_345
_NEXT_GRAPH_BYTES = 6_500
_BOUND = 32_768


def _graph_binding(total: int):
    root = 64
    return SimpleNamespace(callee=SimpleNamespace(
        code=b"r" * root, frame_chain=(NativeFrameBody(0x1000, b"c" * (total - root)),)))


def test_bound_excludes_the_lookup_graph_and_admits_the_next_largest():
    params = load_pipeline("sealed-whopr-7-bounded").passes[0].params
    policy = HostInlineGraph()
    reason, detail = policy._policy_refusal(_graph_binding(_LOOKUP_GRAPH_BYTES), params)
    assert reason == "helper_graph_size_policy"
    assert f"{_LOOKUP_GRAPH_BYTES} bytes" in detail and str(_BOUND) in detail
    assert policy._policy_refusal(_graph_binding(_NEXT_GRAPH_BYTES), params) is None
    unbounded = load_pipeline("sealed-whopr-7").passes[0].params
    assert policy._policy_refusal(_graph_binding(_LOOKUP_GRAPH_BYTES), unbounded) is None
    assert policy._policy_refusal(
        _graph_binding(_LOOKUP_GRAPH_BYTES),
        {**params, "trusted_max_source_graph_bytes": 65_536}) is None
