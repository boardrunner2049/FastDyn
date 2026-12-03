// LLVM operations used by the Python helper specializer.
#include "llvm/ADT/SmallPtrSet.h"
#include "llvm/Bitcode/BitcodeWriter.h"
#include "llvm/IR/DebugInfo.h"
#include "llvm/IR/InlineAsm.h"
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/IntrinsicInst.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/ValueHandle.h"
#include "llvm/IR/Verifier.h"
#include "llvm/IRReader/IRReader.h"
#include "llvm/Passes/PassBuilder.h"
#include "llvm/Support/FileSystem.h"
#include "llvm/Support/SourceMgr.h"
#include "llvm/Transforms/Utils/Cloning.h"
#include <cstdint>
#include <memory>
#include <string>

using namespace llvm;

namespace {

// A session holds one input module and one same-ABI helper clone.
struct Session {
  LLVMContext context;
  std::unique_ptr<Module> module;
  Function *original = nullptr;
  Function *variant = nullptr;
  SmallVector<WeakVH> calls;
  std::string error;

  int reject(const Twine &reason) {
    error = reason.str();
    return 0;
  }
};

// QEMU uses a host return address at some helper boundaries to recover guest
// state on faults. Moving such an observation across a call frame is unsafe.
static bool hasSafeCalleeBody(Function &callee) {
  if (callee.isDeclaration() || !callee.isDSOLocal() || callee.isWeakForLinker() ||
      callee.isVarArg() || callee.hasPersonalityFn() ||
      callee.hasFnAttribute(Attribute::ReturnsTwice) || callee.hasFnAttribute(Attribute::Naked))
    return false;
  for (Instruction &inst : instructions(callee)) {
    auto *call = dyn_cast<CallBase>(&inst);
    if (!call)
      continue;
    if (call->isInlineAsm() || call->hasFnAttr(Attribute::ReturnsTwice) ||
        call->cannotDuplicate())
      return false;
    if (auto *intrinsic = dyn_cast<IntrinsicInst>(call)) {
      switch (intrinsic->getIntrinsicID()) {
      case Intrinsic::returnaddress:
      case Intrinsic::frameaddress:
      case Intrinsic::addressofreturnaddress:
      case Intrinsic::localescape:
      case Intrinsic::localrecover:
        return false;
      default:
        break;
      }
    }
  }
  return true;
}

// The output object must resolve surviving references against the original QEMU
// image. In particular, copying private QEMU state could change its identity.
static bool canCopyConstant(const GlobalVariable &global) {
  if (!global.hasLocalLinkage() || !global.hasGlobalUnnamedAddr() || !global.isConstant() ||
      !global.hasInitializer() || global.isThreadLocal() || global.isExternallyInitialized() ||
      global.hasSection() || global.hasComdat())
    return false;
  // Restrict this to address-insignificant literal data with no relocations.
  const Constant *data = global.getInitializer();
  return isa<ConstantDataSequential>(data) || isa<ConstantInt>(data) ||
         isa<ConstantFP>(data) || isa<ConstantAggregateZero>(data);
}

static const Value *unsupportedReference(const Value *value,
                                         SmallPtrSetImpl<const Value *> &seen) {
  if (!seen.insert(value).second)
    return nullptr;
  if (const auto *global = dyn_cast<GlobalVariable>(value))
    if (canCopyConstant(*global))
      return nullptr;
  if (const auto *global = dyn_cast<GlobalValue>(value))
    return ((!isa<Function>(global) && !isa<GlobalVariable>(global)) ||
            global->hasLocalLinkage() || global->hasAppendingLinkage()) ? global : nullptr;
  if (isa<BlockAddress>(value) || isa<InlineAsm>(value))
    return value;
  if (const auto *constant = dyn_cast<Constant>(value))
    for (const Use &use : constant->operands())
      if (const Value *unsupported = unsupportedReference(use.get(), seen))
        return unsupported;
  return nullptr;
}

// Keep the noinline boundary of the private comparison, including its cold
// assertion path. Its address cannot escape to another part of QEMU.
static bool isPrivateComparison(Function &fn) {
  if (fn.getName() != "float32_do_compare" || !fn.hasLocalLinkage() ||
      !fn.hasFnAttribute(Attribute::NoInline) || !fn.doesNotThrow() ||
      fn.hasAddressTaken() || fn.hasComdat() || fn.hasSection() ||
      fn.hasPrefixData() || fn.hasPrologueData() || !hasSafeCalleeBody(fn))
    return false;
  for (Instruction &inst : instructions(fn)) {
    if (auto *call = dyn_cast<CallBase>(&inst)) {
      Function *callee = call->getCalledFunction();
      if (!callee || (!callee->isIntrinsic() &&
          !(callee->getName() == "g_assertion_message_expr" && call->doesNotReturn())))
        return false;
    }
  }
  return true;
}

} // namespace

extern "C" {

void *hs_open(const char *input) {
  auto session = std::make_unique<Session>();
  SMDiagnostic diagnostic;
  session->module = parseIRFile(input, diagnostic, session->context);
  if (!session->module) {
    raw_string_ostream message(session->error);
    diagnostic.print(nullptr, message, false);
  } else {
    StripDebugInfo(*session->module);
  }
  return session.release();
}

void hs_close(void *handle) {
  delete static_cast<Session *>(handle);
}

const char *hs_error(void *handle) {
  return static_cast<Session *>(handle)->error.c_str();
}

int hs_clone(void *handle, const char *helper) {
  auto &session = *static_cast<Session *>(handle);
  Function *original = session.module->getFunction(helper);
  if (!original || original->isDeclaration() || original->isWeakForLinker() ||
      original->hasLocalLinkage() || original->isVarArg() ||
      original->hasPersonalityFn() || original->hasFnAttribute(Attribute::Naked))
    return session.reject("expected a defined, strong, fixed-signature QEMU function");

  ValueToValueMapTy values;
  session.original = original;
  session.variant = CloneFunction(original, values);
  // A recursive call or a use of the helper's address still targets the
  // general-purpose function, even when the bound arguments change.
  session.variant->replaceAllUsesWith(original);
  return 1;
}

int hs_arg_width(void *handle, unsigned index) {
  Function *variant = static_cast<Session *>(handle)->variant;
  if (index >= variant->arg_size())
    return -1;
  auto *type = dyn_cast<IntegerType>(variant->getArg(index)->getType());
  return type ? static_cast<int>(type->getBitWidth()) : 0;
}

void hs_bind(void *handle, unsigned index, uint64_t value) {
  Function *variant = static_cast<Session *>(handle)->variant;
  Argument *arg = variant->getArg(index);
  arg->replaceAllUsesWith(ConstantInt::get(arg->getType(), value));
}

int hs_name(void *handle, const char *symbol) {
  auto &session = *static_cast<Session *>(handle);
  if (session.module->getNamedValue(symbol))
    return session.reject("generated symbol already exists");
  session.variant->setName(symbol);
  session.variant->setLinkage(GlobalValue::ExternalLinkage);
  session.variant->setComdat(nullptr);
  return 1;
}

unsigned hs_find_calls(void *handle) {
  auto &session = *static_cast<Session *>(handle);
  session.calls.clear();
  for (Instruction &inst : instructions(session.variant)) {
    auto *call = dyn_cast<CallBase>(&inst);
    if (!call || call->isMustTailCall() || call->isNoInline())
      continue;
    Function *callee = call->getCalledFunction();
    if (callee && callee != session.original && !callee->hasFnAttribute(Attribute::NoInline) &&
        hasSafeCalleeBody(*callee))
      session.calls.push_back(call);
  }
  return session.calls.size();
}

int hs_call_has_integer(void *handle, unsigned index) {
  auto &calls = static_cast<Session *>(handle)->calls;
  auto *call = dyn_cast_or_null<CallBase>(calls[index]);
  return call && llvm::any_of(call->args(), [](const Use &arg) { return isa<ConstantInt>(arg); });
}

void hs_inline(void *handle, unsigned index) {
  auto &calls = static_cast<Session *>(handle)->calls;
  if (auto *call = dyn_cast_or_null<CallBase>(calls[index])) {
    InlineFunctionInfo info;
    InlineFunction(*call, info);
  }
}

int hs_simplify(void *handle, const char *passes) {
  auto &session = *static_cast<Session *>(handle);
  LoopAnalysisManager loops;
  FunctionAnalysisManager functions;
  CGSCCAnalysisManager sccs;
  ModuleAnalysisManager modules;
  PassBuilder builder;
  builder.registerLoopAnalyses(loops);
  builder.registerFunctionAnalyses(functions);
  builder.registerCGSCCAnalyses(sccs);
  builder.registerModuleAnalyses(modules);
  builder.crossRegisterProxies(loops, functions, sccs, modules);
  FunctionPassManager simplify;
  if (auto error = builder.parsePassPipeline(simplify, passes))
    return session.reject(toString(std::move(error)));
  simplify.run(*session.variant, functions);
  return 1;
}

int hs_export(void *handle, const char *path, bool softfloat) {
  auto &session = *static_cast<Session *>(handle);
  Function *variant = session.variant;
  SmallPtrSet<const Value *, 32> seen;
  SmallVector<Function *, 2> bodies{variant};
  Function *comparison = nullptr;
  if (softfloat) {
    for (Instruction &inst : instructions(variant)) {
      auto *call = dyn_cast<CallBase>(&inst);
      Function *fn = call ? call->getCalledFunction() : nullptr;
      if (fn && !comparison && isPrivateComparison(*fn)) {
        comparison = fn;
        bodies.push_back(fn);
      }
    }
  }
  for (Function *body : bodies) {
    for (const Instruction &inst : instructions(body)) {
      for (const Use &use : inst.operands()) {
        const auto *call = dyn_cast<CallBase>(&inst);
        if (comparison && use.get() == comparison && call &&
            &use == &call->getCalledOperandUse() && body == variant)
          continue;
        if (const Value *unsupported = unsupportedReference(use.get(), seen)) {
          if (const auto *global = dyn_cast<GlobalValue>(unsupported))
            return session.reject(Twine("variant needs a non-exportable reference: ") +
                                  global->getName());
          return session.reject("variant retains a block address or inline assembly");
        }
      }
    }
  }
  if (variant->hasPersonalityFn() || variant->hasPrefixData() || variant->hasPrologueData())
    return session.reject("unsupported out-of-body function reference");

  ValueToValueMapTy exports;
  auto output = CloneModule(*session.module, exports, [&](const GlobalValue *g) {
    const auto *data = dyn_cast<GlobalVariable>(g);
    return g == variant || g == comparison || (data && seen.contains(g) && canCopyConstant(*data));
  });
  output->setModuleInlineAsm("");
  std::string diagnostics;
  raw_string_ostream message(diagnostics);
  if (verifyModule(*output, &message)) {
    session.error = "LLVM verifier rejected extracted variant: " + diagnostics;
    return -1;
  }

  std::error_code error;
  raw_fd_ostream file(path, error, sys::fs::OF_None);
  if (error) {
    session.error = error.message();
    file.clear_error();
    return -1;
  }
  WriteBitcodeToFile(*output, file);
  file.close();
  if (file.has_error()) {
    session.error = "failed writing output bitcode: " + file.error().message();
    file.clear_error();
    return -1;
  }
  return 1;
}

} // extern "C"
