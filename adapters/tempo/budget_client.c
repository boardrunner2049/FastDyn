#define _POSIX_C_SOURCE 200809L
#include "fastdyn/budget_client.h"

#include <errno.h>
#include <limits.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <fcntl.h>
#include <json-c/json.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#define FASTDYN_QMP_LIMIT 65536
struct FastdynBudgetClient {
    int fd, failure;
    unsigned timeout_ms;
    uint64_t sequence, granted, before;
    FastdynBudgetStatistics statistics;
    bool stopped, active;
    char input[FASTDYN_QMP_LIMIT];
    size_t used;
    char error[512];
};
static void budget_count(uint64_t *counter, uint64_t amount) {
    *counter = amount > UINT64_MAX - *counter ? UINT64_MAX : *counter + amount;
}
static int budget_fail(FastdynBudgetClient *c, int rc, const char *format, ...) {
    c->failure = rc;
    va_list args;
    va_start(args, format);
    vsnprintf(c->error, sizeof(c->error), format, args);
    va_end(args);
    return rc;
}
static int64_t budget_wall_ms(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t) < 0) {
        return -1;
    }
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}
static int budget_poll(FastdynBudgetClient *c, short events, int64_t limit) {
    for (;;) {
        int64_t now = budget_wall_ms();
        if (now < 0) {
            return budget_fail(c, FASTDYN_BUDGET_IO, "monotonic clock failed");
        }
        if (now >= limit) {
            return budget_fail(c, FASTDYN_BUDGET_TIMEOUT, "QMP operation timed out");
        }
        struct pollfd fd = {.fd = c->fd, .events = events};
        int rc = poll(&fd, 1, (int)(limit - now));
        if (rc < 0 && errno == EINTR) {
            continue;
        }
        if (rc < 0) {
            return budget_fail(c, FASTDYN_BUDGET_IO, "QMP poll: %s", strerror(errno));
        }
        if (!rc) {
            continue;
        }
        if (fd.revents & events) {
            return FASTDYN_BUDGET_OK;
        }
        return budget_fail(c, FASTDYN_BUDGET_IO, "QMP endpoint disconnected");
    }
}
static int budget_read(FastdynBudgetClient *c, int64_t limit, struct json_object **out) {
    *out = NULL;
    for (;;) {
        char *newline = memchr(c->input, '\n', c->used);
        if (newline) {
            size_t n = (size_t)(newline - c->input) + 1;
            struct json_tokener *tok = json_tokener_new_ex(32);
            if (!tok) {
                return FASTDYN_BUDGET_MEMORY;
            }
            json_tokener_set_flags(tok, JSON_TOKENER_STRICT);
            struct json_object *value = json_tokener_parse_ex(tok, c->input, (int)n);
            bool valid = json_tokener_get_error(tok) == json_tokener_success &&
                         json_object_is_type(value, json_type_object);
            json_tokener_free(tok);
            memmove(c->input, c->input + n, c->used - n);
            c->used -= n;
            if (!valid) {
                json_object_put(value);
                return budget_fail(c, FASTDYN_BUDGET_PROTOCOL, "malformed QMP JSON frame");
            }
            *out = value;
            budget_count(&c->statistics.frames_received, 1);
            return FASTDYN_BUDGET_OK;
        }
        if (c->used == sizeof(c->input)) {
            return budget_fail(c, FASTDYN_BUDGET_PROTOCOL, "QMP frame exceeds 65536 bytes");
        }
        int rc = budget_poll(c, POLLIN, limit);
        if (rc < 0) {
            return rc;
        }
        ssize_t n = recv(c->fd, c->input + c->used, sizeof(c->input) - c->used, 0);
        if (n < 0 && (errno == EINTR || errno == EAGAIN)) {
            continue;
        }
        if (n <= 0) {
            return budget_fail(c, FASTDYN_BUDGET_IO, "QMP read disconnected");
        }
        c->used += (size_t)n;
        budget_count(&c->statistics.bytes_received, (uint64_t)n);
    }
}
static int budget_event(FastdynBudgetClient *c, struct json_object *message) {
    struct json_object *event;
    if (!json_object_object_get_ex(message, "event", &event)) {
        return 0;
    }
    if (!json_object_is_type(event, json_type_string)) {
        return budget_fail(c, FASTDYN_BUDGET_PROTOCOL, "invalid QMP event name");
    }
    const char *name = json_object_get_string(event);
    if (!strcmp(name, "STOP")) {
        c->stopped = true;
    } else if (!strcmp(name, "RESUME")) {
        c->stopped = false;
    } else if (!strcmp(name, "SHUTDOWN")) {
        return budget_fail(c, FASTDYN_BUDGET_SHUTDOWN, "guest shutdown during grant");
    } else if (!strcmp(name, "RESET")) {
        return budget_fail(c, FASTDYN_BUDGET_CONTRACT, "guest reset invalidated the run epoch");
    }
    return 1;
}
static int budget_command(FastdynBudgetClient *c, const char *name,
                          const char *arguments, struct json_object **reply) {
    *reply = NULL;
    if (c->failure) {
        return c->failure;
    }
    if (c->sequence == INT64_MAX) {
        return budget_fail(c, FASTDYN_BUDGET_CONTRACT, "QMP request identity exhausted");
    }
    uint64_t id = ++c->sequence;
    char request[256];
    int written = snprintf(request, sizeof(request),
        "{\"execute\":\"%s\",\"id\":%llu%s%s}", name, (unsigned long long)id,
        arguments ? ",\"arguments\":" : "", arguments ? arguments : "");
    if (written < 0 || (size_t)written >= sizeof(request)) {
        return budget_fail(c, FASTDYN_BUDGET_PROTOCOL, "QMP request exceeds native limit");
    }
    const char *text = request;
    size_t size = (size_t)written;
    int64_t limit = budget_wall_ms() + c->timeout_ms;
    int rc = FASTDYN_BUDGET_OK;
    for (size_t sent = 0; sent < size + 1;) {
        rc = budget_poll(c, POLLOUT, limit);
        if (rc < 0) {
            break;
        }
        ssize_t n = send(c->fd, sent < size ? text + sent : "\n",
                         sent < size ? size - sent : 1, MSG_NOSIGNAL);
        if (n < 0 && (errno == EINTR || errno == EAGAIN)) {
            continue;
        }
        if (n <= 0) {
            rc = budget_fail(c, FASTDYN_BUDGET_IO, "QMP write failed");
            break;
        }
        sent += (size_t)n;
        budget_count(&c->statistics.bytes_sent, (uint64_t)n);
    }
    if (rc == FASTDYN_BUDGET_OK) {
        budget_count(&c->statistics.requests, 1);
    }
    while (rc == FASTDYN_BUDGET_OK) {
        struct json_object *message = NULL, *response_id = NULL, *value = NULL;
        rc = budget_read(c, limit, &message);
        if (rc < 0) {
            break;
        }
        int event = budget_event(c, message);
        if (event) {
            json_object_put(message);
            if (event < 0) {
                rc = event;
                break;
            }
            continue;
        }
        if (!json_object_object_get_ex(message, "id", &response_id) ||
            !json_object_is_type(response_id, json_type_int) ||
            json_object_get_int64(response_id) != (int64_t)id) {
            rc = budget_fail(c, FASTDYN_BUDGET_PROTOCOL, "QMP stale or mismatched response to %s", name);
        } else if (json_object_object_get_ex(message, "error", &value)) {
            rc = budget_fail(c, FASTDYN_BUDGET_PROTOCOL, "QMP %s: %s", name,
                             json_object_to_json_string(value));
        } else if (json_object_object_get_ex(message, "return", &value)) {
            *reply = json_object_get(value);
            json_object_put(message);
            return FASTDYN_BUDGET_OK;
        } else {
            rc = budget_fail(c, FASTDYN_BUDGET_PROTOCOL, "QMP response lacks return/error");
        }
        json_object_put(message);
    }
    return rc;
}
static int budget_decode(FastdynBudgetClient *c, struct json_object *value,
                         FastdynBudgetState *out) {
    struct json_object *current, *deadline, *exact;
    if (!json_object_is_type(value, json_type_object) ||
        !json_object_object_get_ex(value, "currenttime", &current) ||
        !json_object_object_get_ex(value, "totalbudget", &deadline) ||
        !json_object_object_get_ex(value, "exact", &exact) ||
        !json_object_is_type(current, json_type_int) ||
        !json_object_is_type(deadline, json_type_int) ||
        !json_object_is_type(exact, json_type_boolean) ||
        json_object_get_int64(current) < 0 || json_object_get_int64(deadline) < 0 ||
        json_object_get_uint64(current) > INT64_MAX || json_object_get_uint64(deadline) > INT64_MAX) {
        return budget_fail(c, FASTDYN_BUDGET_PROTOCOL, "malformed QMP budget state");
    }
    *out = (FastdynBudgetState){.current_ns = (uint64_t)json_object_get_int64(current),
        .deadline_ns = (uint64_t)json_object_get_int64(deadline),
        .exact = json_object_get_boolean(exact)};
    if (!out->exact) {
        return budget_fail(c, FASTDYN_BUDGET_CONTRACT, "guest does not provide exact budget stops");
    }
    return FASTDYN_BUDGET_OK;
}
int fastdyn_budget_query(FastdynBudgetClient *c, FastdynBudgetState *out) {
    if (!c || !out) {
        return FASTDYN_BUDGET_CONTRACT;
    }
    struct json_object *reply = NULL;
    int rc = budget_command(c, "query-budget", NULL, &reply);
    if (!rc) {
        rc = budget_decode(c, reply, out);
    }
    json_object_put(reply);
    return rc;
}
static int budget_paused(FastdynBudgetClient *c) {
    struct json_object *reply = NULL, *running = NULL, *state = NULL;
    int rc = budget_command(c, "query-status", NULL, &reply);
    if (!rc && (!json_object_is_type(reply, json_type_object) ||
        !json_object_object_get_ex(reply, "running", &running) ||
        !json_object_is_type(running, json_type_boolean) || json_object_get_boolean(running) ||
        !json_object_object_get_ex(reply, "status", &state) ||
        !json_object_is_type(state, json_type_string) ||
        (strcmp(json_object_get_string(state), "paused") && strcmp(json_object_get_string(state), "prelaunch")))) {
        rc = budget_fail(c, FASTDYN_BUDGET_CONTRACT, "guest must be paused/prelaunch before a grant");
    }
    json_object_put(reply);
    return rc;
}
int fastdyn_budget_grant(FastdynBudgetClient *c, uint64_t deadline) {
    if (!c || c->active || deadline > INT64_MAX) {
        return FASTDYN_BUDGET_CONTRACT;
    }
    int rc = budget_paused(c);
    FastdynBudgetState state;
    if (!rc) {
        rc = fastdyn_budget_query(c, &state);
    }
    if (rc < 0) {
        return rc;
    }
    if (deadline <= state.current_ns) {
        return budget_fail(c, FASTDYN_BUDGET_CONTRACT, "grant deadline must follow observed current time");
    }
    struct json_object *reply = NULL;
    char args[96];
    int written = snprintf(args, sizeof(args), "{\"deadline\":%llu}",
                           (unsigned long long)deadline);
    if (written < 0 || (size_t)written >= sizeof(args)) {
        return budget_fail(c, FASTDYN_BUDGET_PROTOCOL, "QMP deadline serialization failed");
    }
    c->stopped = false;
    c->before = state.current_ns;
    c->granted = deadline;
    rc = budget_command(c, "run-until", args, &reply);
    if (!rc) {
        rc = budget_decode(c, reply, &state);
    }
    json_object_put(reply);
    if (!rc && (state.deadline_ns != deadline || state.current_ns < c->before || state.current_ns > deadline)) {
        rc = budget_fail(c, FASTDYN_BUDGET_CONTRACT, "run-until did not install the requested absolute deadline");
    }
    c->active = rc == FASTDYN_BUDGET_OK;
    return rc;
}
int fastdyn_budget_pause(FastdynBudgetClient *c) {
    if (!c || !c->active) {
        return FASTDYN_BUDGET_CONTRACT;
    }
    struct json_object *reply = NULL;
    int rc = budget_command(c, "stop", NULL, &reply);
    json_object_put(reply);
    return rc;
}
int fastdyn_budget_wait(FastdynBudgetClient *c, FastdynBudgetState *out) {
    if (!c || !out || !c->active) {
        return FASTDYN_BUDGET_CONTRACT;
    }
    int64_t limit = budget_wall_ms() + c->timeout_ms;
    while (!c->stopped) {
        struct json_object *message = NULL;
        int rc = budget_read(c, limit, &message);
        if (rc < 0) {
            return rc;
        }
        rc = budget_event(c, message);
        json_object_put(message);
        if (rc <= 0) {
            return rc < 0 ? rc : budget_fail(c, FASTDYN_BUDGET_PROTOCOL, "unexpected QMP response while waiting for STOP");
        }
    }
    int rc = budget_paused(c);
    if (!rc) {
        rc = fastdyn_budget_query(c, out);
    }
    if (!rc && (out->current_ns < c->before || out->current_ns > c->granted ||
                 out->deadline_ns != c->granted)) {
        rc = budget_fail(c, FASTDYN_BUDGET_CONTRACT,
                         "guest reached %llu outside grant [%llu,%llu] or changed its deadline",
                         (unsigned long long)out->current_ns, (unsigned long long)c->before,
                         (unsigned long long)c->granted);
    }
    if (!rc) {
        c->active = false;
    }
    return rc;
}
int fastdyn_budget_open(const char *path, unsigned timeout_ms, FastdynBudgetClient **out,
                        char *error, size_t capacity) {
    if (error && capacity) {
        snprintf(error, capacity, "invalid native budget client configuration");
    }
    if (!out) {
        return FASTDYN_BUDGET_CONTRACT;
    }
    *out = NULL;
    struct sockaddr_un address = {.sun_family = AF_UNIX};
    if (!path || strlen(path) >= sizeof(address.sun_path) || !timeout_ms || timeout_ms > 3600000) {
        return FASTDYN_BUDGET_CONTRACT;
    }
    FastdynBudgetClient *c = calloc(1, sizeof(*c));
    if (!c) {
        if (error && capacity) {
            snprintf(error, capacity, "cannot allocate native budget client");
        }
        return FASTDYN_BUDGET_MEMORY;
    }
    c->fd = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    c->timeout_ms = timeout_ms;
    memcpy(address.sun_path, path, strlen(path) + 1);
    int rc = FASTDYN_BUDGET_OK;
    if (c->fd < 0 || connect(c->fd, (struct sockaddr *)&address, sizeof(address)) < 0) {
        rc = budget_fail(c, FASTDYN_BUDGET_IO, "connect QMP '%s': %s", path, strerror(errno));
    }
    struct json_object *reply = NULL, *greeting = NULL;
    if (!rc) {
        rc = budget_read(c, budget_wall_ms() + timeout_ms, &reply);
    }
    if (!rc && !json_object_object_get_ex(reply, "QMP", &greeting)) {
        rc = budget_fail(c, FASTDYN_BUDGET_PROTOCOL, "missing QMP greeting");
    }
    json_object_put(reply);
    reply = NULL;
    if (!rc) {
        rc = budget_command(c, "qmp_capabilities", NULL, &reply);
    }
    json_object_put(reply);
    reply = NULL;
    if (!rc) {
        rc = budget_command(c, "query-commands", NULL, &reply);
    }
    if (!rc) {
        bool found = false;
        if (json_object_is_type(reply, json_type_array)) {
            for (size_t i = 0; i < json_object_array_length(reply); i++) {
                struct json_object *name = NULL;
                if (json_object_object_get_ex(json_object_array_get_idx(reply, i), "name", &name) &&
                    json_object_is_type(name, json_type_string) && !strcmp(json_object_get_string(name), "run-until")) {
                    found = true;
                }
            }
        }
        if (!found) {
            rc = budget_fail(c, FASTDYN_BUDGET_CONTRACT, "QEMU lacks native absolute run-until; cumulative run-for is unsafe after early return");
        }
    }
    json_object_put(reply);
    if (!rc) {
        rc = budget_paused(c);
    }
    FastdynBudgetState state;
    if (!rc) {
        rc = fastdyn_budget_query(c, &state);
    }
    if (rc < 0) {
        if (error && capacity) {
            snprintf(error, capacity, "%s", c->error);
        }
        fastdyn_budget_close(c);
        return rc;
    }
    if (error && capacity) {
        error[0] = 0;
    }
    *out = c;
    return FASTDYN_BUDGET_OK;
}
const char *fastdyn_budget_error(const FastdynBudgetClient *c) {
    return c ? c->error : "invalid budget client";
}
int fastdyn_budget_statistics(const FastdynBudgetClient *c, FastdynBudgetStatistics *out) {
    if (!c || !out || out->abi_version != 1 || out->struct_size != sizeof(*out)) {
        return FASTDYN_BUDGET_CONTRACT;
    }
    *out = c->statistics;
    out->abi_version = 1;
    out->struct_size = sizeof(*out);
    return FASTDYN_BUDGET_OK;
}
void fastdyn_budget_close(FastdynBudgetClient *c) {
    if (c) {
        if (c->fd >= 0) {
            close(c->fd);
        }
        free(c);
    }
}
