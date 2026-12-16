// Test helper: ask the HIP runtime about every card and print one JSON line. Never computes.
//   hip_query
#include <hip/hip_runtime.h>
#include <cstdio>

int main() {
    int n = 0;
    if (hipGetDeviceCount(&n) != hipSuccess) {
        printf("{\"error\": \"hipGetDeviceCount\"}\n");
        return 1;
    }
    printf("{\"count\": %d, \"devices\": [", n);
    for (int i = 0; i < n; ++i) {
        char name[256] = "", bus[64] = "";
        size_t total = 0, free_b = 0, total2 = 0;
        hipDevice_t dev;
        hipDeviceGet(&dev, i);
        hipDeviceGetName(name, sizeof name, dev);
        hipDeviceGetPCIBusId(bus, sizeof bus, i);
        hipDeviceTotalMem(&total, dev);
        hipSetDevice(i);
        hipError_t e = hipMemGetInfo(&free_b, &total2);
        printf("%s{\"i\": %d, \"name\": \"%s\", \"bdf\": \"%s\", \"total\": %zu, \"free\": %zu, \"err\": %d}",
               i ? ", " : "", i, name, bus, total, free_b, (int)e);
    }
    printf("]}\n");
    return 0;
}
