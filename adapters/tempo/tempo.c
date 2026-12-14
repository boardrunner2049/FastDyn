#include "fastdyn/tempo.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "fastdyn/budget_client.h"

struct FastdynTempo {
    FastdynBudgetClient *client;
    tempo_adapter_t adapter;
    const tempo_adapter_context_t *context;
    tempo_time_t time;
    bool report_stop;
    char error[512];
};
static int tempo_budget_result(FastdynTempo *self, int result) {
    if (result == FASTDYN_BUDGET_OK) {
        return TEMPO_OK;
    }
    snprintf(self->error, sizeof(self->error), "%s", fastdyn_budget_error(self->client));
    switch (result) {
    case FASTDYN_BUDGET_MEMORY:
        return TEMPO_ERR_NO_MEMORY;
    case FASTDYN_BUDGET_CONTRACT:
        return TEMPO_ERR_PARTICIPANT;
    case FASTDYN_BUDGET_PROTOCOL:
        return TEMPO_ERR_CONFIG;
    default:
        return TEMPO_ERR_IO;
    }
}
static int tempo_budget_initialize(void *opaque, const tempo_adapter_context_t *context,
                                    tempo_capabilities_v2_t *actual) {
    FastdynTempo *self = opaque;
    (void)actual;
    if (context->n_inputs || context->n_outputs > 1 ||
        (context->n_outputs && (context->output_desc[0].type != TEMPO_TYPE_INT64 ||
                               strcmp(context->output_desc[0].name, "stop")))) {
        snprintf(self->error, sizeof(self->error), "FastDyn profile supports no inputs and optional INT64 output 'stop'");
        return TEMPO_ERR_UNSUPPORTED;
    }
    FastdynBudgetState state;
    int rc = tempo_budget_result(self, fastdyn_budget_query(self->client, &state));
    if (rc < 0) {
        return rc;
    }
    if (context->start.time != state.current_ns || context->start.microstep) {
        snprintf(self->error, sizeof(self->error), "FastDyn observed start %llu differs from Tempo start %llu",
                 (unsigned long long)state.current_ns, (unsigned long long)context->start.time);
        return TEMPO_ERR_PARTICIPANT;
    }
    self->context = context;
    self->time = state.current_ns;
    self->report_stop = context->n_outputs == 1;
    return TEMPO_OK;
}
static int tempo_budget_advance(void *opaque, const tempo_time_grant_t *grant,
                                tempo_step_result_t *result) {
    FastdynTempo *self = opaque;
    if (grant->provisional || grant->allowed.time <= self->time ||
        grant->allowed.microstep ||
        (grant->phase != TEMPO_PRE_EVENT && grant->phase != TEMPO_CLOSED_BOUNDARY)) {
        snprintf(self->error, sizeof(self->error), "FastDyn requires a positive irrevocable grant");
        return TEMPO_ERR_UNSUPPORTED;
    }
    FastdynBudgetState state;
    int rc = tempo_budget_result(self, fastdyn_budget_query(self->client, &state));
    if (rc < 0) {
        return rc;
    }
    if (state.current_ns != self->time) {
        snprintf(self->error, sizeof(self->error), "another owner advanced the FastDyn clock");
        return TEMPO_ERR_PARTICIPANT;
    }
    rc = tempo_budget_result(self, fastdyn_budget_grant(self->client, grant->allowed.time));
    if (rc < 0) {
        return rc;
    }
    rc = tempo_budget_result(self, fastdyn_budget_wait(self->client, &state));
    if (rc < 0) {
        return rc;
    }
    self->time = state.current_ns;
    bool early = self->time < grant->allowed.time;
    *result = (tempo_step_result_t){.request_id = grant->request_id,
        .reached = tempo_tag(self->time, 0), .phase = TEMPO_PRE_EVENT,
        .reason = early ? TEMPO_EVENT : TEMPO_TARGET_REACHED};
    if (early && self->report_stop) {
        tempo_payload_t value = {.type = TEMPO_TYPE_INT64, .scalar.i64 = (int64_t)self->time};
        return tempo_emit(self->context, 0, result->reached, &value);
    }
    return TEMPO_OK;
}
static int tempo_budget_bound(void *opaque, tempo_bound_t *bound) {
    FastdynTempo *self = opaque;
    /* No incoming model inputs in this profile. Future guest execution can
     * still stop at this physical time, so the endpoint is deliberately open. */
    *bound = (tempo_bound_t){.tag = tempo_tag(self->time, 0), .known = 1,
                           .phase = TEMPO_PRE_EVENT};
    return TEMPO_OK;
}
static void tempo_budget_destroy(void *opaque) {
    fastdyn_tempo_free(opaque);
}
int fastdyn_tempo_open(const FastdynTempoConfig *config, FastdynTempo **out,
                       char *error, size_t capacity) {
    if (error && capacity) {
        snprintf(error, capacity, "invalid FastDyn Tempo configuration");
    }
    if (!out) {
        return TEMPO_ERR_INVALID_ARG;
    }
    *out = NULL;
    if (!config || config->abi_version != TEMPO_ABI_V2 || config->struct_size != sizeof(*config) ||
        config->reserved || !config->resolution_ns || config->resolution_ns == TEMPO_TIME_NEVER) {
        return TEMPO_ERR_INVALID_ARG;
    }
    FastdynTempo *self = calloc(1, sizeof(*self));
    if (!self) {
        if (error && capacity) {
            snprintf(error, capacity, "cannot allocate FastDyn Tempo adapter");
        }
        return TEMPO_ERR_NO_MEMORY;
    }
    int rc = fastdyn_budget_open(config->qmp_socket, config->timeout_ms, &self->client,
                                 error, capacity);
    if (rc < 0) {
        free(self);
        return rc == FASTDYN_BUDGET_MEMORY ? TEMPO_ERR_NO_MEMORY : TEMPO_ERR_UNSUPPORTED;
    }
    self->adapter = (tempo_adapter_t){TEMPO_V2_INIT(tempo_adapter_t), .name = "fastdyn-budget",
        .capabilities = {TEMPO_V2_INIT(tempo_capabilities_v2_t), .resolution = config->resolution_ns,
            .features = TEMPO_FEATURE_VARIABLE_STEP | TEMPO_FEATURE_PRE_EVENT |
                        TEMPO_FEATURE_EARLY_RETURN | TEMPO_FEATURE_OUTPUT_BOUND},
        .initialize = tempo_budget_initialize, .advance = tempo_budget_advance,
        .output_bound = tempo_budget_bound, .destroy = tempo_budget_destroy};
    if (error && capacity) {
        error[0] = 0;
    }
    *out = self;
    return TEMPO_OK;
}
const tempo_adapter_t *fastdyn_tempo_adapter(const FastdynTempo *self) {
    return self ? &self->adapter : NULL;
}
const char *fastdyn_tempo_error(const FastdynTempo *self) {
    return self ? self->error : "invalid FastDyn Tempo instance";
}
int fastdyn_tempo_statistics(const FastdynTempo *self, FastdynBudgetStatistics *out) {
    return fastdyn_budget_statistics(self ? self->client : NULL, out);
}
void fastdyn_tempo_free(FastdynTempo *self) {
    if (self) {
        fastdyn_budget_close(self->client);
        free(self);
    }
}
