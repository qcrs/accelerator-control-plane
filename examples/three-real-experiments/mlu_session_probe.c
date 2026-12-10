#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "remote_cnrt.h"

static int fail(const char *operation, mlu_remote_context *context, int status) {
    const mlu_remote_error *error = context ? mlu_remote_last_error(context) : mlu_remote_last_connect_error();
    fprintf(stderr, "MLU_SESSION_PROBE_FAIL operation=%s status=%d", operation, status);
    if (error) fprintf(stderr, " error=%s message=%s", error->name, error->message);
    fputc('\n', stderr);
    if (context) mlu_remote_disconnect(context);
    return 1;
}

int main(int argc, char **argv) {
    const char *host = getenv("MLU_REMOTE_HOST");
    const char *port_text = getenv("MLU_REMOTE_PORT");
    unsigned long seconds = argc > 1 ? strtoul(argv[1], NULL, 10) : 20;
    unsigned long port = port_text ? strtoul(port_text, NULL, 10) : 50051;
    if (!host || !*host || port == 0 || port > 65535 || seconds == 0 || seconds > 120) {
        fprintf(stderr, "MLU_SESSION_PROBE_FAIL invalid host, port, or hold interval\n");
        return 2;
    }

    mlu_remote_context *context = mlu_remote_connect(host, (uint16_t)port);
    if (!context) return fail("connect", NULL, -1);
    uint32_t count = 0;
    int status = mlu_remote_device_count(context, &count);
    if (status != 0) return fail("device_count", context, status);
    if (count == 0) return fail("device_count_zero", context, (int)count);

    printf("MLU_SESSION_PROBE_CONNECTED=YES host=%s port=%lu deviceCount=%u holdSeconds=%lu\n",
           host, port, count, seconds);
    fflush(stdout);
    struct timespec remaining = {.tv_sec = (time_t)seconds, .tv_nsec = 0};
    while (nanosleep(&remaining, &remaining) != 0) {
        if (errno != EINTR) return fail("hold", context, errno);
    }
    mlu_remote_disconnect(context);
    puts("MLU_SESSION_PROBE_CLOSED=YES");
    return 0;
}
