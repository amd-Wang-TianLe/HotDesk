#!/usr/bin/env bash
# Build the non-Python test programs inside a container that has ROCm (hipcc, clang, lld) and was
# given the cards (--device /dev/kfd --device /dev/dri): the compile target is read from them.
#   bash /hd/tests/progs/build.sh /out/build
set -euo pipefail
SRC=$(cd "$(dirname "$0")/src" && pwd); OUT=${1:-/out/build}; mkdir -p "$OUT"
LLVM=$(ls -d /opt/rocm/lib/llvm/bin /opt/rocm-*/lib/llvm/bin 2>/dev/null | head -1)
# compile target of this machine's cards, from the driver's card list (90402 -> gfx942, 90500 -> gfx950)
detect_arch() {
  local v
  v=$(cat /sys/class/kfd/kfd/topology/nodes/*/properties 2>/dev/null | awk '$1 == "gfx_target_version" && $2 > 0 {print $2; exit}')
  [ -n "$v" ] && printf 'gfx%d%x%x\n' $((v / 10000)) $((v / 100 % 100)) $((v % 100))
}
ARCH=${ARCH:-$(detect_arch || true)}
if [ -z "$ARCH" ]; then
  # some drivers show a card's type only to containers that were given the card
  echo "cannot read the cards' type here (start this container with --device /dev/kfd --device /dev/dri, or set ARCH); building for gfx942" >&2
  ARCH=gfx942
fi
echo "compile target: $ARCH"
hipcc --offload-arch=$ARCH -O2 -o "$OUT/hip_lcg" "$SRC/hip_lcg.cpp"                     # kind "HIP"
hipcc --offload-arch=$ARCH -O2 -o "$OUT/hip_stuck" "$SRC/hip_stuck.cpp"                 # one launch that waits for ever, or computes for long
hipcc --offload-arch=$ARCH -O2 -o "$OUT/co_loader" "$SRC/co_loader.cpp"                 # loader for ready-made kernel binaries
hipcc --offload-arch=$ARCH -O2 -o "$OUT/hip_query" "$SRC/hip_query.cpp"                 # asks about the cards, never computes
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
