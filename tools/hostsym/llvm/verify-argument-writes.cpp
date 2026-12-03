// SPDX-License-Identifier: GPL-2.0-or-later
// Verify a write footprint in a closed, inlined LLVM function on normal return.
#include "llvm/ADT/SmallPtrSet.h"
#include "llvm/IR/InlineAsm.h"
#include "llvm/Analysis/ValueTracking.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/IntrinsicInst.h"
#include "llvm/IR/Module.h"
#include "llvm/IRReader/IRReader.h"
#include "llvm/Support/SourceMgr.h"
#include "llvm/Support/raw_ostream.h"
#include "llvm/IR/Verifier.h"
#include "llvm/Passes/PassBuilder.h"
#include "llvm/TargetParser/Triple.h"

using namespace llvm;

struct Counts {
    unsigned stack = 0;
    unsigned argument = 0;
};

// Every possible destination must lie inside a real stack allocation or
// inside the requested prefix of the selected argument. Include the width
// of the store, and refuse pointer recurrences or unknown offsets.
static bool bounded(Value *ptr, int64_t offset, uint64_t width, Argument *arg,
                    uint64_t limit, const DataLayout &dl, SmallPtrSetImpl<Value *> &path,
                    bool &touchesArgument) {
    if (!path.insert(ptr).second)
        return false;
    auto visit = [&](Value *next, int64_t at) {
        return bounded(next, at, width, arg, limit, dl, path, touchesArgument);
    };
    auto fits = [&](uint64_t size) {
        return offset >= 0 && width <= size && static_cast<uint64_t>(offset) <= size - width;
    };
    bool ok = false;
    if (ptr == arg) {
        touchesArgument = true;
        ok = fits(limit);
    } else if (auto *local = dyn_cast<AllocaInst>(ptr)) {
        auto size = local->getAllocationSize(dl);
        ok = local->isStaticAlloca() && size && !size->isScalable() && fits(size->getFixedValue());
    } else if (auto *gep = dyn_cast<GEPOperator>(ptr)) {
        APInt displacement(dl.getIndexSizeInBits(gep->getPointerAddressSpace()), 0);
        if (gep->isInBounds() && gep->accumulateConstantOffset(dl, displacement) &&
            displacement.isSignedIntN(64)) {
            int64_t next;
            if (!__builtin_add_overflow(offset, displacement.getSExtValue(), &next))
                ok = visit(gep->getPointerOperand(), next);
        }
    } else if (auto *select = dyn_cast<SelectInst>(ptr)) {
        ok = visit(select->getTrueValue(), offset) && visit(select->getFalseValue(), offset);
    } else if (auto *phi = dyn_cast<PHINode>(ptr)) {
        ok = phi->getNumIncomingValues() > 0;
        for (Value *v : phi->incoming_values())
            ok = ok && visit(v, offset);
    } else if (auto *cast = dyn_cast<BitCastInst>(ptr)) {
        ok = visit(cast->getOperand(0), offset);
    }
    path.erase(ptr);
    return ok;
}

// These AT&T arithmetic forms have only integer operands. The optional
// memory source of divq is read-only. Neither form can write through a pointer.
static bool registerArithmetic(CallInst &call, InlineAsm &assembly) {
    if (Triple(call.getModule()->getTargetTriple()).getArch() != Triple::x86_64 ||
        assembly.getDialect() != InlineAsm::AD_ATT || assembly.hasSideEffects() ||
        assembly.canThrow() || assembly.isAlignStack() || call.arg_size() != 3)
        return false;
    auto integer = [&](unsigned arg, unsigned width) {
        return call.getArgOperand(arg)->getType()->isIntegerTy(width);
    };
    const StringRef op = assembly.getAsmString(), constraints = assembly.getConstraintString();
    if (op == "shrd ${2:b}, $1, $0" &&
        constraints == "=r,r,{cx}i,0,~{dirflag},~{fpsr},~{flags}")
        return call.getType()->isIntegerTy(64) && integer(0, 64) && integer(1, 32) && integer(2, 64);
    auto *pair = dyn_cast<StructType>(call.getType());
    return op == "divq $4" && constraints == "={ax},={dx},0,1,rm,~{dirflag},~{fpsr},~{flags}" &&
           pair && pair->getNumElements() == 2 && pair->getElementType(0)->isIntegerTy(64) &&
           pair->getElementType(1)->isIntegerTy(64) && integer(0, 64) && integer(1, 64) && integer(2, 64);
}

// The copy used for analysis can inline local callees without trusting their
// memory attributes. Remaining ordinary calls must end their path.
static bool inlineLocals(Module &module) {
    for (Function &fn : module) {
        if (!fn.isDeclaration() && fn.hasLocalLinkage() && !fn.hasFnAttribute(Attribute::OptimizeNone)) {
            fn.removeFnAttr(Attribute::NoInline);
            fn.addFnAttr(Attribute::AlwaysInline);
        }
    }
    PassBuilder builder;
    LoopAnalysisManager loops;
    FunctionAnalysisManager functions;
    CGSCCAnalysisManager scc;
    ModuleAnalysisManager modules;
    builder.registerModuleAnalyses(modules);
    builder.registerCGSCCAnalyses(scc);
    builder.registerFunctionAnalyses(functions);
    builder.registerLoopAnalyses(loops);
    builder.crossRegisterProxies(loops, functions, scc, modules);
    ModulePassManager pipeline;
    if (auto err = builder.parsePassPipeline(pipeline,
            "always-inline,globaldce,function(sroa,early-cse,instcombine,simplifycfg)")) {
        logAllUnhandledErrors(std::move(err), errs());
        return false;
    }
    pipeline.run(module, modules);
    return true;
}

static bool check(Instruction &insn, Argument *arg, uint64_t extent,
                  const DataLayout &dl, Counts &counts) {
    if (auto *store = dyn_cast<StoreInst>(&insn)) {
        TypeSize size = dl.getTypeStoreSize(store->getValueOperand()->getType());
        SmallPtrSet<Value *, 16> path;
        bool touches = false;
        if (!store->isSimple() || size.isScalable() ||
            !bounded(store->getPointerOperand(), 0, size.getFixedValue(), arg, extent, dl, path, touches))
            return false;
        ++(touches ? counts.argument : counts.stack);
        return true;
    }
    if (auto *call = dyn_cast<CallBase>(&insn)) {
        Function *callee = call->getCalledFunction();
        auto *ordinary = dyn_cast<CallInst>(call);
        if (!ordinary || call->hasOperandBundles())
            return false;
        if (auto *assembly = dyn_cast<InlineAsm>(call->getCalledOperand()))
            return registerArithmetic(*ordinary, *assembly);
        if (!callee)
            return false;
        if (callee->isIntrinsic()) {
            if (auto *life = dyn_cast<LifetimeIntrinsic>(call)) {
                // Lifetime annotations apply to private scratch, never CPU state.
                return isa<AllocaInst>(getUnderlyingObject(life->getArgOperand(1)));
            }
            switch (callee->getIntrinsicID()) {
            case Intrinsic::umin:
            case Intrinsic::ctlz:
            case Intrinsic::fabs:
            case Intrinsic::uadd_with_overflow:
            case Intrinsic::usub_with_overflow:
                return true;
            default:
                return false;
            }
        }
        // An assertion that exits the process has no returning successor.
        return (call->doesNotReturn() || callee->doesNotReturn()) &&
               isa_and_nonnull<UnreachableInst>(call->getNextNonDebugInstruction());
    }
    if (auto *load = dyn_cast<LoadInst>(&insn))
        return load->isSimple();
    return !insn.mayWriteToMemory() && !insn.isEHPad();
}

int main(int argc, char **argv) {
    unsigned index;
    uint64_t extent;
    if (argc < 5 || StringRef(argv[2]).getAsInteger(10, index) ||
        StringRef(argv[3]).getAsInteger(10, extent) || extent == 0) {
        errs() << "usage: verify-argument-writes FILE ARG_INDEX BYTES FUNCTION...\n";
        return 2;
    }
    LLVMContext context;
    SMDiagnostic diagnostic;
    auto module = parseIRFile(argv[1], diagnostic, context);
    if (!module) {
        diagnostic.print(argv[0], errs());
        return 2;
    }
    if (verifyModule(*module, &errs()) || module->getDataLayoutStr().empty() || !inlineLocals(*module))
        return 2;
    for (int i = 4; i < argc; ++i) {
        Function *fn = module->getFunction(argv[i]);
        if (!fn || fn->isDeclaration() || index >= fn->arg_size() ||
            !fn->getArg(index)->getType()->isPointerTy()) {
            errs() << "missing function body or pointer argument in " << argv[i] << "\n";
            return 1;
        }
        Counts counts;
        for (auto &block : *fn) {
            for (auto &insn : block) {
                if (!check(insn, fn->getArg(index), extent, module->getDataLayout(), counts)) {
                    errs() << fn->getName() << " has an unverified effect: " << insn << "\n";
                    return 1;
                }
            }
        }
        outs() << fn->getName() << " argument stores=" << counts.argument
               << " stack stores=" << counts.stack << "\n";
    }
}
