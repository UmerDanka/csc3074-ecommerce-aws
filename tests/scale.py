"""Bounded, read-only Locust test against this project's own load balancer."""

import secrets
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lab

# The generator receives one short-lived upload URL and no instance profile.
BOOT = """#!/bin/bash
set -euo pipefail
shutdown -h +20
trap 'shutdown -h now' EXIT
dnf install -y python3.12 python3.12-pip
python3.12 -m venv /tmp/load
/tmp/load/bin/pip install -q locust==2.48.0
cat > /tmp/work.py <<'PY'
from locust import FastHttpUser,task,constant
class Shopper(FastHttpUser):
    wait_time=constant(0.01)
    @task
    def read(self):
        self.client.get('/api/products')
PY
/tmp/load/bin/locust --headless -f /tmp/work.py -u 20 -r 2 -t 6m --only-summary --csv /tmp/peak --host __ORIGIN__ || true
curl -fsS --retry 2 -X PUT --data-binary @/tmp/peak_stats.csv '__URL__'
"""


def stamp(*values):
    print(datetime.now(UTC).strftime("%H:%M:%S UTC"), *values, flush=True)


def main():
    Path("evidence").mkdir(exist_ok=True)
    a = lab.aws = boto3.Session(region_name=lab.REGION)
    lab.cf = a.client("cloudformation")
    ec = lab.ec2 = a.client("ec2")
    scaling = a.client("autoscaling")
    s3 = a.client("s3", config=Config(signature_version="s3v4"))
    live = lab.outputs(lab.stack(lab.COMPUTE))
    data = lab.outputs(lab.stack(lab.DATA))
    addr = {"Bucket": data["BUCKET"], "Key": "pending/peak-" + secrets.token_hex(8)}
    url = s3.generate_presigned_url("put_object", Params=addr, ExpiresIn=1200)
    origin = "http://" + live["Host"]

    def group():
        return scaling.describe_auto_scaling_groups(
            AutoScalingGroupNames=[live["Group"]]
        )["AutoScalingGroups"][0]

    before = group()
    ids = [
        i["InstanceId"]
        for i in before["Instances"]
        if i["LifecycleState"] == "InService"
    ]
    health = a.client("elbv2").describe_target_health(TargetGroupArn=live["TargetArn"])
    healthy = {
        t["Target"]["Id"]
        for t in health["TargetHealthDescriptions"]
        if t["TargetHealth"]["State"] == "healthy"
    }
    if (
        len(ids) != 2
        or healthy != set(ids)
        or before["DesiredCapacity"] != 2
        or before["MaxSize"] != 6
    ):
        raise RuntimeError("Expected both baseline nodes to be healthy")

    # Standard mode can throttle newly launched T3 nodes before they reach 65%.
    # Allow a short, metered burst on the original two nodes, then revert.
    def credits(nodes, mode):
        if not nodes:
            return
        res = ec.modify_instance_credit_specification(
            InstanceCreditSpecifications=[
                {"InstanceId": i, "CpuCredits": mode} for i in nodes
            ]
        )
        if res.get("UnsuccessfulInstanceCreditSpecifications"):
            raise RuntimeError("EC2 credit change failed")
        stamp("Set", len(nodes), "nodes to", mode)

    gen = None
    try:
        credits(ids, "unlimited")
        gen = ec.run_instances(
            ImageId=lab.base_image(),
            InstanceType="t3.small",
            MinCount=1,
            MaxCount=1,
            MetadataOptions={"HttpTokens": "required"},
            InstanceInitiatedShutdownBehavior="terminate",
            BlockDeviceMappings=[
                {
                    "DeviceName": "/dev/xvda",
                    "Ebs": {
                        "Encrypted": True,
                        "DeleteOnTermination": True,
                        "VolumeType": "gp3",
                    },
                }
            ],
            NetworkInterfaces=[
                {
                    "DeviceIndex": 0,
                    "AssociatePublicIpAddress": True,
                    "Groups": [live["BuilderGroupId"]],
                    "SubnetId": live["BuilderSubnet"],
                }
            ],
            UserData=BOOT.replace("__URL__", url).replace("__ORIGIN__", origin),
            TagSpecifications=[
                {
                    "ResourceType": "instance",
                    "Tags": [lab.PROJECT, {"Key": "Name", "Value": "folio-locust"}],
                }
            ],
        )["Instances"][0]["InstanceId"]
        stamp("Generator started, 20 shoppers, 10 ms think time, 6 minutes")
        for _ in range(39):
            g = group()
            stamp(
                "desired",
                g["DesiredCapacity"],
                "in service",
                sum(i["LifecycleState"] == "InService" for i in g["Instances"]),
            )
            try:
                stats = s3.get_object(**addr)["Body"].read().decode()
                if "Aggregated" not in stats:
                    raise RuntimeError("Unexpected generator report")
                Path("evidence/peak.csv").write_text(stats, encoding="utf8")
                stamp("Peak run complete")
                return
            except s3.exceptions.NoSuchKey:
                pass
            states = ec.describe_instances(InstanceIds=[gen])["Reservations"][0][
                "Instances"
            ]
            if states[0]["State"]["Name"] in ("shutting-down", "terminated"):
                raise RuntimeError("Generator exited without metrics")
            time.sleep(16)
        raise RuntimeError("Generator deadline reached")
    finally:
        try:
            if gen:
                ec.terminate_instances(InstanceIds=[gen])
                stamp("Generator termination requested")
        finally:
            credits(
                [
                    i["InstanceId"]
                    for i in group()["Instances"]
                    if i["InstanceId"] in ids
                ],
                "standard",
            )


if __name__ == "__main__":
    try:
        main()
    except ClientError as exc:
        raise SystemExit(
            exc.operation_name + " " + exc.response["Error"]["Code"]
        ) from None
