"""HostSym machine state with translation-block events, environment and frame regions."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import ClassVar, Self

from hostsym.state import (ByteMem, State as MachineState, Term, binop, byte_of, cat, ins,
                           is_const, lo, mask, mentions, sx, unop, zx)

__all__ = ["Term", "ENV", "FRAME", "mask", "is_const", "lo", "zx", "sx", "ins", "binop", "unop",
           "byte_of", "cat", "ByteMem", "State", "Event", "mentions"]
ENV: tuple = ("ENV",)
FRAME: tuple = ("FRAME",)


@dataclass(frozen=True, slots=True)
class Event:
    """One observable event of a path.

    ``kind``: ``call`` | ``guest`` | ``host_store`` | ``exit``. ``data`` holds
    the non-env payload terms; ``env``/``frame`` are frozen memories (compared
    under the observation contract for ``cls``/``exit_kind``, and a call event's
    ``reads`` bytes in addition); ``pc`` is the host offset of the instruction
    (diagnostics only, never compared).
    """

    kind: str
    cls: str
    data: tuple
    env: ByteMem | None = None
    frame: ByteMem | None = None
    exit_kind: str | None = None
    pc: int = -1
    #: call events: the env bytes the helper may read (a byte predicate, compared at the
    #: event in addition to the bytes the observation contract makes observable there)
    reads: Callable[[int], bool] | None = None


@dataclass
class State(MachineState):
    """Path state for a translation block with fixed env and frame pointers."""

    env: ByteMem
    frame: ByteMem
    hver: int = 0
    events: list[Event] = field(default_factory=list)
    stub_writes: list[int] = field(default_factory=list)
    abs_refs: list[tuple[int, Term, str, Term | None]] = field(default_factory=list)
    assumes: list[tuple] = field(default_factory=list)
    protected_registers: ClassVar[frozenset[str]] = frozenset({"rbp", "rsp"})

    @classmethod
    def initial(cls, pre: Mapping[int, int] | None = None) -> Self:
        machine = MachineState.initial()
        machine.regs.update(rbp=ENV, rsp=FRAME)
        return cls(machine.regs, machine.flags, ByteMem("env", pre), ByteMem("frame"))

    def fork(self) -> Self:
        st = super().fork()
        st.env = self.env.copy()
        st.frame = self.frame.copy()
        st.events = self.events.copy()
        st.stub_writes = self.stub_writes.copy()
        st.abs_refs = self.abs_refs.copy()
        st.assumes = self.assumes.copy()
        return st

    @property
    def seq(self) -> int:
        return len(self.events)
