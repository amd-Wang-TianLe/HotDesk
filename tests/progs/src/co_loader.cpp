// Test program, kinds "assembly" and "binary": loads a ready-made kernel binary (a code object,
// e.g. one assembled from an assembly source, or one built elsewhere and copied in) and runs it.
// No kernel is compiled here. Knows nothing about HotDesk.
//   co_loader --co lcg.co --label A [--device 0] [--n N] [--iters I] [--pre-sleep S] [--hold S] [--wake-iters K]
#include <hip/hip_runtime.h>
#include <fstream>
#include <iterator>
#include "lcg_common.h"

#define CK(x) do { hipError_t e_ = (x); if (e_ != hipSuccess) { fprintf(stderr, "%s failed: %s\n", #x, hipGetErrorString(e_)); return 1; } } while (0)

int main(int argc, char** argv) {
    Args a = parse(argc, argv);
    const char* kind = getenv("LCG_KIND") ? getenv("LCG_KIND") : "binary";
    double t_start = now_epoch();
    std::ifstream f(a.co, std::ios::binary);
    if (!f) { fprintf(stderr, "cannot read %s\n", a.co.c_str()); return 2; }
    std::vector<char> image((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
    nap(a.pre_sleep);
    hipDeviceProp_t prop;
    CK(hipGetDeviceProperties(&prop, a.device));        // a query: must not wait at the gate
    double t_gpu0 = now_epoch(), m0 = now_mono();
    CK(hipSetDevice(a.device));
    hipModule_t mod; hipFunction_t fill, step;
    CK(hipModuleLoadData(&mod, image.data()));          // hand the binary to the runtime: first real use
    CK(hipModuleGetFunction(&fill, mod, "lcg_fill"));
    CK(hipModuleGetFunction(&step, mod, "lcg_step"));
    const unsigned block = 256, grid = (unsigned)((a.n + block - 1) / block);
    uint32_t* d = nullptr;
    uint64_t n = a.n;
    CK(hipMalloc(&d, a.n * sizeof(uint32_t)));
    void* params[] = {&d, &n};
    CK(hipModuleLaunchKernel(fill, grid, 1, 1, block, 1, 1, 0, nullptr, params, nullptr));
    CK(hipDeviceSynchronize());
    double first_use = now_mono() - m0;
    std::vector<double> ms;
    auto loop = [&](long k) -> int {
        for (long i = 0; i < k; i++) {
            double t = now_mono();
            CK(hipModuleLaunchKernel(step, grid, 1, 1, block, 1, 1, 0, nullptr, params, nullptr));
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
    emit(kind, a, sum, t_start, t_gpu0, first_use, t_loop0, loop_s, ms, prop.name);
    (void)hipFree(d);
    return 0;
}
