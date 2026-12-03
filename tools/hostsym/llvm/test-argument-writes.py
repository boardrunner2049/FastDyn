"""Exercise the command-line proof with LLVM IR, including unsupported native effects."""
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import sys

ir = '''
target triple = "x86_64-unknown-linux-gnu"
target datalayout = "e-p:64:64"
@g = global i16 0
declare void @unknown(ptr)
define internal void @accumulate(ptr %p) {
  %old = load i16, ptr %p
  %new = or i16 %old, 16
  store i16 %new, ptr %p
  ret void
}
define i16 @pass(ptr %p) {
  call void @accumulate(ptr %p)
  %x = load i16, ptr %p
  ret i16 %x
}
define void @wide(ptr %p) {
  store i32 0, ptr %p
  ret void
}
define void @offset(ptr %p) {
  %later = getelementptr inbounds i8, ptr %p, i64 2
  store i16 0, ptr %later
  ret void
}
define void @other(ptr %p, i1 %which) {
  %dst = select i1 %which, ptr @g, ptr %p
  store i16 0, ptr %dst
  ret void
}
define void @indirect(ptr %p, ptr %callee) {
  call void %callee(ptr %p)
  ret void
}
define void @external(ptr %p) {
  call void @unknown(ptr %p)
  ret void
}
define void @assembly(ptr %p) {
  call void asm sideeffect "nop", "~{memory}"()
  ret void
}
'''

with TemporaryDirectory() as temp:
    module = Path(temp) / 'cases.ll'
    module.write_text(ir)
    cases = ('pass', 'wide', 'offset', 'other', 'indirect', 'external', 'assembly')
    for name in cases:
        result = run([sys.argv[1], module, '0', '2', name], capture_output=True, text=True)
        assert result.returncode == (0 if name == 'pass' else 1), (name, result.stderr)
        if name == 'pass':
            assert 'argument stores=1' in result.stdout, result.stdout
        else:
            assert 'unverified effect' in result.stderr, result.stderr
    print(f'{len(cases)} write-footprint cases passed')
