/* BIND collection module: the random numbers its input values are sampled from. */
#include "bind.h"

#include <errno.h>
#include <stdio.h>
#include <string.h>

static uint64_t random_state;

/* Start the sequence from `seed`, so that a run can be repeated, or from the system's
 * entropy when no seed is given. */
void bind_seed_random(bool has_seed, uint64_t seed) {
    FILE *entropy;

    if (has_seed) {
        random_state = seed;
        return;
    }
    entropy = fopen("/dev/urandom", "rb");
    if (!entropy || fread(&random_state, sizeof(random_state), 1, entropy) != 1) {
        bind_fail("cannot read a random seed from /dev/urandom: %s", strerror(errno));
    }
    fclose(entropy);
}

/* SplitMix64 (Steele, Lea and Flood), of which the high half is returned. */
uint32_t bind_random_word(void) {
    uint64_t mixed;

    random_state += UINT64_C(0x9E3779B97F4A7C15);
    mixed = random_state;
    mixed = (mixed ^ (mixed >> 30)) * UINT64_C(0xBF58476D1CE4E5B9);
    mixed = (mixed ^ (mixed >> 27)) * UINT64_C(0x94D049BB133111EB);
    mixed ^= mixed >> 31;
    return (uint32_t)(mixed >> 32);
}

float bind_random_float(float min, float max) {
    /* A one-point range is that value, an infinity included: for an infinity the formula
     * below would give NaN (inf - inf). */
    if (min == max) {
        return min;
    }
    return min + (bind_random_word() / (float)UINT32_MAX) * (max - min);
}

double bind_random_double(double min, double max) {
    return (double)((float)min + (bind_random_word() / (float)UINT32_MAX)
                                 * ((float)max - (float)min));
}
