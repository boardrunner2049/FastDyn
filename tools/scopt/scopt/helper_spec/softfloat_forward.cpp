// SPDX-License-Identifier: GPL-2.0-or-later
// Verify the C ABI of each native SoftFloat forwarder in the matched sidecar.
#include "llvm/Bitcode/BitcodeWriter.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/Verifier.h"
#include "llvm/IRReader/IRReader.h"
#include "llvm/Support/SourceMgr.h"
#include "llvm/Support/raw_ostream.h"
using namespace llvm;

static bool canRedirect(StringRef caller, StringRef callee) {
  return (caller == "float32_div" && callee == "soft_f32_div") ||
         (caller == "float32_mul" && callee == "soft_f32_mul") ||
         ((caller == "float32_add" || caller == "float32_sub") &&
          callee == "soft_f32_addsub");
}

// A compiler-private call can use a different ABI. The native forwarder
// supplies the normal C ABI, so check each copied call attribute against it.
static bool supportsScalarABI(AttributeSet attrs, bool zeroExtended) {
  if (attrs.hasAttribute(Attribute::ZExt) != zeroExtended)
    return false;
  for (Attribute attr : attrs) {
    if (!attr.isEnumAttribute())
      return false;
    switch (attr.getKindAsEnum()) {
    case Attribute::NoUndef:
    case Attribute::NoCapture:
    case Attribute::NonNull:
    case Attribute::ZExt:
      break;
    default:
      return false;
    }
  }
  return true;
}

static bool supportsCallABI(const AttributeList &attrs, unsigned count, bool subtract) {
  if (!supportsScalarABI(attrs.getRetAttrs(), false))
    return false;
  for (unsigned i = 0; i < count; ++i)
    if (!supportsScalarABI(attrs.getParamAttrs(i), subtract && i == 3))
      return false;
  return true;
}

static bool redirect(Function &forwarder) {
  if (!forwarder.isDSOLocal() || forwarder.hasLocalLinkage() ||
      forwarder.isWeakForLinker() || forwarder.isVarArg() || forwarder.size() != 1 ||
      forwarder.getCallingConv() != CallingConv::C || forwarder.hasPersonalityFn() ||
      !forwarder.hasFnAttribute(Attribute::NoInline) || !forwarder.doesNotThrow())
    return false;

  auto &entry = forwarder.getEntryBlock();
  if (entry.size() != 2)
    return false;
  auto *call = dyn_cast<CallInst>(&entry.front());
  auto *ret = dyn_cast<ReturnInst>(entry.getTerminator());
  if (!call || !ret || ret->getReturnValue() != call || call->hasOperandBundles())
    return false;
  Function *original = call->getCalledFunction();
  if (!original || !original->hasLocalLinkage() || original->isVarArg() ||
      original->getFunctionType() != forwarder.getFunctionType() ||
      !original->hasFnAttribute(Attribute::NoInline) ||
      forwarder.getName().drop_front(6) != original->getName())
    return false;
  const bool subtract = original->getName() == "soft_f32_addsub";
  if ((!subtract && original->getName() != "soft_f32_div" &&
       original->getName() != "soft_f32_mul") ||
      !forwarder.getReturnType()->isIntegerTy(32) ||
      forwarder.arg_size() != (subtract ? 4u : 3u) ||
      !forwarder.getArg(0)->getType()->isIntegerTy(32) ||
      !forwarder.getArg(1)->getType()->isIntegerTy(32) ||
      !forwarder.getArg(2)->getType()->isPointerTy() ||
      (subtract && !forwarder.getArg(3)->getType()->isIntegerTy(1)) ||
      !supportsCallABI(forwarder.getAttributes(), forwarder.arg_size(), subtract))
    return false;
  for (Argument &arg : forwarder.args())
    if (call->getArgOperand(arg.getArgNo()) != &arg)
      return false;

  SmallVector<CallInst *, 4> sites;
  for (User *user : original->users()) {
    auto *site = dyn_cast<CallInst>(user);
    if (!site || site->getCalledFunction() != original ||
        !canRedirect(site->getFunction()->getName(), original->getName()))
      continue;
    if (site->hasOperandBundles() || site->isMustTailCall() ||
        site->getFunctionType() != forwarder.getFunctionType() ||
        !supportsCallABI(site->getAttributes(), site->arg_size(), subtract))
      return false;
    sites.push_back(site);
  }
  for (CallInst *site : sites) {
    site->setCalledFunction(&forwarder);
    site->setCallingConv(forwarder.getCallingConv());
    site->setMetadata(LLVMContext::MD_callees, nullptr);
  }
  return !sites.empty();
}

int main(int argc, char **argv) {
  if (argc != 3)
    return 1;
  LLVMContext context;
  SMDiagnostic diagnostic;
  auto module = parseIRFile(argv[1], diagnostic, context);
  if (!module) {
    diagnostic.print(argv[0], errs());
    return 1;
  }
  for (Function &func : *module) {
    if (func.getSection() == ".scopt_softfloat_forward" &&
        (!func.getName().starts_with("scopt_") || !redirect(func))) {
      errs() << "Unverified SoftFloat forwarding body: " << func.getName() << "\n";
      return 1;
    }
  }
  if (verifyModule(*module, &errs()))
    return 1;
  std::error_code error;
  raw_fd_ostream out(argv[2], error);
  if (error)
    return 1;
  WriteBitcodeToFile(*module, out);
  out.close();
  return out.has_error() ? 1 : 0;
}
