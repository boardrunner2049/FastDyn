#include "heap_ledger.h"
static HeapProvider provider;
static void *owner;
bool heap_ledger_register(HeapProvider fn, void *opaque)
{
    if (!fn || provider) { return false; }
    provider = fn;
    owner = opaque;
    return true;
}
bool heap_ledger_visit(HeapIdentity *identity, HeapVisitor visit, void *opaque)
{
    return provider && provider(identity, visit, opaque, owner);
}
