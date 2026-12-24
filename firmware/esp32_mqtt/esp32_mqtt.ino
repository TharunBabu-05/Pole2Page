// Sends Grid Guard sensor samples to AWS IoT Core as Pole2Page telemetry (MQTT over TLS).
//
// Libraries: PubSubClient by Nick O'Leary (Library Manager). WiFiClientSecure ships with the ESP32 core.
// Setup: copy secrets.h.example to secrets.h and fill it in. See the README for the AWS side.
//
// DEMO_MODE 1 generates healthy readings and a main-line cut at pole 3 every 60 seconds, so the
// whole path can be tried with no sensors. For the real node, set DEMO_MODE to 0 and fill the sample
// from your sensor code in read_sample(): the field names follow Grid Guard's struct_message.
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <PubSubClient.h>
#include <string.h>

#include "secrets.h"
#include "../pole2page_payload.h"

#ifndef DEMO_MODE
#define DEMO_MODE 1
#endif
static const unsigned long PUBLISH_EVERY_MS = 1000;

static WiFiClientSecure tls;
static PubSubClient mqtt(tls);
static char topic[96];
static uint32_t seq = 0;

static void connect_wifi()
{
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.print("WiFi");
  while (WiFi.status() != WL_CONNECTED) {
    delay(400);
    Serial.print('.');
  }
  Serial.println(" connected");
}

static void connect_mqtt()
{
  while (!mqtt.connected()) {
    // The client id must equal the thing name: the device policy checks it.
    if (mqtt.connect(THING_NAME)) {
      Serial.println("MQTT connected");
    } else {
      Serial.printf("MQTT failed, state %d. Retrying in 5 s\n", mqtt.state());
      delay(5000);
    }
  }
}

static void read_sample(p2p_sample_t *s)
{
  memset(s, 0, sizeof *s);
  s->seq = seq;
  s->uptime_ms = millis();
#if DEMO_MODE
  const bool cut = (millis() / 1000) % 60 >= 45;  // 15 seconds out of every 60
  s->voltage[0] = cut ? 0.0f : 14.2f;
  s->voltage[1] = 13.9f;
  s->voltage[2] = 15.1f;
  s->current[0] = cut ? 0.0f : 0.82f;
  s->current[1] = 0.80f;
  s->current[2] = 0.79f;
  strcpy(s->rc[0].code, cut ? "MAIN_CUT_POLE3" : "LINE_HEALTHY");
  if (cut) {
    s->rc[0].pole = 3;
    s->rc[0].distance_m = 1.6f;
    s->rc[0].rc_time_ms = 1.9f;
  }
#else
  // Fill from the Grid Guard sender, for example:
  //   s->voltage[0] = sensorData.voltageR;  s->current[0] = sensorData.currentR;   (and Y, B)
  //   s->relay[0]   = sensorData.relay1;
  //   strncpy(s->rc[0].code, sensorData.faultTypeP1, P2P_CODE_MAX);
  //   s->rc[0].pole = sensorData.poleP1;  s->rc[0].distance_m = sensorData.distanceP1;
  //   s->rc[0].rc_time_ms = sensorData.rcTimeP1;     (and rc[1] from the P2 fields)
#endif
}

void setup()
{
  Serial.begin(115200);
  connect_wifi();
  tls.setCACert(AWS_ROOT_CA);
  tls.setCertificate(DEVICE_CERT);
  tls.setPrivateKey(DEVICE_KEY);
  mqtt.setServer(AWS_IOT_ENDPOINT, 8883);
  mqtt.setBufferSize(P2P_PAYLOAD_MAX + 64);  // PubSubClient's default of 256 bytes is too small
  snprintf(topic, sizeof topic, "pole2page/telemetry/%s", THING_NAME);
}

void loop()
{
  if (WiFi.status() != WL_CONNECTED) {
    connect_wifi();
  }
  if (!mqtt.connected()) {
    connect_mqtt();
  }
  mqtt.loop();

  static unsigned long last = 0;
  if (millis() - last >= PUBLISH_EVERY_MS) {
    last = millis();
    p2p_sample_t sample;
    char payload[P2P_PAYLOAD_MAX];
    read_sample(&sample);
    const size_t n = p2p_format(payload, sizeof payload, &sample);
    if (n == 0) {
      Serial.println("sample skipped: a value is not a finite number");
    } else if (mqtt.publish(topic, payload)) {
      seq++;
    } else {
      Serial.println("publish failed");
    }
  }
}
