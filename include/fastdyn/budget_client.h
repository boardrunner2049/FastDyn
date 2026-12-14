#ifndef FASTDYN_BUDGET_CLIENT_H
#define FASTDYN_BUDGET_CLIENT_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
/** Native QMP budget client. One owner, one outstanding grant; no callbacks.
 * Close releases the connection but never kills the caller-owned guest.
 * Wall time is used only for bounded I/O waits, never for simulated tags. */
typedef struct FastdynBudgetClient FastdynBudgetClient;
typedef struct FastdynBudgetState {
    uint64_t current_ns;
    uint64_t deadline_ns;
    bool exact;
} FastdynBudgetState;
/** Cumulative observations since open; counts saturate at UINT64_MAX.
 * requests counts completely written commands; frames_received counts decoded
 * JSON objects (greeting, replies and asynchronous events). Byte counts include
 * framing and partial I/O. Reading counters never sends a command or resets them.
 * Initialize abi_version=1 and struct_size=sizeof(FastdynBudgetStatistics). */
typedef struct FastdynBudgetStatistics {
    uint32_t abi_version, struct_size;
    uint64_t requests, frames_received, bytes_sent, bytes_received;
} FastdynBudgetStatistics;
typedef enum FastdynBudgetResult {
    FASTDYN_BUDGET_OK = 0,
    FASTDYN_BUDGET_IO = -1,
    FASTDYN_BUDGET_PROTOCOL = -2,
    FASTDYN_BUDGET_TIMEOUT = -3,
    FASTDYN_BUDGET_SHUTDOWN = -4,
    FASTDYN_BUDGET_CONTRACT = -5,
    FASTDYN_BUDGET_MEMORY = -6
} FastdynBudgetResult;
/** @brief Connect an existing paused guest, negotiate QMP and verify run-until.
 * The socket path is copied. timeout_ms bounds each operation, including the
 * complete response (fragment arrivals do not restart the timeout). On failure
 * *out is NULL and error is populated. No guest time is authorized by open. */
int fastdyn_budget_open(const char *socket_path, unsigned timeout_ms,
                        FastdynBudgetClient **out, char *error, size_t capacity);
/** @brief Read observed clock/budget; does not grant time. */
int fastdyn_budget_query(FastdynBudgetClient *, FastdynBudgetState *);
/** @brief Replace an old outstanding deadline, then resume asynchronously.
 * Requires no client grant in flight and a paused guest. Never adds a delta to
 * cumulative budget. A response acknowledges installation, not completion. */
int fastdyn_budget_grant(FastdynBudgetClient *, uint64_t deadline);
/** @brief Wait for STOP, then query actual reached time. Allows early return;
 * overshoot, clock regression, loss of exact mode and reset are contract errors. */
int fastdyn_budget_wait(FastdynBudgetClient *, FastdynBudgetState *);
/** @brief Request an external synchronization stop on the active grant.
 * The returned STOP/query time is the observed time, not the requested deadline. */
int fastdyn_budget_pause(FastdynBudgetClient *);
/** @brief Borrow diagnostic text until the next operation/close. */
const char *fastdyn_budget_error(const FastdynBudgetClient *);
/** Copy observations into caller-owned storage; invalid arguments leave it
 * unchanged and return FASTDYN_BUDGET_CONTRACT. Valid after a failed operation. */
int fastdyn_budget_statistics(const FastdynBudgetClient *, FastdynBudgetStatistics *);
/** @brief Release connection and memory; guest lifetime remains caller-owned. */
void fastdyn_budget_close(FastdynBudgetClient *);
#endif
