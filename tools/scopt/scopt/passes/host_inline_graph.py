"""Explicitly trusted, unbounded-depth QEMU helper-graph inlining."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from ..analysis.native_callees import NativeCallBinding
from ..model.native import InlineCall, NativeFragment, NativeFrameBody
from ..validate_sym.native_inline import NativeInlineError
from .host_inline import HostInlineSplice


class HostInlineGraph(HostInlineSplice):
    """Transplant every captured QEMU helper and its finite direct-call graph.

    The full-graph mode copies recursive SCCs once by source identity.
    Selected-root mode can instead alternate inlining and simplification under
    an explicit cumulative growth budget; that is a separate compiler fixed
    point, not merely graph discovery or an expansion-depth policy.
    """

    consider_cold = True
    max_sites_per_unit = None
    default_sites_per_unit = None

    def _binding_refusal(self, binding: NativeCallBinding) -> tuple[str, str] | None:
        call, callee = binding.call, binding.callee
        if callee.role != "qemu" or callee.abi != "sysv-amd64":
            return "unsupported_abi", "trusted graph policy requires the captured QEMU x86-64 image"
        return None

    def _uses_leaf_fragment(self, binding: NativeCallBinding) -> bool:
        return False

    def _policy_refusal(self, binding: NativeCallBinding,
                        params: Mapping[str, Any]) -> tuple[str, str] | None:
        if params.get("trusted_selected_root") and binding.call.call_class == "ldst_slow":
            return ("unsupported_recovery",
                    "memory slow helpers require the original fault-PC recovery mapping; "
                    "selected-root copies do not provide it")
        if params.get("trusted_root_wrapper_only", False):
            from ..validate_sym.native_helper_graph import root_wrapper_refusal

            if refusal := root_wrapper_refusal(binding.callee.elf_address,
                                                binding.callee.code):
                return refusal
        limit = params.get("trusted_max_source_graph_bytes", 0)
        if not limit:
            return None
        source_bytes = self._source_graph_bytes(binding, params)
        if source_bytes > limit:
            return ("helper_graph_size_policy",
                    f"captured source graph is {source_bytes} bytes; policy limit is {limit}")
        return None

    def _source_graph_bytes(self, binding: NativeCallBinding,
                            params: Mapping[str, Any]) -> int:
        if params.get("trusted_selected_root", False) and not params.get("trusted_inline_growth_budget", 0):
            from ..validate_sym.selected_helper import direct_children

            root = NativeFrameBody(binding.callee.elf_address, binding.callee.code)
            children = direct_children(root, tuple(binding.callee.frame_chain))
            return len(root.code) + sum(len(body.code) for body in children)
        if params.get("trusted_root_wrapper_only", False):
            return len(binding.callee.code)
        return super()._source_graph_bytes(binding, params)

    def _prepare_request(self, unit, request: InlineCall, code_address: int,
                         binding: NativeCallBinding, params,
                         growth_room: int | None) -> InlineCall:
        from ..splice_layout import prepare_splice_layout
        from ..validate_sym.native_helper_graph import prepare_helper_graph_splice

        callee = binding.callee
        graph = (NativeFrameBody(callee.elf_address, callee.code),)
        selected_root = params.get("trusted_selected_root", False)
        if selected_root and not params.get("trusted_inline_growth_budget", 0):
            from ..validate_sym.selected_helper import direct_children

            graph += direct_children(graph[0], tuple(callee.frame_chain))
        elif not params.get("trusted_root_wrapper_only", False):
            graph += tuple(callee.frame_chain)
        request = replace(request, fragment=NativeFragment(b"", (), ()),
                          tcg_typemask=callee.tcg_typemask)
        switch_source = callee if params.get("trusted_helper_switches") else None
        body = prepare_helper_graph_splice(unit, request, code_address, graph,
                                           selected_root=selected_root, switch_source=switch_source,
                                           switch_call_frame=params.get("trusted_switch_call_frame", False),
                                           switch_direct_return=params.get("trusted_switch_direct_return", False),
                                           trim_return_clears=params.get("trusted_trim_return_clears", False),
                                           scalar_tail=params.get("inline_scalar_fp_paths", False),
                                           fixed_point_budget=params.get("trusted_inline_growth_budget", 0),
                                           preserve_root_frame=params.get("trusted_preserve_root_frame", False),
                                           fold_zero_leaf=params.get("fold_zero_leaf", False),
                                           specialize_arguments=params.get("trusted_caller_arguments", False))
        if (params.get("hot_loop_only") and not params.get("include_hot_shared_wrappers")
                and body.call_lowering.root_transfer == "shared-wrapper"):
            raise NativeInlineError("shared_wrapper_retains_call",
                                    "selected hot wrapper still calls the shared QEMU body")
        return prepare_splice_layout(unit, replace(request, splice=body), code_address)
