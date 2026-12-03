/* Reserve one page for the SuperCache placement integration test. */
#define _GNU_SOURCE
#include <stdint.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>

__attribute__((constructor)) static void reserve_test_page(void)
{
    const char *setting = getenv("TEST_SUPERCACHE_RESERVED_PAGE");
    if (setting) {
        void *address = (void *)(uintptr_t)strtoull(setting, NULL, 0);
        void *mapped = mmap(address, (size_t)sysconf(_SC_PAGESIZE), PROT_NONE,
                            MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE,
                            -1, 0);
        if (mapped != address) {
            _exit(2);
        }
    }
}
