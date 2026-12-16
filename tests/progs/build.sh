#!/usr/bin/env bash
# Build the non-Python test programs inside a container that has ROCm (hipcc, clang, lld).
#   bash /hd/tests/progs/build.sh /out/build
set -euo pipefail
SRC=$(cd "$(dirname "$0")/src" && pwd); OUT=${1:-/out/build}; mkdir -p "$OUT"
LLVM=$(ls -d /opt/rocm/lib/llvm/bin /opt/rocm-*/lib/llvm/bin 2>/dev/null | head -1)
ARCH=${ARCH:-gfx942}
hipcc -O2 -o "$OUT/hip_lcg" "$SRC/hip_lcg.cpp"                     # kind "HIP"
hipcc -O2 -o "$OUT/co_loader" "$SRC/co_loader.cpp"                 # loader for ready-made kernel binaries
hipcc -O2 -o "$OUT/hip_query" "$SRC/hip_query.cpp"                 # asks about the cards, never computes
# kind "assembly": the kernel as an assembly source file -> assembler -> linker -> code object
ASM="$SRC/lcg_$ARCH.s"
if [ ! -f "$ASM" ] || [ "${REGEN_ASM:-0}" = 1 ]; then
  "$LLVM/clang++" -x hip --cuda-device-only --offload-arch=$ARCH -O2 -S -o "$OUT/lcg_$ARCH.generated.s" "$SRC/lcg_kernel.cpp"
  ASM="$OUT/lcg_$ARCH.generated.s"
fi
"$LLVM/clang" -x assembler -target amdgcn-amd-amdhsa -mcpu=$ARCH -c "$ASM" -o "$OUT/lcg_asm.o"
"$LLVM/ld.lld" -shared "$OUT/lcg_asm.o" -o "$OUT/lcg_asm.co"
# kind "binary": a kernel binary built ahead of time, later only copied and loaded
"$LLVM/clang++" -x hip --cuda-device-only --offload-arch=$ARCH -O2 -o "$OUT/lcg_prebuilt.co" "$SRC/lcg_kernel.cpp"
gcc -O1 -static -no-pie -o "$OUT/rawdoor" "$SRC/rawdoor.c"         # no runtime library at all
ls -la "$OUT" | sed 's/^/   /'
echo BUILD_OK
