"""Emit a selected QEMU helper root, optionally folding immediate native leaves."""

from __future__ import annotations

from functools import lru_cache
from dataclasses import replace

from ..decode.x86 import sweep
from ..model.native import HelperCallLowering, NativeFrameBody
from .native_inline import NativeInlineError
from .fp_tail import SCALAR_HELPERS, scalar_tail_code


def selected_frame_chain(call, captured):
    """Reconstruct the exact selected source subset from authenticated ELF bodies."""
    from .native_helper_graph import _uses_scalar_tail

    root = NativeFrameBody(call.elf_address, call.callee_code)
    children = tuple(captured) if call.splice.fixed_point_budget else direct_children(root, tuple(captured))
    _, used, _ = lower_selected_root(root, children,
                                     call.target_abs, len(call.call_bytes),
                                     scalar_tail=call.symbol in SCALAR_HELPERS and _uses_scalar_tail(call.splice),
                                     fixed_point_budget=call.splice.fixed_point_budget,
                                     preserve_root_frame=call.splice.preserve_root_frame,
                                     caller_arguments=call.splice.caller_arguments, range_folding=call.splice.range_folding,
                                     fold_zero_leaf=call.splice.fold_zero_leaf)
    return used


@lru_cache(maxsize=256)
def direct_children(root: NativeFrameBody, captured: tuple[NativeFrameBody, ...]):
    # Only these bodies can enter the selected artifact. Deeper callees can
    # still execute via an admitted wrapper's call into the shared QEMU image.
    targets = {i.branch_target for i in sweep(root.code, root.address)
               if i.is_call or i.mnemonic == "jmp"}
    return tuple(c for c in captured if c.address in targets and c.address != root.address)


@lru_cache(maxsize=256)
def lower_selected_root(root: NativeFrameBody, children: tuple[NativeFrameBody, ...],
                        target_abs: int, call_size: int, *, scalar_tail: bool = False,
                        fixed_point_budget: int = 0, preserve_root_frame: bool = False,
                        caller_arguments: tuple[tuple[str, int], ...] = (), fold_zero_leaf: bool = False,
                        range_folding: bool = False):
    from .native_helper_graph import (_absolute_rip, _closed_fallthrough_code,
                                      _root_wrapper_fallthrough_code, _root_wrapper_plan)
    from .native_splice import _PADDING

    if fold_zero_leaf:
        from .zero_leaf import zero_leaf_recipe

        recipe = zero_leaf_recipe(root.code)
        if not fixed_point_budget or not recipe or not recipe[0] <= {r for r, v in caller_arguments if v == 0}:
            raise NativeInlineError("helper_argument_proof", "missing zero input for constant helper")
        code = _closed_fallthrough_code(call_size, replace(root, code=recipe[1]), {})
        if code is None or len(code) - call_size > fixed_point_budget:
            raise NativeInlineError("helper_growth_budget", "folded leaf exceeds the helper budget")
        return code, (), HelperCallLowering("fallthrough", 1, 0, 0, optimization_rounds=1,
                                             growth_bytes=max(0, len(code) - call_size), stop_reason="constant_leaf")

    if fixed_point_budget:
        from .helper_fixed_point import optimize_helpers

        try:
            result = optimize_helpers((root, *children), fixed_point_budget, caller_arguments,
                                      range_folding=range_folding)
        except NativeInlineError as error:
            if range_folding and error.reason == "helper_argument_cfg":
                from .helper_predicate import specialize_predicate_call

                partial = specialize_predicate_call(root, children, target_abs, call_size,
                                                    fixed_point_budget, caller_arguments)
                if partial is not None:
                    return partial
            raise
        # Reuse the same closed-body proof on the final freshly decoded graph.
        try:
            code, _, lowering = lower_selected_root(result.bodies[0],
                                                    () if result.stop_reason == "growth_budget" else result.bodies[1:],
                                                    target_abs, call_size, scalar_tail=scalar_tail, range_folding=range_folding)
        except NativeInlineError as error:
            if not preserve_root_frame or error.reason != "selected_root_unsupported":
                raise
            # Rendering preserves shared CALL targets separately from local
            # branch destinations. Emit the optimized root even when it grows
            # across an original callee address; never discard convergence.
            body = result.bodies[0]
            code, lowering = _preserve_frame(body, target_abs, call_size,
                                             shared_references=body.code != root.code)
        final_growth = max(0, len(code) - len(result.bodies[0].code))
        if result.growth_bytes + final_growth > fixed_point_budget:
            raise NativeInlineError("helper_growth_budget", "final lowering exceeds the cumulative growth budget")
        # Frame mode copies only this root. Optimizations of other captured
        # functions do not remove calls or branches from the emitted root.
        root_only = lowering.root_transfer == "selected-frame"
        inlined = result.root_inlined_calls if root_only else result.inlined_calls
        folded = result.root_folded_branches if root_only else result.folded_branches
        lowering = replace(lowering, optimization_rounds=result.rounds,
                           nested_calls_eliminated=lowering.nested_calls_eliminated + inlined,
                           folded_branches=folded, growth_bytes=result.growth_bytes + final_growth,
                           stop_reason=result.stop_reason)
        # Keep ORIGINAL authenticated bodies, never optimized bytes as evidence.
        return code, children, lowering

    calls = [i for i in sweep(root.code, root.address) if i.is_call]
    substitutions = {}
    used = []
    for child in direct_children(root, children):
        leaf = _closed_fallthrough_code(None, child, {}, allow_final_jump=range_folding)
        if leaf is not None:
            substitutions[child.address] = leaf
            used.append(child)
    code = _closed_fallthrough_code(call_size, root, substitutions, allow_final_jump=range_folding)
    if code is not None:
        return (code, tuple(used),
                HelperCallLowering("fallthrough", 1 + len(calls), len(calls), 0))

    wrapper = _root_wrapper_plan(root.address, root.code)
    if wrapper is not None and wrapper[0] == "tail" and wrapper[2] in substitutions:
        _, prep, target, _ = wrapper
        bias = target_abs - root.address
        prelude = b"".join(_absolute_rip(i, bias + i.rip_target)
                           if i.rip_target is not None else i.raw for i in prep)
        code = prelude + substitutions[target]
        code += _PADDING[(call_size - len(code)) % 8]
        return code, tuple(used), HelperCallLowering("tail-leaf-fallthrough", 2, 0, 0)

    if scalar_tail and wrapper is not None and wrapper[0] == "tail":
        _, prep, target, _ = wrapper
        child = next((c for c in children if c.address == target), None)
        if child is not None:
            emitted = scalar_tail_code(child, target_abs - root.address, prep, call_size)
            if emitted is not None:
                code, exits = emitted
                return code, (child,), HelperCallLowering("scalar-fp-fallthrough", 2, 0, 0, exits)

    # Retain an external tail target when it requires a shared implementation.
    code = _root_wrapper_fallthrough_code(root.address, target_abs, call_size, (root,))
    if code is not None:
        is_tail = _root_wrapper_plan(root.address, root.code)[0] == "tail"
        return code, (), HelperCallLowering("shared-wrapper", 1, 0, len(calls), int(is_tail))
    if preserve_root_frame:
        code, lowering = _preserve_frame(root, target_abs, call_size)
        return code, (), lowering
    raise NativeInlineError("selected_root_unsupported",
                            "root requires an observable return frame, open control flow, "
                            "or unsupported relocation")


def _preserve_frame(root: NativeFrameBody, target_abs: int, call_size: int, *,
                    shared_references: bool = False):
    """Copy a root CFG with the existing trusted graph return-stack contract.

    The root CALL becomes LEA/PUSH plus fallthrough into the copied prologue.
    Its arbitrary frame instructions, nested calls, tail exits and RETs are
    retained. Only this root is copied; shared callees remain external. This
    preserves the actual relocated continuation, not the numeric source PC.
    CET, asynchronous unwinding and live source-PC fault recovery remain
    excluded by the trusted graph contract.
    """
    from .native_helper_graph import _compile_graph

    code, lowering = _compile_graph(root.address, target_abs, call_size, (root,),
                                     shared_references=shared_references)
    return code, replace(lowering, root_transfer="selected-frame")
