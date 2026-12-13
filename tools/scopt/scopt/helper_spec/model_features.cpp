// Prepare one configured QEMU translation unit for a private ARM hflags clone.
#include "llvm/ADT/SmallPtrSet.h"
#include "llvm/ADT/SmallVector.h"
#include "llvm/Bitcode/BitcodeWriter.h"
#include "llvm/IR/Constants.h"
#include "llvm/IR/Function.h"
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/IntrinsicInst.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/Verifier.h"
#include "llvm/IRReader/IRReader.h"
#include "llvm/Support/FileSystem.h"
#include "llvm/Support/SourceMgr.h"
#include "llvm/Support/raw_ostream.h"

using namespace llvm;

static int fail(StringRef why) {
  errs() << "model specialization: " << why << "\n";
  return 1;
}

// LLVM may inline these frames at O3. An observation of the host return
// address would then identify a different guest instruction during recovery.
static int audit(const Module &module) {
  for (const GlobalVariable &global : module.globals()) {
    if (!global.isDeclaration() &&
        (!global.isConstant() || !global.hasGlobalUnnamedAddr() ||
         global.getInitializer()->needsRelocation()))
      return fail("the rebuild requires private state or address-significant data");
  }
  for (const Function &f : module) {
    if (f.isDeclaration())
      continue;
    if (f.hasPersonalityFn() || f.hasAddressTaken() || f.hasFnAttribute(Attribute::Naked) ||
        f.hasFnAttribute(Attribute::ReturnsTwice))
      return fail("the rebuild contains a non-clonable call frame");
    for (const Instruction &i : instructions(f)) {
      const auto *call = dyn_cast<CallBase>(&i);
      if (!call)
        continue;
      if (!call->getCalledFunction() || call->hasFnAttr(Attribute::ReturnsTwice) ||
          call->isInlineAsm() || call->cannotDuplicate())
        return fail("unreviewed call boundary in the rebuild");
      switch (call->getCalledFunction()->getIntrinsicID()) {
      case Intrinsic::returnaddress:
      case Intrinsic::frameaddress:
      case Intrinsic::addressofreturnaddress:
      case Intrinsic::localescape:
      case Intrinsic::localrecover:
        return fail("the rebuild observes its host call frame");
      default:
        break;
      }
    }
  }
  return 0;
}

// Check paths from root to target on the selected graph. Every function that
// observes the bound model must receive the admitted CPU as its first argument.
static bool forwardsEnv(Function &root, Function &target) {
  SmallPtrSet<Function *, 32> reachable;
  SmallVector<Function *, 16> work;
  reachable.insert(&root);
  work.push_back(&root);
  while (!work.empty()) {
    for (Instruction &i : instructions(work.pop_back_val())) {
      auto *call = dyn_cast<CallBase>(&i);
      Function *callee = call ? call->getCalledFunction() : nullptr;
      if (callee && !callee->isDeclaration() && reachable.insert(callee).second)
        work.push_back(callee);
    }
  }
  if (!reachable.contains(&target))
    return true;
  SmallPtrSet<Function *, 32> checked;
  checked.insert(&target);
  work.push_back(&target);
  while (!work.empty()) {
    Function *callee = work.pop_back_val();
    for (User *user : callee->users()) {
      auto *call = dyn_cast<CallBase>(user);
      if (!call || !reachable.contains(call->getFunction()))
        continue;
      Function *caller = call->getFunction();
      if (call->getCalledFunction() != callee || call->arg_empty() ||
          caller->arg_empty() || call->getArgOperand(0) != caller->getArg(0))
        return false;
      if (checked.insert(caller).second)
        work.push_back(caller);
    }
  }
  return true;
}

static int modelFeature(Module &module, uint64_t offset, uint64_t mask, bool fold) {
  Function *feature = module.getFunction("arm_feature");
  if (!feature || !feature->hasLocalLinkage() || feature->arg_size() != 2 ||
      !feature->getArg(0)->getType()->isPointerTy() ||
      !feature->getArg(1)->getType()->isIntegerTy(32))
    return fail("missing local arm_feature(env, feature) definition");

  const DataLayout &layout = module.getDataLayout();
  LoadInst *field = nullptr;
  for (BasicBlock &block : *feature) {
    for (Instruction &instruction : block) {
      auto *load = dyn_cast<LoadInst>(&instruction);
      if (!load)
        continue;
      auto *gep = dyn_cast<GetElementPtrInst>(load->getPointerOperand());
      auto *record = gep ? dyn_cast<StructType>(gep->getSourceElementType()) : nullptr;
      APInt displacement(layout.getIndexSizeInBits(0), 0);
      if (field || !load->isSimple() || !load->getType()->isIntegerTy(64) ||
          !record || !record->hasName() || record->getName() != "struct.CPUArchState" ||
          gep->getPointerOperand() != feature->getArg(0) ||
          !gep->accumulateConstantOffset(layout, displacement) ||
          displacement.getZExtValue() != offset)
        return fail("arm_feature must read only the configured env->features field");
      field = load;
    }
  }
  if (!field)
    return fail("arm_feature field load not found");
  if (fold) {
    field->replaceAllUsesWith(ConstantInt::get(field->getType(), mask));
    field->eraseFromParent();
  }
  return 0;
}

int main(int argc, char **argv) {
  if (argc < 3)
    return fail("expected a model transform or audit and an input module");
  StringRef kind(argv[1]);
  bool getter = kind == "getter-live" || kind == "getter-model";
  bool auditOnly = kind == "audit" || kind == "audit-callees";
  bool m32 = kind == "hflags-m32";
  bool secure = kind == "hflags-secure" || m32;
  bool hflags = kind == "hflags" || secure;
  bool runtime = kind == "debug" || kind == "v7m" || kind == "nvic";
  uint64_t offset = 0, mask = 0;
  if (argc != (auditOnly ? 3 : 6))
    return fail("incorrect number of model transform arguments");
  if (!auditOnly && ((!hflags && kind != "helper" && !getter && !runtime) ||
      StringRef(argv[4]).getAsInteger(0, offset) ||
      StringRef(argv[5]).getAsInteger(0, mask)))
    return fail("invalid translation unit or feature layout");

  LLVMContext context;
  SMDiagnostic diagnostic;
  auto module = parseIRFile(argv[2], diagnostic, context);
  if (!module) {
    diagnostic.print(argv[0], errs());
    return 1;
  }
  if (kind == "audit")
    return audit(*module);
  if (kind == "audit-callees") {
    Function *root = module->getFunction("scopt_model_rebuild_hflags");
    if (!root || root->isDeclaration())
      return fail("missing bound model entry");
    for (StringRef name : {"access_secure_reg", "arm_singlestep_active"}) {
      Function *callee = module->getFunction(name);
      if (callee && !callee->isDeclaration() && !forwardsEnv(*root, *callee))
        return fail("model callee reads a different CPU");
    }
    return 0;
  }

  // An NVIC can read its owning CPU through a different object. Import its
  // ordinary reads verbatim, also retaining every MMU policy input.
  if (kind != "v7m" && kind != "nvic" &&
      modelFeature(*module, offset, mask, kind != "getter-live"))
    return 1;
  // Keep the original data identities and the native public callees outside
  // the reviewed rebuild graph. The linker drops unreferenced private code.
  for (GlobalVariable &global : module->globals()) {
    if (!global.isDeclaration() && !global.hasLocalLinkage()) {
      global.setInitializer(nullptr);
      global.setLinkage(GlobalValue::ExternalLinkage);
      global.setComdat(nullptr);
    }
  }
  bool rebuild = false, mmu = false, fp = false;
  Function *selected = nullptr;
  for (Function &f : *module) {
    if (f.hasLocalLinkage() || f.isDeclaration())
      continue;
    StringRef name = f.getName();
    if (hflags && name == (m32 ? "helper_rebuild_hflags_m32_newel" : "arm_rebuild_hflags")) {
      if (f.arg_size() != 1 || !f.getArg(0)->getType()->isPointerTy() ||
          !f.getReturnType()->isVoidTy() || f.isWeakForLinker() ||
          f.getCallingConv() != CallingConv::C || f.isVarArg())
        return fail("unexpected rebuild signature or linkage");
      f.setName("scopt_model_rebuild_hflags");
      rebuild = true;
    } else if ((kind == "debug" && name == "arm_singlestep_active") ||
               (kind == "v7m" && name == "arm_v7m_mmu_idx_for_secstate") ||
               (kind == "nvic" && name == "armv7m_nvic_neg_prio_requested") ||
               (secure && name == "access_secure_reg")) {
      bool securityArgument = kind == "v7m" || kind == "nvic";
      if (f.isWeakForLinker() || f.getCallingConv() != CallingConv::C || f.isVarArg() ||
          f.arg_size() != (securityArgument ? 2u : 1u) ||
          !f.getArg(0)->getType()->isPointerTy() ||
          (securityArgument && !f.getArg(1)->getType()->isIntegerTy(1)) ||
          !f.getReturnType()->isIntegerTy(kind == "v7m" ? 32 : 1))
        return fail("unexpected model callee ABI or linkage");
      selected = &f;
    } else if (getter && name == "arm_get_tb_cpu_state") {
      if (f.arg_size() != 2)
        return fail("unexpected ARM TB state getter arguments");
      auto *result = dyn_cast_or_null<StructType>(f.getParamStructRetType(0));
      if (!f.getReturnType()->isVoidTy() ||
          !f.getArg(1)->getType()->isPointerTy() || f.isWeakForLinker() ||
          f.getCallingConv() != CallingConv::C || !result ||
          !result->hasName() || result->getName() != "struct.TCGTBCPUState" ||
          result->getNumElements() != 4 || result->isPacked() ||
          !result->getElementType(0)->isIntegerTy(64) ||
          !result->getElementType(1)->isIntegerTy(32) ||
          !result->getElementType(2)->isIntegerTy(32) ||
          !result->getElementType(3)->isIntegerTy(64))
        return fail("unexpected ARM TB state getter ABI");
      f.setName(kind == "getter-live" ? "scopt_arm_tb_state_live"
                                      : "scopt_arm_tb_state_model");
      rebuild = true;
    } else if (kind == "helper" && name == "arm_mmu_idx_el") {
      mmu = true;
    } else if (kind == "helper" && name == "fp_exception_el") {
      fp = true;
    } else {
      f.deleteBody();
      f.setComdat(nullptr);
    }
  }
  if (((hflags || getter) && !rebuild) || (kind == "helper" && !(mmu && fp)) ||
      ((runtime || secure) && !selected))
    return fail("the configured translation unit is missing a required definition");

  if (m32 && !forwardsEnv(*module->getFunction("scopt_model_rebuild_hflags"),
                          *module->getFunction("arm_feature")))
    return fail("M-profile rebuild feature read does not use its incoming CPU");
  if ((kind == "debug" || secure) &&
      !forwardsEnv(*selected, *module->getFunction("arm_feature")))
    return fail("model callee feature read does not use its incoming CPU");
  if (verifyModule(*module, &errs()))
    return fail("invalid extracted LLVM module");
  std::error_code error;
  raw_fd_ostream output(argv[3], error, sys::fs::OF_None);
  if (error)
    return fail(error.message());
  WriteBitcodeToFile(*module, output);
  output.close();
  return output.has_error() ? fail("could not publish bitcode") : 0;
}
