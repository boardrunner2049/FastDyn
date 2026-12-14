#define _POSIX_C_SOURCE 200809L
/* Native integration probe. Timing constants are test cases, not user settings. */
#include "fastdyn/tempo.h"
#include "fastdyn/budget_client.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <tempo/tempo.h>

static double wall_seconds(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (double)now.tv_sec + (double)now.tv_nsec * 1e-9;
}
static void probe_statistics(const FastdynBudgetStatistics *before,
                             const FastdynBudgetStatistics *after) {
    printf("qmp_requests=%llu qmp_frames_received=%llu qmp_bytes_sent=%llu qmp_bytes_received=%llu\n",
           (unsigned long long)(after->requests - before->requests),
           (unsigned long long)(after->frames_received - before->frames_received),
           (unsigned long long)(after->bytes_sent - before->bytes_sent),
           (unsigned long long)(after->bytes_received - before->bytes_received));
    printf("qmp_total_requests=%llu qmp_total_frames_received=%llu qmp_total_bytes_sent=%llu qmp_total_bytes_received=%llu\n",
           (unsigned long long)after->requests, (unsigned long long)after->frames_received,
           (unsigned long long)after->bytes_sent, (unsigned long long)after->bytes_received);
}
static int probe_budget(const char *socket_path) {
    FastdynBudgetClient *client = NULL;
    FastdynBudgetState state = {0};
    char error[512];
    int rc = fastdyn_budget_open(socket_path, 10000, &client, error, sizeof(error));
    if (rc < 0) { fprintf(stderr, "%s\n", error); return 1; }
    FastdynBudgetStatistics before = {.abi_version = 1, .struct_size = sizeof(before)}, after = before;
    if (fastdyn_budget_statistics(client, &before) < 0) { fastdyn_budget_close(client); return 1; }
    uint64_t observed[12] = {0};
    double started = wall_seconds();
    for (unsigned tick = 1; !rc && tick <= 12; tick++) {
        rc = fastdyn_budget_grant(client, tick * 500000);
        if (!rc) rc = fastdyn_budget_wait(client, &state);
        if (!rc && state.current_ns != tick * 500000) rc = FASTDYN_BUDGET_CONTRACT;
        if (!rc) observed[tick - 1] = state.current_ns;
    }
    double elapsed = wall_seconds() - started;
    if (fastdyn_budget_statistics(client, &after) < 0) rc = FASTDYN_BUDGET_CONTRACT;
    probe_statistics(&before, &after);
    if (!rc) for (unsigned tick = 1; tick <= 12; tick++)
        printf("grant_ns=%u reached_ns=%llu\n", tick * 500000,
               (unsigned long long)observed[tick - 1]);
    printf("run_wall_seconds=%.9f\n", elapsed);
    if (rc < 0) fprintf(stderr, "budget: %s (%d)\n", fastdyn_budget_error(client), rc);
    fastdyn_budget_close(client);
    return rc < 0;
}
static int probe_retarget(const char *socket_path) {
    FastdynBudgetClient *client = NULL;
    FastdynBudgetState state = {0};
    char error[512];
    int rc = fastdyn_budget_open(socket_path, 10000, &client, error, sizeof(error));
    if (rc < 0) {
        fprintf(stderr, "%s\n", error);
        return 1;
    }
    rc = fastdyn_budget_query(client, &state);
    uint64_t before = state.current_ns;
    uint64_t original = before + 60000000000ULL;
    if (!rc) {
        rc = fastdyn_budget_grant(client, original);
    }
    for (unsigned attempt = 0; !rc && state.current_ns == before && attempt < 100; attempt++) {
        rc = fastdyn_budget_query(client, &state);
    }
    if (!rc && state.current_ns == before) {
        rc = FASTDYN_BUDGET_CONTRACT;
    }
    if (!rc) {
        rc = fastdyn_budget_pause(client);
    }
    if (!rc) {
        rc = fastdyn_budget_wait(client, &state);
    }
    uint64_t early = state.current_ns;
    if (!rc && (early >= original || state.deadline_ns != original)) {
        rc = FASTDYN_BUDGET_CONTRACT;
    }
    uint64_t replacement = early + 500000;
    if (!rc) {
        rc = fastdyn_budget_grant(client, replacement);
    }
    if (!rc) {
        rc = fastdyn_budget_wait(client, &state);
    }
    if (!rc && (state.current_ns != replacement || state.deadline_ns != replacement)) {
        rc = FASTDYN_BUDGET_CONTRACT;
    }
    if (rc < 0) {
        fprintf(stderr, "retarget: %s (%d)\n", fastdyn_budget_error(client), rc);
    } else {
        printf("early_ns=%llu old_deadline_ns=%llu replacement_ns=%llu reached_ns=%llu\n",
               (unsigned long long)early, (unsigned long long)original,
               (unsigned long long)replacement, (unsigned long long)state.current_ns);
    }
    fastdyn_budget_close(client);
    return rc < 0;
}
typedef struct ProbeSink {
    unsigned count;
    tempo_tag_t tag;
    int64_t value;
} ProbeSink;
static int probe_sink_initialize(void *self, const tempo_adapter_context_t *ctx,
                                  tempo_capabilities_v2_t *caps) {
    (void)self;
    (void)ctx;
    (void)caps;
    return TEMPO_OK;
}
static int probe_sink_event(void *self, const tempo_message_t *message) {
    ProbeSink *sink = self;
    sink->count++;
    sink->tag = message->receive;
    sink->value = message->value.scalar.i64;
    return TEMPO_OK;
}
static const tempo_adapter_t probe_sink = {TEMPO_V2_INIT(tempo_adapter_t),
    .name = "stop-observer", .capabilities = {TEMPO_V2_INIT(tempo_capabilities_v2_t),
        .resolution = 1, .features = TEMPO_FEATURE_EVENT | TEMPO_FEATURE_REGISTERED_WORK},
    .initialize = probe_sink_initialize, .event = probe_sink_event};
static int probe_runtime(const char *socket_path, bool early_fixture) {
    FastdynTempoConfig adapter_config = {TEMPO_V2_INIT(FastdynTempoConfig),
        .qmp_socket = socket_path, .timeout_ms = 10000, .resolution_ns = 32};
    FastdynTempo *model = NULL;
    char error[512];
    int rc = fastdyn_tempo_open(&adapter_config, &model, error, sizeof(error));
    if (rc < 0) {
        fprintf(stderr, "%s\n", error);
        return 1;
    }
    /* This run starts from reset. Retargeting is a separate fresh guest run. */
    tempo_federation_spec_t *spec = tempo_spec_new();
    tempo_plan_t *plan = NULL;
    tempo_runtime_t *runtime = NULL;
    bool bound = false;
    uint32_t id, sink_id = 0;
    ProbeSink sink = {0};
    if (!spec) {
        rc = TEMPO_ERR_NO_MEMORY;
        goto done;
    }
#define PROBE_TRY(call) do { rc = (call); if (rc < 0) { goto done; } } while (0)
    PROBE_TRY(tempo_spec_set_policy(spec, "conservative"));
    PROBE_TRY(tempo_spec_set_end_time(spec, 6000000));
    PROBE_TRY(tempo_spec_add_participant(spec, "firmware", "fastdyn", &id));
    if (early_fixture) {
        PROBE_TRY(tempo_spec_add_port(spec, id, "stop", TEMPO_PORT_OUTPUT, TEMPO_TYPE_INT64, 0, NULL));
        PROBE_TRY(tempo_spec_add_participant(spec, "observer", "native-event", &sink_id));
        PROBE_TRY(tempo_spec_add_port(spec, sink_id, "in", TEMPO_PORT_INPUT, TEMPO_TYPE_INT64, 0, NULL));
        tempo_connection_config_t route = {TEMPO_V2_INIT(tempo_connection_config_t), .kind = TEMPO_COMM_EVENT};
        PROBE_TRY(tempo_spec_connect(spec, "firmware.stop", "observer.in", &route, NULL));
    }
    plan = tempo_compile(spec, NULL);
    if (!plan) {
        rc = TEMPO_ERR_CONFIG;
        goto done;
    }
    tempo_runtime_config_t config = {TEMPO_V2_INIT(tempo_runtime_config_t),
        .end = 6000000, .work_budget = 1, .max_microsteps = 32,
        .max_pending = 16, .max_payload = 128, .diagnostic_capacity = 128};
    runtime = tempo_runtime_new(plan, &config);
    if (!runtime) {
        rc = TEMPO_ERR_NO_MEMORY;
        goto done;
    }
    PROBE_TRY(tempo_runtime_bind(runtime, id, fastdyn_tempo_adapter(model), model));
    bound = true;
    if (early_fixture) {
        PROBE_TRY(tempo_runtime_bind(runtime, sink_id, &probe_sink, &sink));
    }
    tempo_conservative_config_t policy = {TEMPO_V2_INIT(tempo_conservative_config_t),
        .window = 500000, .stall_limit = 100};
    PROBE_TRY(tempo_runtime_start(runtime, tempo_conservative_policy(), &policy));
    FastdynBudgetStatistics before = {.abi_version = 1, .struct_size = sizeof(before)}, after = before;
    PROBE_TRY(fastdyn_tempo_statistics(model, &before));
    double started = wall_seconds();
    PROBE_TRY(tempo_runtime_run(runtime));
    double elapsed = wall_seconds() - started;
    if (rc != TEMPO_COMPLETE) {
        rc = TEMPO_ERR_STATE;
        goto done;
    }
    PROBE_TRY(fastdyn_tempo_statistics(model, &after));
    probe_statistics(&before, &after);
    printf("run_wall_seconds=%.9f\n", elapsed);
    size_t count = 0;
    const tempo_observation_t *records = tempo_runtime_observations(runtime, &count);
    unsigned reached = 0;
    for (size_t i = 0; i < count; i++) {
        if (records[i].kind == TEMPO_OBS_REACHED) {
            reached++;
            if (!early_fixture && records[i].tag.time != (tempo_time_t)reached * 500000) {
                rc = TEMPO_ERR_PARTICIPANT;
                goto done;
            }
            if (!early_fixture) {
                printf("grant_ns=%u ", reached * 500000);
            }
            printf("reached_ns=%llu\n", (unsigned long long)records[i].tag.time);
        }
    }
    tempo_capabilities_v2_t caps;
    PROBE_TRY(tempo_runtime_capabilities(runtime, 0, &caps));
    if ((!early_fixture && reached != 12) ||
        (early_fixture && (sink.count != 1 || sink.tag.time != 300000 ||
                           sink.tag.microstep != 1 || sink.value != 300000)) ||
        (caps.features & TEMPO_FEATURE_RESTORE_COMPLETE)) {
        rc = TEMPO_ERR_PARTICIPANT;
    }
    printf("advance_calls=%llu grants=%llu capabilities=0x%llx\n",
           (unsigned long long)tempo_runtime_statistics(runtime).advances,
           (unsigned long long)tempo_runtime_statistics(runtime).grants,
           (unsigned long long)caps.features);
done:
    if (rc < 0) {
        fprintf(stderr, "adapter: %s; runtime: %s (%d)\n", fastdyn_tempo_error(model),
                runtime ? tempo_runtime_error(runtime) : "setup", rc);
    }
    tempo_runtime_free(runtime);
    if (!bound) {
        fastdyn_tempo_free(model);
    }
    tempo_plan_free(plan);
    tempo_spec_free(spec);
    return rc < 0;
}
int main(int argc, char **argv) {
    if (argc != 3 || (strcmp(argv[1], "runtime") && strcmp(argv[1], "retarget") && strcmp(argv[1], "early") && strcmp(argv[1], "budget"))) {
        fprintf(stderr, "usage: %s runtime|retarget|early|budget QMP_SOCKET\n", argv[0]);
        return 2;
    }
    if (!strcmp(argv[1], "budget")) return probe_budget(argv[2]);
    return !strcmp(argv[1], "retarget") ? probe_retarget(argv[2]) :
        probe_runtime(argv[2], !strcmp(argv[1], "early"));
}
