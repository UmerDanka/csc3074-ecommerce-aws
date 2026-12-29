"""Terminate one verified Folio target and measure recovery with live catalogue requests."""

import argparse
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Thread

import boto3
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lab


def stamp(*args):
    print(datetime.now(UTC).strftime("%H:%M:%S UTC"), *args, flush=True)


def drill():
    aws = boto3.Session(region_name=lab.REGION)
    lab.cf = aws.client("cloudformation")
    data = lab.stack(lab.DATA)
    origin = next(
        p["ParameterValue"] for p in data["Parameters"] if p["ParameterKey"] == "Origin"
    )
    live = lab.outputs(lab.stack(lab.COMPUTE))
    if origin != "http://" + live["Host"]:
        raise RuntimeError("Drill requires the lab ALB origin")
    elb = aws.client("elbv2")
    scaling = aws.client("autoscaling")

    def healthy():
        return {
            t["Target"]["Id"]
            for t in elb.describe_target_health(TargetGroupArn=live["TargetArn"])[
                "TargetHealthDescriptions"
            ]
            if t["TargetHealth"]["State"] == "healthy"
        }

    initial = healthy()
    group = scaling.describe_auto_scaling_groups(AutoScalingGroupNames=[live["Group"]])[
        "AutoScalingGroups"
    ][0]
    if (
        len(initial) != 2
        or group["DesiredCapacity"] != 2
        or initial != {i["InstanceId"] for i in group["Instances"]}
        or len({i["AvailabilityZone"] for i in group["Instances"]}) != 2
    ):
        raise RuntimeError(
            "Expected exactly two healthy Folio instances across two zones"
        )
    victim = group["Instances"][0]
    sample = requests.get(origin + "/api/products", timeout=10).json()

    def snapshot(products):
        return sorted(
            (p["product_id"], p["stock_quantity"], p["price"]) for p in products
        )

    assert sample
    stop = Event()
    results = []

    def probe():
        with requests.Session() as c:
            while not stop.is_set():
                try:
                    r = c.get(origin + "/api/products", timeout=4)
                    ok = r.status_code == 200 and snapshot(r.json()) == snapshot(sample)
                except (requests.RequestException, ValueError, KeyError):
                    ok = False
                results.append(ok)
                if not ok:
                    stamp("Catalogue probe failed")
                stop.wait(0.25)

    task = Thread(target=probe, daemon=True)
    task.start()
    try:
        start = time.monotonic()
        stamp(
            "Starting with 2 healthy targets. Terminating 1 in",
            victim["AvailabilityZone"],
        )
        aws.client("ec2").terminate_instances(InstanceIds=[victim["InstanceId"]])
        last = None
        while time.monotonic() - start < 600:
            ids = healthy()
            state = (len(ids), len(ids - initial))
            if last != state:
                stamp(
                    f"+{time.monotonic() - start:.1f}s",
                    state[0],
                    "healthy,",
                    state[1],
                    "new",
                )
                last = state
            if len(ids) >= 2 and victim["InstanceId"] not in ids and ids - initial:
                stamp("Replacement healthy, monitoring another 10 seconds")
                time.sleep(10)
                break
            time.sleep(4)
        else:
            raise RuntimeError("Replacement did not become healthy in ten minutes")
    finally:
        stop.set()
        task.join(6)
        stamp(len(results), "catalogue probes,", results.count(False), "failed")
    if not results or not all(results):
        raise RuntimeError("Continuity check failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--terminate-one-folio-target", action="store_true", required=True
    )
    parser.parse_args()
    drill()
