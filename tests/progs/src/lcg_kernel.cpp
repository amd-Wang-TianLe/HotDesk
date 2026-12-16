// The fixed computation of all HotDesk test programs, as two GPU kernels with plain C names.
//   lcg_fill: a[i] = i
//   lcg_step: a[i] = (a[i] * 1103515245 + 12345) & 0x7fffffff
// Compiled three ways: inside hip_lcg (kind "HIP"), to assembly and then assembled (kind
// "assembly"), and ahead of time into a code object that is only loaded (kind "binary").
#include <hip/hip_runtime.h>
#include <stdint.h>

extern "C" __global__ void lcg_fill(uint32_t* a, uint64_t n) {
    uint64_t i = (uint64_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i < n) a[i] = (uint32_t)i;
}

extern "C" __global__ void lcg_step(uint32_t* a, uint64_t n) {
    uint64_t i = (uint64_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i < n) a[i] = (a[i] * 1103515245u + 12345u) & 0x7fffffffu;
}
