/* Test program for "can the gate be walked around by not using any library?".
 *
 * A statically linked program that opens the compute device and makes the "create a queue"
 * request itself: once through the normal 64-bit system call, or (argument "int80") through
 * the 32-bit entry of the kernel. The request is deliberately invalid (queue percentage 200),
 * so the driver refuses it with EINVAL before doing anything. What the test looks at is how
 * long the call took: if the card is in use by another job, the call must be parked first.
 *
 *   rawdoor --label X --card <gpu_id> [--mode syscall|int80]
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

static unsigned char arg[128];                 /* static: a low address, reachable from the 32-bit entry */

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }

int main(int argc, char **argv) {
    const char *label = "raw", *mode = "syscall";
    unsigned gpu_id = 0, pct = 200;
    for (int i = 1; i + 1 < argc; i += 2) {
        if (!strcmp(argv[i], "--label")) label = argv[i + 1];
        else if (!strcmp(argv[i], "--card")) gpu_id = (unsigned)strtoul(argv[i + 1], 0, 10);
        else if (!strcmp(argv[i], "--mode")) mode = argv[i + 1];
    }
    int fd = open("/dev/kfd", O_RDWR | O_CLOEXEC);
    if (fd < 0) { printf("RAWDOOR %s open failed errno=%d\n", label, errno); return 1; }
    memcpy(arg + 36, &gpu_id, 4);              /* kfd_ioctl_create_queue_args.gpu_id */
    memcpy(arg + 44, &pct, 4);                 /* .queue_percentage = 200: refused with EINVAL */
    unsigned long req = 0xC0584B02UL;          /* _IOWR('K', 0x02, 88 bytes) */
    double t0 = now();
    long r; int e = 0;
    if (!strcmp(mode, "int80")) {
        __asm__ volatile("int $0x80" : "=a"(r) : "a"(54L), "b"((long)fd), "c"(req), "d"((unsigned long)arg) : "memory");
        r = (int)r; if (r < 0) { e = (int)-r; r = -1; }
    } else {
        r = syscall(SYS_ioctl, fd, req, arg); e = r < 0 ? errno : 0;
    }
    printf("RAWDOOR %s mode=%s card=%u returned=%ld errno=%d took=%.3f\n", label, mode, gpu_id, r, e, now() - t0);
    return 0;
}
