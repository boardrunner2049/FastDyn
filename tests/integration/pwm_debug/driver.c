#include <assert.h>
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef void (*Callback)(unsigned int, void *);
static uint32_t regs[3];
static unsigned reads;

uint32_t qemu_get_register(int reg)
{
    assert(reg == 1 + (int)(reads % 2));
    ++reads;
    return regs[reg];
}

int main(int argc, char **argv)
{
    assert(argc == 4);
    void *module = dlopen(argv[1], RTLD_LAZY | RTLD_LOCAL);
    if (!module) {
        fprintf(stderr, "%s\n", dlerror());
        return EXIT_FAILURE;
    }
    int (*init_fc)(int, char **) = dlsym(module, "ardupilot_init_virtuals");
    int (*init_fmu)(int, char **) = dlsym(module, "fmu_init");
    int (*select_backend)(const char *) = dlsym(module, "phy_select_backend");
    Callback (*lookup)(const char *) = dlsym(module, "lookup_callback");
    assert(init_fc && init_fmu && select_backend && lookup);
    assert(init_fc(0, NULL) == 0 && init_fmu(0, NULL) == 0);
    if (strcmp(argv[2], "failure")) {
        assert(select_backend(argv[2]));
    }
    Callback write_channel = lookup("write_channel");
    assert(write_channel && (void *)write_channel == dlsym(module, "write_channel"));
    if (strcmp(argv[3], "-")) {
        assert(setenv("FASTDYN_DEBUG_PWM", argv[3], 1) == 0);
    }

    const uint32_t pulses[][2] = {
        {0, 0}, {0, 0}, {0, 1500}, {0, 1524}, {0, 1525}, {0, 1501},
        {0, 1500}, {1, 750}, {1, 800}, {2, 2300}, {3, 1500}, {4, 1100},
        {16, 1200}, {255, 1200}, {0x100, 0x10000 + 1490},
    };
    for (size_t i = 0; i < sizeof(pulses) / sizeof(pulses[0]); ++i) {
        regs[1] = pulses[i][0];
        regs[2] = pulses[i][1];
        write_channel(0, NULL);
    }
    assert(reads == 2 * sizeof(pulses) / sizeof(pulses[0]));
    return EXIT_SUCCESS;
}
