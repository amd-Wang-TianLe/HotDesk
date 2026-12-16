// Shared by the C++ test programs: arguments, timing summary, output format (same as common.py).
#pragma once
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <thread>
#include <unistd.h>
#include <vector>

struct Args {
    std::string label = "x", co;
    int device = 0;
    uint64_t n = 1ull << 24;
    long iters = 200;
    double pre_sleep = 0, hold = 0;
    long wake_iters = 0;
    double t_wake = 0, wake_s = 0;      // filled in by the program when it computed again after --hold
};

static inline Args parse(int argc, char** argv) {
    Args a;
    for (int i = 1; i + 1 < argc; i += 2) {
        std::string k = argv[i], v = argv[i + 1];
        if (k == "--label") a.label = v; else if (k == "--device") a.device = atoi(v.c_str());
        else if (k == "--n") a.n = strtoull(v.c_str(), 0, 10); else if (k == "--iters") a.iters = atol(v.c_str());
        else if (k == "--pre-sleep") a.pre_sleep = atof(v.c_str()); else if (k == "--hold") a.hold = atof(v.c_str());
        else if (k == "--wake-iters") a.wake_iters = atol(v.c_str()); else if (k == "--co") a.co = v;
        else { fprintf(stderr, "unknown argument %s\n", k.c_str()); exit(2); }
    }
    return a;
}

static inline double now_epoch() {
    return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
}
static inline double now_mono() {
    return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
}
static inline void nap(double s) { if (s > 0) std::this_thread::sleep_for(std::chrono::duration<double>(s)); }

static inline void emit(const char* kind, const Args& a, unsigned long long checksum, double t_start, double t_gpu0,
                        double first_use, double t_loop0, double loop_s, std::vector<double>& ms, const char* devname,
                        double compile_s = -1) {
    std::vector<double> s(ms);
    std::sort(s.begin(), s.end());
    auto pick = [&](double q) { return s.empty() ? 0.0 : s[std::min(s.size() - 1, (size_t)(q * s.size()))]; };
    double mean = 0; for (double x : s) mean += x; if (!s.empty()) mean /= s.size();
    char host[128] = "?"; gethostname(host, sizeof host);
    char woke[96] = "null";
    if (a.t_wake > 0) snprintf(woke, sizeof woke, "{\"t_wake\": %.6f, \"wake_s\": %.4f}", a.t_wake, a.wake_s);
    printf("RESULT %s %llu\n", a.label.c_str(), checksum);
    printf("{\"kind\": \"%s\", \"device\": %d, \"n\": %llu, \"iters\": %ld, \"t_start\": %.6f, \"t_gpu0\": %.6f, "
           "\"first_use_s\": %.4f, \"t_loop0\": %.6f, \"loop_s\": %.4f, \"iter_ms\": {\"n\": %zu, \"min\": %.4f, \"p10\": %.4f, "
           "\"p50\": %.4f, \"p90\": %.4f, \"p99\": %.4f, \"max\": %.4f, \"mean\": %.4f}, \"name\": \"%s\", \"compile_s\": %.3f, "
           "\"label\": \"%s\", \"checksum\": %llu, \"pid\": %d, \"host\": \"%s\", \"woke\": %s, \"t_end\": %.6f}\n",
           kind, a.device, (unsigned long long)a.n, a.iters + a.wake_iters, t_start, t_gpu0, first_use, t_loop0, loop_s,
           s.size(), s.empty() ? 0.0 : s.front(), pick(0.10), pick(0.50), pick(0.90), pick(0.99), s.empty() ? 0.0 : s.back(), mean,
           devname, compile_s, a.label.c_str(), checksum, (int)getpid(), host, woke, now_epoch());
    fflush(stdout);
}
