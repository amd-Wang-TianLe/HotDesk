// Test program, kind "HIP": an ordinary C++ program built with hipcc. Knows nothing about HotDesk.
//   hip_lcg --label A [--device 0] [--n 16777216] [--iters 200] [--pre-sleep S] [--hold S] [--wake-iters K]
#include <hip/hip_runtime.h>
#include "lcg_common.h"

__global__ void k_fill(uint32_t* a, uint64_t n) {
    uint64_t i = (uint64_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i < n) a[i] = (uint32_t)i;
}
__global__ void k_step(uint32_t* a, uint64_t n) {
    uint64_t i = (uint64_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i < n) a[i] = (a[i] * 1103515245u + 12345u) & 0x7fffffffu;
}
#define CK(x) do { hipError_t e_ = (x); if (e_ != hipSuccess) { fprintf(stderr, "%s failed: %s\n", #x, hipGetErrorString(e_)); return 1; } } while (0)

int main(int argc, char** argv) {
    Args a = parse(argc, argv);
    double t_start = now_epoch();
    nap(a.pre_sleep);                                   // stands for preparing on the CPU
    int ndev = 0;
    CK(hipGetDeviceCount(&ndev));                       // a query: must not wait at the gate
    hipDeviceProp_t prop;
    CK(hipGetDeviceProperties(&prop, a.device));
    CK(hipSetDevice(a.device));
    const unsigned block = 256, grid = (unsigned)((a.n + block - 1) / block);
    uint32_t* d = nullptr;
    double t_gpu0 = now_epoch(), m0 = now_mono();
    CK(hipMalloc(&d, a.n * sizeof(uint32_t)));
    k_fill<<<grid, block>>>(d, a.n);                    // first real use of the card
    CK(hipDeviceSynchronize());
    double first_use = now_mono() - m0;
    std::vector<double> ms;
    auto loop = [&](long k) -> int {
        for (long i = 0; i < k; i++) {
            double t = now_mono();
            k_step<<<grid, block>>>(d, a.n);
            CK(hipDeviceSynchronize());
            ms.push_back((now_mono() - t) * 1e3);
        }
        return 0;
    };
    double t_loop0 = now_epoch(), l0 = now_mono();
    if (loop(a.iters)) return 1;
    double loop_s = now_mono() - l0;
    if (a.hold > 0) {                                  // card attached, nothing computed
        nap(a.hold);
        if (a.wake_iters) {
            a.t_wake = now_epoch();
            double w0 = now_mono();
            if (loop(a.wake_iters)) return 1;
            a.wake_s = now_mono() - w0;
        }
    }
    std::vector<uint32_t> h(a.n);
    CK(hipMemcpy(h.data(), d, a.n * sizeof(uint32_t), hipMemcpyDeviceToHost));
    unsigned long long sum = 0;
    for (uint32_t v : h) sum += v;
    ms.resize(a.iters);
    emit("hip", a, sum, t_start, t_gpu0, first_use, t_loop0, loop_s, ms, prop.name);
    (void)hipFree(d);
    return 0;
}
