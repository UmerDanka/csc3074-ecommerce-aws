"""Replace one verified Folio target (abrupt crash or graceful drain) and measure continuity."""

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


def drill(graceful=False):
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
    raw, shopper = [], []

    def read(c):
        try:
            r = c.get(origin + "/api/products", timeout=3.5)
            return r.status_code == 200 and snapshot(r.json()) == snapshot(sample)
        except (requests.RequestException, ValueError, KeyError):
            return False

    def probe():
        # raw: single attempt. shopper: same bounded GET retry as static/shop.js.
        with requests.Session() as c:
            while not stop.is_set():
                ok = read(c)
                raw.append(ok)
                for delay in [] if ok else [0.25, 0.75, 1.5]:
                    time.sleep(delay)
                    if ok := read(c):
                        break
                shopper.append(ok)
                if not ok:
                    stamp("Shopper-visible catalogue failure")
                stop.wait(0.25)

    task = Thread(target=probe, daemon=True)
    task.start()
    try:
        start = time.monotonic()
        mode = "Draining via ASG" if graceful else "Terminating abruptly"
        stamp(f"Starting with 2 healthy targets. {mode} 1 in", victim["AvailabilityZone"])
        if graceful:
            scaling.terminate_instance_in_auto_scaling_group(
                InstanceId=victim["InstanceId"], ShouldDecrementDesiredCapacity=False
            )
        else:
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
        stamp(
            len(raw),
            "catalogue reads:",
            raw.count(False),
            "raw failures,",
            shopper.count(False),
            "shopper-visible failures",
        )
    if graceful and (not raw or not all(raw)):
        raise RuntimeError("Graceful drain dropped raw requests")
    if not shopper or not all(shopper):
        raise RuntimeError("Continuity check failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--terminate-one-folio-target", action="store_true")
    mode.add_argument("--drain-one-folio-target", action="store_true")
    args = parser.parse_args()
    drill(graceful=args.drain_one_folio_target)
