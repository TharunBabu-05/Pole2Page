"""Publish a simulator scenario to AWS IoT Core, as if a sensor node had sent it.

    python tools/publish_to_iot.py main_cut_p3 --thing gridguard-node-1 --region ap-south-1

This uses your AWS credentials and the IoT data plane, so it tests the topic rule, the Lambda
function and DynamoDB. It does not test a device certificate or the device policy: a real node
connects over MQTT with its own certificate. Needs boto3 (and botocore[crt] for `aws login`).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

import boto3

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario")
    ap.add_argument("--thing", default="gridguard-node-1")
    ap.add_argument("--region", required=True)
    ap.add_argument("--delay", type=float, default=0.4, help="seconds between messages")
    args = ap.parse_args()

    run = subprocess.run([sys.executable, "-m", "pole2page", "emit", args.scenario], cwd=ROOT, capture_output=True, text=True)
    if run.returncode != 0:
        print(run.stderr, file=sys.stderr)
        return 1
    lines = [ln for ln in run.stdout.splitlines() if ln.strip()]
    endpoint = boto3.client("iot", region_name=args.region).describe_endpoint(endpointType="iot:Data-ATS")["endpointAddress"]
    data = boto3.client("iot-data", region_name=args.region, endpoint_url=f"https://{endpoint}")
    topic = f"pole2page/telemetry/{args.thing}"
    for i, line in enumerate(lines, 1):
        data.publish(topic=topic, qos=1, payload=line.encode())
        print(f"published {i}/{len(lines)} to {topic}", end="\r")
        time.sleep(args.delay)
    print(f"\npublished {len(lines)} readings from scenario {args.scenario}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
