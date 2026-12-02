// Emit one same-ABI helper variant from linked QEMU LLVM bitcode.
#include "llvm/ADT/SmallPtrSet.h"
#include "llvm/Bitcode/BitcodeWriter.h"
#include "llvm/IR/DebugInfo.h"
#include "llvm/IR/InlineAsm.h"
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/IntrinsicInst.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/Verifier.h"
#include "llvm/IRReader/IRReader.h"
#include "llvm/Passes/PassBuilder.h"
#include "llvm/Support/FileSystem.h"
#include "llvm/Support/SourceMgr.h"
#include "llvm/Transforms/Utils/Cloning.h"
#include <map>

using namespace llvm;

static int reject(const Twine &reason) {
  errs() << "specialize: " << reason << "\n";
  return 1;
}

// QEMU uses a host return address at some helper boundaries to recover guest
// state on faults. Moving such an observation across a call frame is unsafe.
static bool canInlineCallee(Function &callee) {
  if (callee.isDeclaration() || !callee.isDSOLocal() || callee.isWeakForLinker() ||
      callee.isVarArg() || callee.hasPersonalityFn() ||
      callee.hasFnAttribute(Attribute::NoInline) ||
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

int main(int argc, char **argv) {
  if (argc < 5)
    return reject("usage: specialize INPUT.bc OUTPUT.bc HELPER INDEX=VALUE ...");
  LLVMContext context;
  SMDiagnostic diagnostic;
  auto module = parseIRFile(argv[1], diagnostic, context);
  if (!module) {
    diagnostic.print(argv[0], errs());
    return 1;
  }
  StripDebugInfo(*module);
  Function *original = module->getFunction(argv[3]);
  if (!original || original->isDeclaration() || original->isWeakForLinker() ||
      original->hasLocalLinkage() || original->isVarArg() ||
      original->hasPersonalityFn() || original->hasFnAttribute(Attribute::Naked))
    return reject("expected a defined, strong, fixed-signature QEMU function");

  std::map<unsigned, uint64_t> bindings;
  for (int n = 4; n < argc; ++n) {
    auto [indexText, valueText] = StringRef(argv[n]).split('=');
    unsigned index;
    uint64_t value;
    if (indexText.getAsInteger(10, index) || index >= original->arg_size() ||
        valueText.getAsInteger(0, value) || !bindings.emplace(index, value).second)
      return reject(Twine("invalid or duplicate binding: ") + argv[n]);
    auto *type = dyn_cast<IntegerType>(original->getArg(index)->getType());
    if (!type || type->getBitWidth() > 64 ||
        (type->getBitWidth() < 64 && value >= (uint64_t(1) << type->getBitWidth())))
      return reject("binding must fit its scalar integer argument");
  }

  ValueToValueMapTy values;
  Function *variant = CloneFunction(original, values);
  // Taking the source function's address (or recursing with different
  // arguments) must keep the original general-purpose target.
  variant->replaceAllUsesWith(original);
  std::string symbol = "scopt_spec_" + original->getName().str();
  for (auto [index, value] : bindings) {
    Argument *arg = variant->getArg(index);
    arg->replaceAllUsesWith(ConstantInt::get(arg->getType(), value));
    symbol += "_a" + std::to_string(index) + "_i" +
              std::to_string(arg->getType()->getIntegerBitWidth()) + "_" +
              utohexstr(value, true);
  }
  if (module->getNamedValue(symbol))
    return reject("generated symbol already exists");
  variant->setName(symbol);
  variant->setLinkage(GlobalValue::ExternalLinkage);
  variant->setComdat(nullptr);

  // Expose one layer of direct callees when they receive an integer literal.
  // This lets facts cross a helper wrapper without cloning an entire emulator.
  SmallVector<CallBase *> calls;
  for (Instruction &inst : instructions(variant)) {
    auto *call = dyn_cast<CallBase>(&inst);
    if (!call || call->isMustTailCall() || call->isNoInline())
      continue;
    Function *callee = call->getCalledFunction();
    if (!callee || callee == original || !canInlineCallee(*callee))
      continue;
    if (llvm::any_of(call->args(), [](const Use &arg) { return isa<ConstantInt>(arg); }))
      calls.push_back(call);
  }
  for (CallBase *call : calls) {
    InlineFunctionInfo info;
    InlineFunction(*call, info);
  }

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
  if (auto error = builder.parsePassPipeline(simplify,
      "sroa,early-cse,instcombine,simplifycfg,instcombine,simplifycfg,adce"))
    return reject(toString(std::move(error)));
  simplify.run(*variant, functions);

  SmallPtrSet<const Value *, 32> seen;
  for (const Instruction &inst : instructions(variant))
    for (const Use &use : inst.operands())
      if (const Value *unsupported = unsupportedReference(use.get(), seen)) {
        if (const auto *global = dyn_cast<GlobalValue>(unsupported))
          return reject(Twine("variant needs a non-exportable reference: ") + global->getName());
        return reject("variant retains a block address or inline assembly");
      }
  if (variant->hasPersonalityFn() || variant->hasPrefixData() || variant->hasPrologueData())
    return reject("unsupported out-of-body function reference");

  ValueToValueMapTy exports;
  auto output = CloneModule(*module, exports, [&](const GlobalValue *g) {
    const auto *data = dyn_cast<GlobalVariable>(g);
    return g == variant || (data && seen.contains(g) && canCopyConstant(*data));
  });
  output->setModuleInlineAsm("");
  if (verifyModule(*output, &errs()))
    return reject("LLVM verifier rejected extracted variant");
  std::error_code error;
  raw_fd_ostream file(argv[2], error, sys::fs::OF_None);
  if (error)
    return reject(error.message());
  WriteBitcodeToFile(*output, file);
  file.close();
  if (file.has_error())
    return reject("failed writing output bitcode");
  outs() << symbol << '\n';
  return 0;
}
