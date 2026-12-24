"""The firmware library is compiled and run on the PC, and its output is fed to the cloud's validator."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import ROOT

from pole2page.telemetry import parse_telemetry

GCC = shutil.which("gcc")
GXX = shutil.which("g++")
FLAGS = ["-std=c99", "-Wall", "-Wextra", "-Wpedantic", "-Wshadow", "-Werror"]

STUB = """\
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <math.h>
typedef int wl_status_t;
#define WL_CONNECTED 3
#define WIFI_STA 1
struct WiFiClass { void mode(int); void begin(const char *, const char *); wl_status_t status(); } extern WiFi;
void delay(unsigned long);
unsigned long millis();
struct HardwareSerial { void begin(unsigned long); void print(char); void print(const char *); void println(const char *); int printf(const char *, ...) __attribute__((format(printf, 2, 3))); } extern Serial;
"""
WIFI_CLIENT = """\
#pragma once
#include "Arduino.h"
struct WiFiClientSecure { void setCACert(const char *); void setCertificate(const char *); void setPrivateKey(const char *); };
"""
PUBSUB = """\
#pragma once
#include "Arduino.h"
#include "WiFiClientSecure.h"
struct PubSubClient {
  explicit PubSubClient(WiFiClientSecure &);
  PubSubClient &setServer(const char *, uint16_t);
  bool setBufferSize(uint16_t);
  bool connected();
  bool connect(const char *);
  int state();
  bool loop();
  bool publish(const char *, const char *);
};
"""


@pytest.mark.skipif(GCC is None, reason="gcc not installed")
def test_every_sample_the_firmware_formats_is_accepted_by_the_cloud(tmp_path):
    exe = tmp_path / "payload.exe"
    subprocess.run([GCC, *FLAGS, str(ROOT / "tests" / "c" / "test_payload.c"), "-o", str(exe), "-lm"],
                   check=True, capture_output=True, text=True)
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    lines = run.stdout.splitlines()
    assert len(lines) == 5
    readings = [parse_telemetry(line, thing="gridguard-node-1", received_ms=1_767_225_600_000) for line in lines]

    healthy, cut, wide, clamped, sanitized = readings
    assert healthy.rc1.code == "LINE_HEALTHY" and healthy.voltage == {"r": 14.2, "y": 13.9, "b": 15.1}
    assert cut.rc1.code == "MAIN_CUT_POLE3" and cut.rc1.pole == 3 and cut.rc1.distance_m == 1.6 and cut.current["r"] == 0.0
    assert wide.seq == 4294967295 and wide.uptime_ms == 18446744073709551615 and wide.rc2.code == "CUT_DETECTED"
    assert wide.relay == {"r": True, "y": False, "b": True}
    assert clamped.voltage["y"] == 1000.0 and clamped.current["b"] == 0.0 and clamped.rc1.pole == 99 and clamped.rc1.distance_m == 10000.0
    assert sanitized.rc1.code == "BAD" + "_" * 15              # quotes, braces, newline, space and lowercase all became "_"
    assert json.loads(lines[4])["rc1"]["code"] == sanitized.rc1.code and set(json.loads(lines[4])) == {
        "v", "seq", "uptime_ms", "voltage", "current", "relay", "rc1", "rc2"}


@pytest.mark.skipif(GXX is None, reason="g++ not installed")
def test_the_header_compiles_as_cpp(tmp_path):
    (tmp_path / "use.cpp").write_text(
        '#include "pole2page_payload.h"\n'
        "int main() { p2p_sample_t s = {}; char b[P2P_PAYLOAD_MAX]; return p2p_format(b, sizeof b, &s) > 0 ? 0 : 1; }\n",
        encoding="utf-8")
    subprocess.run([GXX, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsyntax-only", "-I", str(ROOT / "firmware"),
                    str(tmp_path / "use.cpp")], check=True, capture_output=True, text=True)


@pytest.mark.skipif(GXX is None, reason="g++ not installed")
def test_the_sketch_compiles_against_a_stub_of_the_arduino_api(tmp_path):
    work = tmp_path / "work"
    (work / "esp32_mqtt").mkdir(parents=True)
    for name, text in (("Arduino.h", STUB), ("WiFi.h", '#include "Arduino.h"\n'), ("WiFiClientSecure.h", WIFI_CLIENT),
                       ("PubSubClient.h", PUBSUB)):
        (work / "esp32_mqtt" / name).write_text(text, encoding="utf-8")
    shutil.copy(ROOT / "firmware" / "pole2page_payload.h", work / "pole2page_payload.h")
    shutil.copy(ROOT / "firmware" / "esp32_mqtt" / "secrets.h.example", work / "esp32_mqtt" / "secrets.h")
    sketch = (ROOT / "firmware" / "esp32_mqtt" / "esp32_mqtt.ino").read_text(encoding="utf-8")
    (work / "esp32_mqtt" / "sketch.cpp").write_text(sketch, encoding="utf-8")
    for demo in (1, 0):
        subprocess.run([GXX, "-std=gnu++17", "-Wall", "-Wextra", "-Werror", "-fsyntax-only", f"-DDEMO_MODE={demo}",
                        "-I", str(work / "esp32_mqtt"), str(work / "esp32_mqtt" / "sketch.cpp")],
                       check=True, capture_output=True, text=True)


def test_the_example_secrets_file_has_no_real_credentials_and_is_ignored_when_copied():
    text = (ROOT / "firmware" / "esp32_mqtt" / "secrets.h.example").read_text(encoding="utf-8")
    assert "paste" in text and "BEGIN RSA PRIVATE KEY" in text and "MII" not in text
    assert "secrets.h" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
