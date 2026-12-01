"""Compatibility imports for ObjectSan allocator descriptions."""
from __future__ import annotations

try:
    from _fastdyn_virtual_utils.allocators import AllocationAPI, AllocatorModel, MODELS, select_models
except ModuleNotFoundError:
    from virtuals.utils.allocators import AllocationAPI, AllocatorModel, MODELS, select_models
