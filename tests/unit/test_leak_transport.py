"""Exercise the native producer with a delayed or failed peer, without QEMU."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

HARNESS = r'''
#include "virtuals/leak_sanitizer/runtime/leak_sanitizer.c"
#include <sys/wait.h>
int virtual_artifact_path(const VirtualContext *c, const char *n, char *o, size_t z) { return -1; }
const struct qemu_plugin_capture_api *virtual_capture_api(const VirtualContext *c) { return NULL; }
int virtual_subscribe_boundary(const VirtualContext *c, const char *s, VirtualBoundaryCallback f, void *o) { return 0; }
bool heap_ledger_visit(HeapIdentity *i, HeapVisitor v, void *p) { return false; }
static bool readall(int fd, uint8_t *p, size_t n) {
    while (n) { ssize_t got = read(fd, p, n); if (got <= 0) return false; p += got; n -= got; } return true;
}
int main(int argc, char **argv) {
    int sockets[2];
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, sockets)) return 1;
    pid_t child = fork();
    if (!child) {
        close(sockets[0]);
        if (argc > 1) { if (!strcmp(argv[1], "timeout")) usleep(150000); close(sockets[1]); _exit(0); }
        for (unsigned seq = 1; seq <= 3; ++seq) {
            uint8_t length[8], data[1024], ack[32] = {0};
            if (!readall(sockets[1], length, 8) || get(length, 8) > sizeof(data) ||
                !readall(sockets[1], data, get(length, 8)) || get(data+32, 8) != seq) _exit(2);
            usleep(50000);
            put(ack, seq, 8);
            if (write(sockets[1], ack, 32) != 32) _exit(3);
        }
        uint8_t end[8];
        if (!readall(sockets[1], end, 8) || get(end, 8)) _exit(4);
        _exit(0);
    }
    close(sockets[1]);
    Leak *l = &worker;
    l->fd = sockets[0]; l->budget = 1024; l->expected = 3; l->timeout = argc > 1 && !strcmp(argv[1], "timeout") ? 50 : 1000; l->active = true;
    strcpy(l->output, "capture.json");
    for (unsigned i = 0; i < 2; ++i) l->slots[i].bytes = (uint8_t *)g_malloc(1032) + 8;
    VirtualBoundary event = {"heap_sanitizer", "completed", 1, 1, NULL, 0};
    int failed = boundary(&event, l);
    if (argc > 1) {
        if (!failed) failed = acknowledge(l) ? 0 : -1;
        close(l->fd);
        waitpid(child, NULL, 0);
        return failed && l->failed ? 0 : 5;
    }
    for (unsigned seq = 2; seq <= 3; ++seq) { event.sequence = seq; if (boundary(&event, l)) return 6; }
    if (l->peak_pending != 2 || l->pending != 2 || l->wait_ns < 20000000 || l->peak_bytes > 2048) return 7;
    leak_shutdown();
    int status;
    waitpid(child, &status, 0);
    return status || l->pending || l->failed ? 8 : 0;
}
'''


@pytest.mark.parametrize('failure', [None, 'fail', 'timeout'])
def test_native_two_slot_backpressure_and_peer_failure(tmp_path, failure):
    source = tmp_path / 'transport.c'
    source.write_text(HARNESS)
    glib = subprocess.check_output(['pkg-config', '--cflags', '--libs', 'glib-2.0'], text=True).split()
    subprocess.run(['gcc', '-std=gnu11', '-ffunction-sections', '-fdata-sections',
                    '-Wl,--gc-sections', '-I' + str(ROOT), '-I' + str(ROOT / 'include'),
                    '-I' + str(ROOT / 'third_party/common/qemu/include'), str(source),
                    *glib, '-o', str(tmp_path / 'transport')], check=True, capture_output=True)
    subprocess.run([str(tmp_path / 'transport'), *([failure] if failure else [])],
                   cwd=tmp_path, check=True, timeout=5)
