/* Prints the JSON that the firmware library produces for a set of samples, one per line,
 * and checks the failure cases. tests/test_firmware.py feeds each printed line to the cloud's
 * validator, so the device and the cloud cannot drift apart. */
#include <stdio.h>
#include <string.h>

#include "../../firmware/pole2page_payload.h"

static int failures;

#define CHECK(cond) do { if (!(cond)) { fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #cond); failures++; } } while (0)

static p2p_sample_t healthy(void)
{
    p2p_sample_t s;

    memset(&s, 0, sizeof s);
    s.seq = 1u;
    s.uptime_ms = 1000u;
    s.voltage[0] = 14.2f; s.voltage[1] = 13.9f; s.voltage[2] = 15.1f;
    s.current[0] = 0.82f; s.current[1] = 0.80f; s.current[2] = 0.79f;
    strcpy(s.rc[0].code, "LINE_HEALTHY");
    return s;
}

static void emit(const p2p_sample_t *s)
{
    char buf[P2P_PAYLOAD_MAX];
    size_t n = p2p_format(buf, sizeof buf, s);

    CHECK(n > 0u && n == strlen(buf) && n < P2P_PAYLOAD_MAX);
    printf("%s\n", buf);
}

int main(void)
{
    p2p_sample_t s = healthy();
    char small[40];
    char buf[P2P_PAYLOAD_MAX];

    emit(&s);

    /* A main-line cut, as the Grid Guard firmware reports it. */
    s.seq = 2u;
    s.voltage[0] = 0.0f; s.current[0] = 0.0f;
    strcpy(s.rc[0].code, "MAIN_CUT_POLE3"); s.rc[0].pole = 3; s.rc[0].distance_m = 1.6f; s.rc[0].rc_time_ms = 1.9f;
    emit(&s);

    /* Channel 2 and relays. */
    s.seq = 4294967295u; s.uptime_ms = 18446744073709551615ull;
    strcpy(s.rc[1].code, "CUT_DETECTED"); s.rc[1].pole = 3; s.rc[1].distance_m = 1.067f; s.rc[1].rc_time_ms = 1.5f;
    s.relay[0] = true; s.relay[2] = true;
    emit(&s);

    /* Out-of-range values are clamped to what the cloud accepts. */
    s = healthy();
    s.voltage[1] = 5000.0f; s.current[2] = -3.0f; s.rc[0].pole = 250; s.rc[0].distance_m = 99999.0f;
    emit(&s);

    /* A corrupt code cannot break out of the JSON string. */
    s = healthy();
    strcpy(s.rc[0].code, "BAD\"},\"x\":{\"\n code");
    emit(&s);
    p2p_format(buf, sizeof buf, &s);
    CHECK(strchr(buf, '\n') == NULL);

    /* Failure cases return 0 and never write past the buffer. */
    s = healthy();
    CHECK(p2p_format(small, sizeof small, &s) == 0u && small[0] == '\0');
    CHECK(p2p_format(NULL, 10u, &s) == 0u);
    CHECK(p2p_format(buf, 0u, &s) == 0u);
    CHECK(p2p_format(buf, sizeof buf, NULL) == 0u);
    s.voltage[0] = NAN;
    CHECK(p2p_format(buf, sizeof buf, &s) == 0u);
    s = healthy();
    s.current[1] = INFINITY;
    CHECK(p2p_format(buf, sizeof buf, &s) == 0u);
    s = healthy();
    s.rc[1].distance_m = NAN;
    CHECK(p2p_format(buf, sizeof buf, &s) == 0u);

    return failures == 0 ? 0 : 1;
}
