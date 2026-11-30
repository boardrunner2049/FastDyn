// Observe the existing AP_Scheduler markers in a single-core Courbet simulation.
#define _GNU_SOURCE
#include <errno.h>
#include <inttypes.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

enum { MAX_TASKS = 127 };
struct counter {
    uint64_t calls, active_ns_x2, hits;
};
static volatile sig_atomic_t done;
static void finish(int sig)
{
    (void)sig;
    done = 1;
}
static uint64_t now(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) {
        perror("clock_gettime");
        exit(2);
    }
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}
static uint64_t number(const char *s)
{
    char *end;
    errno = 0;
    unsigned long long n = strtoull(s, &end, 0);
    if (errno || !*s || *end) {
        fprintf(stderr, "invalid numeric argument\n");
        exit(2);
    }
    return n;
}
static const volatile unsigned char *ram;
static uint64_t base, size;
static const volatile void *field(uint64_t addr, size_t bytes)
{
    if (addr < base || bytes > size || addr - base > size - bytes ||
        addr % (bytes <= 4 ? bytes : 2)) {
        fprintf(stderr, "scheduler field outside aligned guest RAM\n");
        exit(2);
    }
    return ram + (addr - base);
}
int main(int argc, char **argv)
{
    if (argc != 15)
        return 2;
    int ramfd = number(argv[1]), irqfd = number(argv[2]), cpu = number(argv[3]);
    base = number(argv[4]);
    struct stat st;
    if (fstat(ramfd, &st)) {
        perror("RAM");
        return 2;
    }
    size = st.st_size;
    ram = mmap(NULL, size, PROT_READ, MAP_SHARED, ramfd, 0);
    if (ram == MAP_FAILED) {
        perror("mmap");
        return 2;
    }
    const volatile uint16_t *tick = field(number(argv[5]), 2);
    const volatile int8_t *task = field(number(argv[6]), 1);
    const volatile uint32_t *current = field(number(argv[7]), 4);
    const volatile uint32_t *main_thread = field(number(argv[8]), 4);
    const volatile uint32_t *last_ptr = field(number(argv[9]), 4);
    const volatile uint8_t *n_tasks = field(number(argv[10]), 1);
    unsigned n = *n_tasks, step_ns = number(argv[11]), max_gap = number(argv[12]);
    uint32_t rng = number(argv[13]) | 1;
    int statfd = number(argv[14]);
    if (!n || n > MAX_TASKS || !*main_thread || !step_ns || !max_gap || cpu >= CPU_SETSIZE)
        return 2;
    const volatile uint16_t *last = field(*last_ptr, n * sizeof(*last));
    off_t irq_offset = lseek(irqfd, 0, SEEK_CUR);
    if (irq_offset < 0)
        return 2;
    cpu_set_t mask;
    CPU_ZERO(&mask);
    CPU_SET(cpu, &mask);
    if (sched_setaffinity(0, sizeof(mask), &mask)) {
        perror("affinity");
        return 2;
    }
    signal(SIGTERM, finish);
    struct counter total[MAX_TASKS] = {0}, local[MAX_TASKS] = {0};
    uint16_t stamps[MAX_TASKS] = {0}, previous_stamps[MAX_TASKS] = {0};
    unsigned previous_tick = *tick, observed = 0, kept = 0, skipped = 0, missed = 0;
    unsigned gap_ticks = 0, missing_end = 0, inconsistent = 0;
    int observed_start = 0, sweep_complete = 0, previous_complete = 0, gap = 0, previous_task = -1;
    uint64_t previous_time = 0, gaps = 0, samples = 0, irq_samples = 0, other_thread = 0;
    uint64_t runnable_ns2 = 0, window_ns = 0;
    int previous_runnable = 0;
    while (!done) {
        char stat[96];
        ssize_t length = pread(statfd, stat, sizeof(stat) - 1, 0);
        if (length <= 0) {
            if (done)
                break;
            perror("vCPU thread state");
            return 2;
        }
        stat[length] = 0;
        const char *end = strrchr(stat, ')');
        if (!end || end + 2 >= stat + length)
            return 2;
        int running = end[2] == 'R';
        unsigned exc;
        if (pread(irqfd, &exc, sizeof(exc), irq_offset) != sizeof(exc)) {
            if (done)
                break;
            perror("Cortex-M exception state");
            return 2;
        }
        if (exc > 511) {
            fprintf(stderr, "invalid Cortex-M exception\n");
            return 2;
        }
        unsigned k = *tick;
        int id = *task;
        int is_main = *current == *main_thread;
        uint64_t t = now(), dt = previous_time ? t - previous_time : 0;
        if (*tick != k)
            continue;
        int active = running && is_main && exc == 0 && id >= 0 && (unsigned)id < n ? id : -1;
        window_ns += dt;
        runnable_ns2 += dt * (previous_runnable + running);
        ++samples;
        irq_samples += exc != 0;
        other_thread += !is_main;
        if (dt > max_gap) {
            gap = 1;
            ++gaps;
        }
        if (k != previous_tick) {
            unsigned advance = (uint16_t)(k - previous_tick);
            missed += advance - 1;
            // Between tick() and the first completed callback of the new
            // sweep, last_run[] still contains the complete preceding sweep.
            // This also observes sweeps where INS data was immediately ready.
            if (!sweep_complete && advance == 1) {
                int intact = 1;
                for (unsigned i = 0; i < n; i++) {
                    stamps[i] = last[i];
                    if (stamps[i] == k)
                        intact = 0;
                }
                sweep_complete = intact && *tick == k;
            }
            int invalid = 0;
            if (sweep_complete && previous_complete) {
                for (unsigned i = 0; i < n; i++)
                    if (local[i].hits &&
                        !(stamps[i] == previous_tick && stamps[i] != previous_stamps[i]))
                        invalid = 1;
            }
            if (observed_start) {
                ++observed;
                if (advance == 1 && sweep_complete && previous_complete && !gap && !invalid) {
                    ++kept;
                    for (unsigned i = 0; i < n; i++) {
                        total[i].calls +=
                            stamps[i] == previous_tick && stamps[i] != previous_stamps[i];
                        total[i].active_ns_x2 += local[i].active_ns_x2;
                        total[i].hits += local[i].hits;
                    }
                } else {
                    ++skipped;
                    gap_ticks += gap;
                    missing_end += !sweep_complete;
                    inconsistent += invalid;
                }
            }
            if (sweep_complete)
                memcpy(previous_stamps, stamps, n * sizeof(*previous_stamps));
            previous_complete = sweep_complete && advance == 1;
            memset(local, 0, n * sizeof(*local));
            previous_tick = k;
            observed_start = 1;
            sweep_complete = 0;
            gap = dt > max_gap;
        } else if (previous_time && dt <= max_gap) {
            // Midpoint integration assigns half of a transition interval to each endpoint.
            if (previous_task >= 0)
                local[previous_task].active_ns_x2 += dt;
            if (active >= 0)
                local[active].active_ns_x2 += dt;
        }
        if (active >= 0)
            ++local[active].hits;
        if (id == -3 && !sweep_complete) {
            for (unsigned i = 0; i < n; i++)
                stamps[i] = last[i];
            sweep_complete = *tick == k && *task == -3;
        }
        previous_task = active;
        previous_runnable = running;
        previous_time = t;
        rng ^= rng << 13;
        rng ^= rng >> 17;
        rng ^= rng << 5;
        uint64_t next = t + step_ns / 2 + rng % step_ns;
        while (!done && now() < next)
            __asm__ volatile("pause");
    }
    printf("{\"observed_ticks\":%u,\"kept_ticks\":%u,\"skipped_ticks\":%u,"
           "\"missed_ticks\":%u,\"gap_ticks\":%u,\"missing_end\":%u,\"inconsistent\":%u,"
           "\"samples\":%" PRIu64 ",\"irq_samples\":%" PRIu64 ",\"other_thread_samples\":%" PRIu64
           ","
           "\"large_gaps\":%" PRIu64 ",\"window_ns\":%" PRIu64 ",\"runnable_ns\":%.1f,\"tasks\":[",
           observed, kept, skipped, missed, gap_ticks, missing_end, inconsistent, samples,
           irq_samples, other_thread, gaps, window_ns, runnable_ns2 * 0.5);
    for (unsigned i = 0; i < n; i++) {
        printf("%s{\"calls\":%" PRIu64 ",\"active_ns\":%.1f,\"samples\":%" PRIu64 "}", i ? "," : "",
               total[i].calls, total[i].active_ns_x2 * 0.5, total[i].hits);
    }
    puts("]}");
    return kept && irq_samples && other_thread ? 0 : 2;
}
