/* pole2page_payload.h - format a Grid Guard sensor sample as Pole2Page telemetry JSON.
 *
 * Header-only, plain C99, no dynamic memory. Used by the ESP32 sketch and by the host test
 * (tests/c/test_payload.c), which feeds the output to the cloud's validator.
 *
 *   p2p_sample_t s = { ... };
 *   char buf[P2P_PAYLOAD_MAX];
 *   size_t n = p2p_format(buf, sizeof buf, &s);   // 0 if it did not fit or a value is not a finite number
 *
 * Phase order is R, Y, B. Fault codes are the strings the Grid Guard firmware already uses
 * (MAIN_CUT_POLE3, BRANCH_CUT_B1, CUT_DETECTED, LINE_HEALTHY, ...). Anything else in a code
 * becomes an underscore, so a corrupt string can never break the JSON.
 */
#ifndef POLE2PAGE_PAYLOAD_H
#define POLE2PAGE_PAYLOAD_H

#include <math.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#define P2P_PAYLOAD_MAX 512u
#define P2P_CODE_MAX 40u
#define P2P_LIMIT 1000.0f /* the cloud rejects voltages and currents above this */

typedef struct {
    char code[P2P_CODE_MAX + 1]; /* empty or LINE_HEALTHY when there is no fault */
    int pole;                    /* 0 to 99 */
    float distance_m;
    float rc_time_ms;
} p2p_channel_t;

typedef struct {
    uint32_t seq;
    uint64_t uptime_ms;
    float voltage[3];
    float current[3];
    bool relay[3];
    p2p_channel_t rc[2]; /* rc[0] is the P1 channel of the sensor node, rc[1] the P2 channel */
} p2p_sample_t;

static inline float p2p_clamp(float v, float high)
{
    return v < 0.0f ? 0.0f : (v > high ? high : v);
}

static inline void p2p_clean_code(char *out, const char *in)
{
    size_t i = 0;

    for (; in != NULL && in[i] != '\0' && i < P2P_CODE_MAX; i++) {
        char c = in[i];
        out[i] = ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_') ? c : '_';
    }
    out[i] = '\0';
}

static inline bool p2p_finite(float v)
{
    return isfinite(v) != 0;
}

/* Returns the number of bytes written, not counting the terminating zero, or 0 on failure. */
static inline size_t p2p_format(char *buf, size_t cap, const p2p_sample_t *s)
{
    char code[2][P2P_CODE_MAX + 1];
    int pole[2];
    float dist[2], rct[2];
    int n, i;

    if (buf == NULL || s == NULL || cap == 0u) {
        return 0;
    }
    for (i = 0; i < 3; i++) {
        if (!p2p_finite(s->voltage[i]) || !p2p_finite(s->current[i])) {
            return 0;
        }
    }
    for (i = 0; i < 2; i++) {
        if (!p2p_finite(s->rc[i].distance_m) || !p2p_finite(s->rc[i].rc_time_ms)) {
            return 0;
        }
        p2p_clean_code(code[i], s->rc[i].code);
        pole[i] = s->rc[i].pole < 0 ? 0 : (s->rc[i].pole > 99 ? 99 : s->rc[i].pole);
        dist[i] = p2p_clamp(s->rc[i].distance_m, 10000.0f);
        rct[i] = p2p_clamp(s->rc[i].rc_time_ms, 100000.0f);
    }

    n = snprintf(buf, cap,
        "{\"v\":1,\"seq\":%lu,\"uptime_ms\":%llu,"
        "\"voltage\":{\"r\":%.2f,\"y\":%.2f,\"b\":%.2f},"
        "\"current\":{\"r\":%.3f,\"y\":%.3f,\"b\":%.3f},"
        "\"relay\":{\"r\":%s,\"y\":%s,\"b\":%s},"
        "\"rc1\":{\"code\":\"%s\",\"pole\":%d,\"distance_m\":%.3f,\"rc_time_ms\":%.3f},"
        "\"rc2\":{\"code\":\"%s\",\"pole\":%d,\"distance_m\":%.3f,\"rc_time_ms\":%.3f}}",
        (unsigned long)s->seq, (unsigned long long)s->uptime_ms,
        p2p_clamp(s->voltage[0], P2P_LIMIT), p2p_clamp(s->voltage[1], P2P_LIMIT), p2p_clamp(s->voltage[2], P2P_LIMIT),
        p2p_clamp(s->current[0], P2P_LIMIT), p2p_clamp(s->current[1], P2P_LIMIT), p2p_clamp(s->current[2], P2P_LIMIT),
        s->relay[0] ? "true" : "false", s->relay[1] ? "true" : "false", s->relay[2] ? "true" : "false",
        code[0], pole[0], dist[0], rct[0], code[1], pole[1], dist[1], rct[1]);
    if (n < 0 || (size_t)n >= cap) {
        buf[0] = '\0';
        return 0;
    }
    return (size_t)n;
}

#endif /* POLE2PAGE_PAYLOAD_H */
