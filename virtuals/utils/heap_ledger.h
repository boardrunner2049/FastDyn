/* Shared view of an allocator-owned ledger, never a second allocation registry. */
#ifndef FASTDYN_HEAP_LEDGER_H
#define FASTDYN_HEAP_LEDGER_H
#include <stdbool.h>
#include <stdint.h>
typedef struct {
    uint64_t id, base, size, caller_pc, entry_pc, operation, span_base, span_size;
} HeapObject;
typedef struct {
    uint8_t instance[16];
    uint64_t generation, operation, allocations, frees, live_bytes, granule;
} HeapIdentity;
typedef bool (*HeapVisitor)(const HeapObject *, void *);
typedef bool (*HeapProvider)(HeapIdentity *, HeapVisitor, void *, void *);
bool heap_ledger_register(HeapProvider, void *);
bool heap_ledger_visit(HeapIdentity *, HeapVisitor, void *);
#endif
