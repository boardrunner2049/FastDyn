#ifndef FASTDYN_TEMPO_H
#define FASTDYN_TEMPO_H
#include <tempo/adapter.h>
#include "fastdyn/budget_client.h"
/** Conservative source-only firmware profile. No register/RAM-only restore,
 * input injection, sampled coupling or unbuffered external I/O is supported.
 * An optional INT64 output 'stop' reports externally requested early STOPs at
 * observed guest time; ordinary deadlines are observations, not model events. */
typedef struct FastdynTempo FastdynTempo;
typedef struct FastdynTempoConfig {
    uint32_t abi_version, struct_size;
    const char *qmp_socket;
    uint32_t timeout_ms, reserved;
    tempo_time_t resolution_ns;
} FastdynTempoConfig;
/** @brief Connect and verify a paused, exact-stop, absolute-budget guest.
 * The run launcher owns guest lifetime. Successful tempo_runtime_bind transfers
 * this object's destruction to Tempo; otherwise call fastdyn_tempo_free. */
int fastdyn_tempo_open(const FastdynTempoConfig *, FastdynTempo **out,
                       char *error, size_t capacity);
/** @brief Borrow the descriptor until instance destruction. */
const tempo_adapter_t *fastdyn_tempo_adapter(const FastdynTempo *);
/** @brief Borrow the last adapter diagnostic. */
const char *fastdyn_tempo_error(const FastdynTempo *);
/** Copy native QMP counters; same ownership/version/result contract as
 * fastdyn_budget_statistics. No simulator operation is performed. */
int fastdyn_tempo_statistics(const FastdynTempo *, FastdynBudgetStatistics *);
/** @brief Release an unbound adapter; does not shut down its guest. */
void fastdyn_tempo_free(FastdynTempo *);
#endif
