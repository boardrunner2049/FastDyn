"""Streaming analysis fingerprints retain the original canonical byte identity."""
from __future__ import annotations

import enum
import hashlib
import json
from dataclasses import dataclass
from types import MappingProxyType

import pytest

from scopt.analysis.store import _enc, _EncodingMemo, value_digest
from scopt.model.native import NativeFrameBody


def legacy_digest(value):
    encoded = json.dumps(_enc(value), sort_keys=True, separators=(',', ':'),
                         ensure_ascii=False).encode('utf-8')
    return 'sha256:' + hashlib.sha256(encoded).hexdigest()


class Choice(enum.Enum):
    FIRST = 'first'


class Flag(enum.IntEnum):
    FIRST = 1


@dataclass(frozen=True)
class Record:
    data: object


@dataclass(frozen=True, slots=True)
class SlottedRecord:
    data: object


@pytest.mark.parametrize('value', [
    None, True, 1, -10**100, 0.0, -0.0, float('inf'), float('nan'),
    'é😀\x00\n"', b'\xff\x00', bytearray(b'a'), memoryview(b'xyz'),
    Choice.FIRST, Flag.FIRST, {1: ('a', True), '1': None},
    {'b': frozenset({1, 2}), 'a': {3, 4}}, MappingProxyType({'x': b'\x00'}),
    Record(('a', b'b')), SlottedRecord((1, 2)), Record([1, 2]),
])
def test_digest_matches_legacy_canonical_bytes(value):
    assert value_digest(value) == legacy_digest(value)


def test_repeated_native_graphs_share_normalization_without_changing_identity():
    graph = tuple(NativeFrameBody(0x1000 + i * 128, bytes([i]) * 128) for i in range(16))
    value = [('site', i, graph) for i in range(100)]
    assert value_digest(value) == legacy_digest(value)
    memo = _EncodingMemo()
    first = memo.encode(graph)
    assert memo.encode(graph) is first
    assert value_digest([graph, graph]) == value_digest([graph, tuple(list(graph))])


def test_mutations_between_invocations_are_observed():
    value = Record([1, 2])
    before = value_digest([value, value])
    value.data.append(3)
    assert value_digest([value, value]) == legacy_digest([value, value]) != before


def test_mutable_alias_is_revisited_after_custom_digest_changes_it():
    record = Record([1])

    class Mutator:
        def content_digest(self):
            record.data.append(2)
            return 'mutation'

    value = [record, Mutator(), record]
    expected = legacy_digest(value)
    record.data[:] = [1]
    assert value_digest(value) == expected


def test_custom_descriptor_is_not_evaluated_by_memo_classification():
    class CounterDescriptor:
        reads = 0

        def __get__(self, obj, owner):
            if obj is None:
                return self
            self.reads += 1
            return self.reads

    @dataclass(frozen=True)
    class Dynamic:
        field: int

    descriptor = CounterDescriptor()
    Dynamic.field = descriptor
    obj = Dynamic(0)
    # Use a data descriptor so the instance field cannot shadow it.
    CounterDescriptor.__set__ = lambda self, obj, value: None
    expected = legacy_digest([obj, obj])
    assert descriptor.reads == 2
    descriptor.reads = 0
    assert value_digest([obj, obj]) == expected
    assert descriptor.reads == 2


def test_missing_field_getattr_is_not_evaluated_by_memo_classification():
    @dataclass(frozen=True)
    class Dynamic:
        field: int

        def __getattr__(self, name):
            if name == 'field':
                reads.append(name)
                return len(reads)
            raise AttributeError(name)

    reads = []
    obj = Dynamic(0)
    object.__delattr__(obj, 'field')
    expected = legacy_digest([obj, obj])
    assert len(reads) == 2
    reads.clear()
    assert value_digest([obj, obj]) == expected
    assert len(reads) == 2


def test_custom_content_digest_keeps_each_evaluation():
    class Dynamic:
        def content_digest(self):
            calls.append(1)
            return len(calls)

    obj, calls = Dynamic(), []
    expected = legacy_digest([obj, obj])
    assert len(calls) == 2
    calls.clear()
    assert value_digest([obj, obj]) == expected
    assert len(calls) == 2


def test_chunked_groups_keep_canonical_separators_and_escapes(monkeypatch):
    from scopt.analysis import store

    monkeypatch.setattr(store, "_HASH_CHUNK_BYTES", 40)
    value = [[], {}, [False, True], '\n"\t', '🛰' * 50, [1, [2, 3]] * 70]
    assert value_digest(value) == legacy_digest(value)
