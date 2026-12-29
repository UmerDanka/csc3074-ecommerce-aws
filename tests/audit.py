"""Record the deployed Folio security settings, alarms and anonymous request counts."""

import collections
import gzip
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import boto3

import lab


def main():
    Path("evidence").mkdir(exist_ok=True)
    a = boto3.Session(region_name="us-east-1")
    cf = lab.cf = a.client("cloudformation")
    ec = a.client("ec2")
    cw = a.client("cloudwatch")
    asg = a.client("autoscaling")
    elb = a.client("elbv2")
    ddb = a.client("dynamodb")
    s3 = a.client("s3")
    live = lab.outputs(lab.stack(lab.COMPUTE))
    data = lab.outputs(lab.stack(lab.DATA))
    bucket = data["BUCKET"]
    res = {
        r["LogicalResourceId"]: r["PhysicalResourceId"]
        for r in cf.describe_stack_resources(StackName=lab.COMPUTE)["StackResources"]
    }
    group = asg.describe_auto_scaling_groups(AutoScalingGroupNames=[live["Group"]])[
        "AutoScalingGroups"
    ][0]
    print("Audit time", datetime.now(UTC).isoformat())
    print(
        "ASG min desired max",
        group["MinSize"],
        group["DesiredCapacity"],
        group["MaxSize"],
        "health",
        group["HealthCheckType"],
    )
    print(
        "CPU target",
        asg.describe_policies(AutoScalingGroupName=live["Group"])["ScalingPolicies"][0][
            "TargetTrackingConfiguration"
        ]["TargetValue"],
    )
    ids = [x["InstanceId"] for x in group["Instances"]]
    nodes = [
        i
        for r in ec.describe_instances(InstanceIds=ids)["Reservations"]
        for i in r["Instances"]
    ]
    for i in nodes:
        print(
            i["Placement"]["AvailabilityZone"],
            i["InstanceType"],
            i["State"]["Name"],
            "public IP",
            bool(i.get("PublicIpAddress")),
            "IMDS tokens",
            i["MetadataOptions"]["HttpTokens"],
            i["IamInstanceProfile"]["Arn"].split("/")[-1],
            "private subnet",
            i["SubnetId"] in (res["PrivateA"], res["PrivateB"]),
        )
    print(
        "EBS encrypted",
        [
            v["Encrypted"]
            for v in ec.describe_volumes(
                Filters=[{"Name": "attachment.instance-id", "Values": ids}]
            )["Volumes"]
        ],
    )
    for g in ec.describe_security_groups(GroupIds=[res["WebGroup"], res["AppGroup"]])[
        "SecurityGroups"
    ]:
        for rule in g["IpPermissions"]:
            print(
                "ALB" if g["GroupId"] == res["WebGroup"] else "App",
                "ingress",
                rule["FromPort"],
                rule["ToPort"],
                "ALB SG"
                if any(
                    p["GroupId"] == res["WebGroup"] for p in rule["UserIdGroupPairs"]
                )
                else [r["CidrIp"] for r in rule["IpRanges"]],
            )
    print(
        "Private routes",
        [
            (r.get("DestinationCidrBlock", "AWS prefix"), r["State"])
            for r in ec.describe_route_tables(RouteTableIds=[res["PrivateRoutes"]])[
                "RouteTables"
            ][0]["Routes"]
        ],
    )
    for v in ec.describe_vpc_endpoints(
        VpcEndpointIds=[res["S3Endpoint"], res["DynamoDBEndpoint"]]
    )["VpcEndpoints"]:
        print(
            v["ServiceName"],
            v["VpcEndpointType"],
            v["State"],
            "private route table",
            res["PrivateRoutes"] in v["RouteTableIds"],
        )
    print(
        "S3 versioning",
        s3.get_bucket_versioning(Bucket=bucket)["Status"],
        "BPA",
        all(
            s3.get_public_access_block(Bucket=bucket)[
                "PublicAccessBlockConfiguration"
            ].values()
        ),
        "encryption",
        s3.get_bucket_encryption(Bucket=bucket)["ServerSideEncryptionConfiguration"][
            "Rules"
        ][0]["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"],
    )
    print(
        "S3 CORS restricted to origin",
        s3.get_bucket_cors(Bucket=bucket)["CORSRules"][0]["AllowedOrigins"]
        == ["http://" + live["Host"]],
    )
    print(
        "Table TTL",
        ddb.describe_time_to_live(TableName=data["EVENTS"])["TimeToLiveDescription"],
    )
    print(
        "GSI",
        [
            (x["IndexName"], x["IndexStatus"])
            for x in ddb.describe_table(TableName=data["PRODUCTS"])["Table"][
                "GlobalSecondaryIndexes"
            ]
        ],
    )
    print(
        "Backups",
        [
            (k, len(ddb.list_backups(TableName=data[k])["BackupSummaries"]))
            for k in ("PRODUCTS", "ADMINS")
        ],
    )
    for r in elb.describe_target_health(TargetGroupArn=live["TargetArn"])[
        "TargetHealthDescriptions"
    ]:
        print("ALB", r["Target"]["Port"], r["TargetHealth"]["State"])
    for alarm in cw.describe_alarms(
        AlarmNames=[
            res[k]
            for k in ("CpuAlarm", "AvailabilityAlarm", "ErrorsAlarm", "GatewayAlarm")
        ]
    )["MetricAlarms"]:
        print(
            alarm["MetricName"],
            alarm["StateValue"],
            alarm["Threshold"],
            alarm["Period"],
            alarm["EvaluationPeriods"],
            "SNS",
            live["Topic"] in alarm["AlarmActions"],
        )
        rows = cw.describe_alarm_history(
            AlarmName=alarm["AlarmName"], HistoryItemType="StateUpdate", MaxRecords=40
        )["AlarmHistoryItems"]
        for row in reversed(rows):
            print(
                row["Timestamp"].astimezone(UTC).strftime("%H:%M:%S"),
                row["HistorySummary"],
            )
    print("ACTIVITY")
    for event in reversed(
        asg.describe_scaling_activities(
            AutoScalingGroupName=live["Group"], MaxRecords=30
        )["Activities"]
    ):
        msg = event["Cause"]
        print(
            event["StartTime"].astimezone(UTC).strftime("%H:%M:%S"),
            event["StatusCode"],
            "target tracking" if "alarm" in msg.lower() else "fleet event",
            re.findall(r"from (\d+) to (\d+)", msg),
        )
    end = datetime.now(UTC)

    def metric(ns, metric, dims, stat):
        vals = cw.get_metric_statistics(
            Namespace="AWS/" + ns,
            MetricName=metric,
            Dimensions=[{"Name": k, "Value": v} for k, v in dims.items()],
            StartTime=end - timedelta(hours=2),
            EndTime=end,
            Period=60,
            Statistics=[stat],
        )["Datapoints"]
        return {
            p["Timestamp"].astimezone(UTC).strftime("%H:%M"): round(p[stat], 4)
            for p in sorted(vals, key=lambda x: x["Timestamp"])
        }

    dims = {
        "LoadBalancer": res["Balancer"].split("loadbalancer/")[-1],
        "TargetGroup": "targetgroup/" + live["TargetArn"].split("targetgroup/")[-1],
    }
    met = {
        "CPU": metric(
            "EC2", "CPUUtilization", {"AutoScalingGroupName": live["Group"]}, "Average"
        ),
        "HTTPCode_ELB_5XX_Count": metric(
            "ApplicationELB",
            "HTTPCode_ELB_5XX_Count",
            {"LoadBalancer": dims["LoadBalancer"]},
            "Sum",
        ),
    }
    for m, s in [
        ("HealthyHostCount", "Minimum"),
        ("TargetResponseTime", "Average"),
        ("HTTPCode_Target_5XX_Count", "Sum"),
        ("RequestCount", "Sum"),
    ]:
        met[m] = metric("ApplicationELB", m, dims, s)
    for k, v in met.items():
        if v:
            print(k, "range", min(v.values()), max(v.values()), "samples", len(v))
    Path("evidence/metrics.json").write_text(json.dumps(met, indent=2))
    # The versioned bucket survives teardown. Exclude earlier load balancers.
    marker = "_" + dims["LoadBalancer"].replace("/", ".") + "_"
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="logs/")
    objects = [
        obj
        for page in pages
        for obj in page.get("Contents", [])
        if marker in obj["Key"] and obj["Key"].endswith(".gz")
    ]
    objects.sort(key=lambda obj: obj["LastModified"], reverse=True)
    print(
        "Access log files for current ALB",
        len(objects),
        "sampled",
        min(75, len(objects)),
    )
    targets = collections.Counter()
    errors = collections.Counter()
    for f in objects[:75]:
        for line in (
            gzip.decompress(s3.get_object(Bucket=bucket, Key=f["Key"])["Body"].read())
            .decode()
            .splitlines()
        ):
            fields = line.split()
            if len(fields) > 9 and fields[8].startswith("5"):
                errors[(fields[1][11:19], fields[8], fields[9])] += 1
            if len(fields) > 9 and fields[9] == "200" and "/api/products" in line:
                targets[fields[4].split(":")[0]] += 1
    print(
        "Successful product requests by distinct backend in sampled logs",
        list(targets.values()),
    )
    print("ALB 5xx by second, HTTP and backend codes", errors.most_common(12))


if __name__ == "__main__":
    main()
