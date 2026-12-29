// Test program for "does this job still get anywhere?": one kernel launch that takes very long. Knows nothing about HotDesk.
//   hip_stuck --label A --mode spin [--release-s R]      dead-locked: every wave waits for a flag nobody sets (R > 0: the
//                                                        program sets it itself after R seconds, so that it can finish)
//   hip_stuck --label A --mode long [--seconds S]        works: one launch that really computes for about S seconds
//   hip_stuck --label A --mode alu  [--seconds S]        the same without touching memory meanwhile
//   hip_stuck --label A --mode serve --feeds 3,20,31     one launch that stays on the card and does a step over the array whenever the
//             [--clock 1] [--rounds R]                   host has written a request into host memory (at these seconds; --rounds: so many
//                                                        steps per request); --clock 1: the host counts seconds in such memory, too
// Before and after the long launch it runs --iters ordinary steps on its array; the checksum covers all of them.
//   [--device 0] [--n 16777216] [--iters 200] [--mem-gb G] [--sit S]   (S: does nothing for so many seconds before the long launch)
#include <hip/hip_runtime.h>
#include <atomic>
#include "lcg_common.h"

__global__ void k_fill(uint32_t* a, uint64_t n) {
    uint64_t i = (uint64_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i < n) a[i] = (uint32_t)i;
}
__global__ void k_step(uint32_t* a, uint64_t n) {
    uint64_t i = (uint64_t)blockIdx.x * blockDim.x + threadIdx.x;
    if (i < n) a[i] = (a[i] * 1103515245u + 12345u) & 0x7fffffffu;
}
// Waits on a flag in card memory, as a kernel does that waits for another card; looks at host memory now and then.
__global__ void k_spin(volatile uint32_t* flag, volatile uint32_t* host_flag) {
    for (uint32_t i = 1;; i++) {
        if (__atomic_load_n((uint32_t*)flag, __ATOMIC_ACQUIRE)) return;
        if ((i & 0xffff) == 0 && __atomic_load_n((uint32_t*)host_flag, __ATOMIC_ACQUIRE)) return;
    }
}
// `rounds` times over the whole array, `inner` steps per element and pass (all in one launch).
__global__ void k_long(uint32_t* a, uint64_t n, uint32_t rounds, uint32_t inner) {
    const uint64_t workers = (uint64_t)gridDim.x * blockDim.x;
    const uint64_t me = (uint64_t)blockIdx.x * blockDim.x + threadIdx.x;
    for (uint32_t r = 0; r < rounds; r++)
        for (uint64_t i = me; i < n; i += workers) {
            uint32_t v = a[i];
            for (uint32_t k = 0; k < inner; k++) v = (v * 1103515245u + 12345u) & 0x7fffffffu;
            a[i] = v;
        }
}
// Stays on the card. One wave looks at the word the host writes requests to and tells the others through card memory; whoever is
// done last writes the answer into the next word.
constexpr uint32_t STOP = 0xffffffffu;
__global__ void k_serve(uint32_t* a, uint64_t n, uint32_t* mail, uint32_t* go, uint32_t* done, uint32_t rounds) {
    const uint64_t workers = (uint64_t)gridDim.x * blockDim.x;
    const uint64_t me = (uint64_t)blockIdx.x * blockDim.x + threadIdx.x;
    for (uint32_t k = 1;; k++) {
        uint32_t r = 0;
        if (me == 0) {
            do r = __atomic_load_n(mail, __ATOMIC_ACQUIRE); while (r < k);
            __atomic_store_n(go, r == STOP ? STOP : k, __ATOMIC_RELEASE);
        }
        do r = __atomic_load_n(go, __ATOMIC_ACQUIRE); while (r < k);
        if (r == STOP) return;
        for (uint32_t m = 0; m < rounds; m++)
            for (uint64_t i = me; i < n; i += workers) a[i] = (a[i] * 1103515245u + 12345u) & 0x7fffffffu;
        if (__atomic_add_fetch(done, 1u, __ATOMIC_ACQ_REL) == (uint32_t)workers * k)
            __atomic_store_n(mail + 1, k, __ATOMIC_RELEASE);
    }
}
#define CK(x) do { hipError_t e_ = (x); if (e_ != hipSuccess) { fprintf(stderr, "%s failed: %s\n", #x, hipGetErrorString(e_)); return 1; } } while (0)

int main(int argc, char** argv) {
    std::string mode = "spin";
    double release_s = 0, seconds = 20, mem_gb = 0, sit = 0;
    std::vector<double> feeds;
    long clock_on = 0, serve_rounds = 1;
    std::vector<char*> rest{argv[0]};
    for (int i = 1; i + 1 < argc; i += 2) {
        std::string k = argv[i];
        if (k == "--mode") mode = argv[i + 1]; else if (k == "--release-s") release_s = atof(argv[i + 1]);
        else if (k == "--seconds") seconds = atof(argv[i + 1]); else if (k == "--mem-gb") mem_gb = atof(argv[i + 1]);
        else if (k == "--sit") sit = atof(argv[i + 1]);
        else if (k == "--clock") clock_on = atol(argv[i + 1]); else if (k == "--rounds") serve_rounds = atol(argv[i + 1]);
        else if (k == "--feeds") for (char* p = argv[i + 1]; *p;) { feeds.push_back(strtod(p, &p)); if (*p == ',') p++; }
        else { rest.push_back(argv[i]); rest.push_back(argv[i + 1]); }
    }
    Args a = parse((int)rest.size(), rest.data());
    double t_start = now_epoch();
    hipDeviceProp_t prop;
    CK(hipGetDeviceProperties(&prop, a.device));
    CK(hipSetDevice(a.device));
    const unsigned block = 256, grid = (unsigned)((a.n + block - 1) / block);
    uint32_t *d = nullptr, *flag = nullptr, *host_flag = nullptr;
    void* ballast = nullptr;
    double t_gpu0 = now_epoch(), m0 = now_mono();
    CK(hipMalloc(&d, a.n * sizeof(uint32_t)));
    if (mem_gb > 0) CK(hipMalloc(&ballast, (size_t)(mem_gb * (1ull << 30))));
    CK(hipMalloc(&flag, 4096));
    CK(hipMemset(flag, 0, 4096));
    CK(hipHostMalloc(&host_flag, 4096, hipHostMallocCoherent));
    *host_flag = 0;
    k_fill<<<grid, block>>>(d, a.n);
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
    const unsigned waves = (unsigned)prop.multiProcessorCount * 4;       // enough work groups for every compute unit
    long extra = 0;                                                      // steps the long launch adds to the checksum
    if (sit > 0) nap(sit);
    double w0 = now_mono(), t_wake = now_epoch();
    if (mode == "spin") {
        std::thread t;
        if (release_s > 0) t = std::thread([&] { nap(release_s); __atomic_store_n(host_flag, 1u, __ATOMIC_RELEASE); });
        k_spin<<<waves, block>>>(flag, host_flag);
        printf("STUCK %s %d %.3f\n", a.label.c_str(), (int)getpid(), now_epoch()); fflush(stdout);
        CK(hipDeviceSynchronize());
        if (t.joinable()) t.join();
    } else if (mode == "serve") {
        uint32_t *mail = nullptr, *ticks = nullptr, *go = nullptr;
        CK(hipHostMalloc(&mail, 4096, hipHostMallocCoherent));
        CK(hipHostMalloc(&ticks, 4096, hipHostMallocCoherent));
        CK(hipMalloc(&go, 4096));
        CK(hipMemset(go, 0, 4096));
        memset(mail, 0, 4096);
        memset(ticks, 0, 4096);
        k_serve<<<waves, block>>>(d, a.n, mail, go, go + 256, (uint32_t)serve_rounds);
        printf("SERVE %s %d %.3f\n", a.label.c_str(), (int)getpid(), now_epoch()); fflush(stdout);
        std::atomic<bool> over{false};
        std::thread t;
        if (clock_on) t = std::thread([&] { while (!over) { nap(1.0); __atomic_add_fetch(ticks, 1u, __ATOMIC_RELEASE); } });
        const double t0 = now_mono();
        std::string fed;
        uint32_t k = 0;
        for (double at : feeds) {
            nap(t0 + at - now_mono());
            const double e = now_epoch(), m = now_mono();
            __atomic_store_n(mail, ++k, __ATOMIC_RELEASE);
            while (__atomic_load_n(mail + 1, __ATOMIC_ACQUIRE) < k) usleep(50);
            char one[96]; snprintf(one, sizeof one, "%s[%.3f, %.3f]", fed.empty() ? "" : ", ", e, (now_mono() - m) * 1e3);
            fed += one;
            extra += serve_rounds;
        }
        __atomic_store_n(mail, STOP, __ATOMIC_RELEASE);
        CK(hipDeviceSynchronize());
        over = true;
        if (t.joinable()) t.join();
        printf("{\"label\": \"%s.fed\", \"fed\": [%s]}\n", a.label.c_str(), fed.c_str());      // [when, milliseconds until the answer], ...
    } else {
        const uint32_t inner = mode == "alu" ? 20000 : 1;
        uint32_t rounds = mode == "alu" ? 1 : 64;
        double t = now_mono();                                           // how long does a small one take?
        k_long<<<waves, block>>>(d, a.n, rounds, inner);
        CK(hipDeviceSynchronize());
        extra += (long)rounds * inner;
        double one = (now_mono() - t) / rounds;
        rounds = (uint32_t)std::max(1.0, seconds / one);
        printf("LONG %s %d %.3f %u\n", a.label.c_str(), (int)getpid(), now_epoch(), rounds); fflush(stdout);
        k_long<<<waves, block>>>(d, a.n, rounds, inner);
        CK(hipDeviceSynchronize());
        extra += (long)rounds * inner;
    }
    a.t_wake = t_wake;
    a.wake_s = now_mono() - w0;
    if (loop(a.iters)) return 1;
    double loop_s = now_mono() - l0;
    std::vector<uint32_t> h(a.n);
    CK(hipMemcpy(h.data(), d, a.n * sizeof(uint32_t), hipMemcpyDeviceToHost));
    unsigned long long sum = 0;
    for (uint32_t v : h) sum += v;
    a.wake_iters = a.iters + extra;                                      // (emit adds it to iters: the number of steps in the checksum)
    emit(("hip-" + mode).c_str(), a, sum, t_start, t_gpu0, first_use, t_loop0, loop_s, ms, prop.name);
    return 0;
}
