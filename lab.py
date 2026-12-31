"""Deploy only to the AWS Academy Learner Lab in us-east-1."""

import argparse
import gzip
import hashlib
import io
import json
import os
import secrets
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import bcrypt
import boto3
from botocore.exceptions import BotoCoreError, ClientError

from seed import seed
from store import Store, record

ROOT = Path(__file__).resolve().parent
REGION = "us-east-1"
DATA = "folio-data"
COMPUTE = "folio-compute"
PROJECT = {"Key": "Project", "Value": "CSC3074-Folio"}
ADMIN_FILE = Path.home() / ".aws" / "folio-admin.txt"


def source(name):
    return (ROOT / name).read_text(encoding="utf-8")


def release():
    # An explicit manifest keeps local credentials, tests and logs out of S3.
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as package:
        for name in (
            "app.py",
            "store.py",
            "templates/index.html",
            "static/shop.js",
            "static/shop.css",
        ):
            data = source(name).encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            package.addfile(info, io.BytesIO(data))
    archive = gzip.compress(raw.getvalue(), mtime=0)
    return hashlib.sha256(archive).hexdigest(), archive


def stack(name):
    try:
        current = cf.describe_stacks(StackName=name)["Stacks"][0]
    except ClientError as exc:
        if (
            exc.response["Error"]["Code"] == "ValidationError"
            and "does not exist" in exc.response["Error"]["Message"]
        ):
            return None
        raise
    if PROJECT not in current.get("Tags", []):
        raise RuntimeError(f"Refusing to change unrecognised stack {name}")
    return current


def outputs(state):
    return {o["OutputKey"]: o["OutputValue"] for o in state.get("Outputs", [])}


def deploy(name, params):
    template = "data" if name == DATA else "compute"
    present = stack(name)
    action = "update" if present else "create"
    print(f"{name} / {action}", flush=True)
    try:
        getattr(cf, action + "_stack")(
            StackName=name,
            TemplateBody=source(f"infra/{template}.yaml"),
            Parameters=[
                {"ParameterKey": k, "ParameterValue": v} for k, v in params.items()
            ],
            Tags=[PROJECT],
        )
    except ClientError as exc:
        if "No updates are to be performed" in exc.response["Error"]["Message"]:
            return outputs(present)
        raise
    try:
        cf.get_waiter("stack_" + action + "_complete").wait(
            StackName=name, WaiterConfig={"Delay": 10, "MaxAttempts": 120}
        )
    except BotoCoreError:
        for event in cf.describe_stack_events(StackName=name)["StackEvents"][:30]:
            if event["ResourceStatus"].endswith("FAILED"):
                print(event["LogicalResourceId"], event["ResourceStatus"])
        raise
    return outputs(stack(name))


def base_image():
    try:
        return aws.client("ssm").get_parameter(
            Name="/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
        )["Parameter"]["Value"]
    except ClientError:
        images = ec2.describe_images(
            Owners=["amazon"],
            Filters=[
                {"Name": "name", "Values": ["al2023-ami-202*-kernel-*-x86_64"]},
                {"Name": "state", "Values": ["available"]},
            ],
        )["Images"]
        return max(images, key=lambda x: x["CreationDate"])["ImageId"]


def bake(network, base, script, digest, bucket):
    print("Building encrypted AMI with a temporary t3.micro", flush=True)
    s3 = aws.client("s3", config=boto3.session.Config(signature_version="s3v4"))
    marker = {"Bucket": bucket, "Key": "pending/build-" + secrets.token_hex(12)}
    url = s3.generate_presigned_url("put_object", Params=marker, ExpiresIn=600)
    instance = ec2.run_instances(
        ImageId=base,
        InstanceType="t3.micro",
        MinCount=1,
        MaxCount=1,
        MetadataOptions={"HttpTokens": "required"},
        InstanceInitiatedShutdownBehavior="stop",
        BlockDeviceMappings=[
            {
                "DeviceName": "/dev/xvda",
                "Ebs": {
                    "VolumeType": "gp3",
                    "Encrypted": True,
                    "DeleteOnTermination": True,
                },
            }
        ],
        NetworkInterfaces=[
            {
                "AssociatePublicIpAddress": True,
                "DeviceIndex": 0,
                "Groups": [network["BuilderGroupId"]],
                "SubnetId": network["BuilderSubnet"],
            }
        ],
        TagSpecifications=[
            {
                "ResourceType": "instance",
                "Tags": [PROJECT, {"Key": "Name", "Value": "folio-builder"}],
            }
        ],
        UserData=script.replace("__RESULT_URL__", url),
    )["Instances"][0]["InstanceId"]
    ids = [instance]
    try:
        # The stopped waiter treats a newly launched, pending instance as a failure.
        ec2.get_waiter("instance_running").wait(
            InstanceIds=ids, WaiterConfig={"Delay": 5, "MaxAttempts": 60}
        )
        ec2.get_waiter("instance_stopped").wait(
            InstanceIds=ids, WaiterConfig={"Delay": 10, "MaxAttempts": 60}
        )
        # Stopped Nitro instances can return an empty EC2 console buffer.
        result = s3.get_object(**marker)["Body"].read(32)
        if result != b"ready":
            stage = (
                result.decode()
                if result in (b"install", b"packages", b"service", b"clean")
                else "unknown"
            )
            raise RuntimeError("Image build failed during " + stage)
        image = ec2.create_image(
            InstanceId=instance,
            Name=f"folio-{digest}-{int(time.time())}",
            NoReboot=True,
            TagSpecifications=[
                {
                    "ResourceType": kind,
                    "Tags": [PROJECT, {"Key": "Runtime", "Value": digest}],
                }
                for kind in ("image", "snapshot")
            ],
        )["ImageId"]
        ec2.get_waiter("image_available").wait(ImageIds=[image])
        return image
    finally:
        print("Terminating builder", flush=True)
        ec2.terminate_instances(InstanceIds=ids)
        ec2.get_waiter("instance_terminated").wait(InstanceIds=ids)


def runtime(bucket):
    script = source("infra/bake.sh").replace(
        "__PACKAGES__", source("requirements.txt").strip()
    )
    digest = hashlib.sha256(script.encode()).hexdigest()[:16]
    matches = ec2.describe_images(
        Owners=["self"],
        Filters=[
            {"Name": "tag:Project", "Values": [PROJECT["Value"]]},
            {"Name": "tag:Runtime", "Values": [digest]},
            {"Name": "state", "Values": ["available"]},
        ],
    )["Images"]
    if matches:
        print("Reusing Folio AMI")
        return max(matches, key=lambda i: i["CreationDate"])["ImageId"]
    current = stack(COMPUTE)
    base = base_image()
    network = (
        outputs(current)
        if current
        else deploy(COMPUTE, {"Bucket": bucket, "ImageId": base})
    )
    return bake(network, base, script, digest, bucket)


def initialise(store):
    if not store.get(store.admins, {"admin_id": "admin"}):
        password = secrets.token_urlsafe(22)
        ADMIN_FILE.parent.mkdir(exist_ok=True)
        if ADMIN_FILE.exists():
            password = ADMIN_FILE.read_text(encoding="utf-8").strip()
            if not 20 <= len(password.encode()) <= 72:
                raise RuntimeError("Invalid local lab password file")
        else:
            with os.fdopen(
                os.open(ADMIN_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
            ) as f:
                f.write(password)
        store.db.put_item(
            TableName=store.admins,
            Item=record(
                {
                    "admin_id": "admin",
                    "username": "admin",
                    "role": "admin",
                    "password_hash": bcrypt.hashpw(
                        password.encode(), bcrypt.gensalt()
                    ).decode(),
                }
            ),
            ConditionExpression="attribute_not_exists(admin_id)",
        )
        print("Generated a lab-only login in ~/.aws/folio-admin.txt")
    if not store.db.scan(TableName=store.products, Limit=1)["Items"]:
        seed(store)


def backup(data):
    db = aws.client("dynamodb")
    backups = {}
    for key in ("PRODUCTS", "ADMINS"):
        result = db.create_backup(
            TableName=data[key], BackupName=f"folio-{key.lower()}-{int(time.time())}"
        )
        arn = result["BackupDetails"]["BackupArn"]
        for _ in range(60):
            if (
                db.describe_backup(BackupArn=arn)["BackupDescription"]["BackupDetails"][
                    "BackupStatus"
                ]
                == "AVAILABLE"
            ):
                print(key, "backup available", flush=True)
                backups[key] = arn
                break
            time.sleep(5)
        else:
            raise RuntimeError("Backup still pending")
    return backups


def recovery(data):
    """Restore into a new table and exercise versioning on a disposable image copy."""
    store = Store(data)
    sample = next((p for p in store.catalogue() if p.get("image_key")), None)
    if not sample:
        raise RuntimeError("Recovery requires a product with an image")
    nonce = secrets.token_hex(8)
    key = f"recovery/{nonce}"
    original = store.s3.get_object(Bucket=store.bucket, Key=sample["image_key"])[
        "Body"
    ].read()
    created = store.s3.put_object(Bucket=store.bucket, Key=key, Body=original)
    if not created.get("VersionId"):
        store.s3.delete_object(Bucket=store.bucket, Key=key)
        raise RuntimeError("Bucket versioning is not active")
    try:
        marker = store.s3.delete_object(Bucket=store.bucket, Key=key)
        if not marker.get("DeleteMarker"):
            raise RuntimeError("Missing S3 delete marker")
        store.s3.delete_object(
            Bucket=store.bucket, Key=key, VersionId=marker["VersionId"]
        )
        recovered = store.s3.get_object(Bucket=store.bucket, Key=key)["Body"].read()
        if recovered != original:
            raise RuntimeError("Restored media differs")
        print("S3 version restored and compared byte for byte")
    finally:
        store.s3.delete_object(
            Bucket=store.bucket, Key=key, VersionId=created["VersionId"]
        )
    table = f"folio-recovery-{nonce}"
    arn = backup(data)["PRODUCTS"]
    store.db.restore_table_from_backup(TargetTableName=table, BackupArn=arn)
    try:
        store.db.get_waiter("table_exists").wait(TableName=table)
        if store.get(table, {"product_id": sample["product_id"]}) != sample:
            raise RuntimeError(
                "Restored product differs. Repeat without concurrent writes."
            )
        print("DynamoDB restored product matches all fields")
    finally:
        store.db.delete_table(TableName=table)
        store.db.get_waiter("table_not_exists").wait(TableName=table)


def up():
    profile = aws.client("iam").get_instance_profile(
        InstanceProfileName="LabInstanceProfile"
    )
    if "LabRole" not in [r["RoleName"] for r in profile["InstanceProfile"]["Roles"]]:
        raise RuntimeError("Learner Lab instance profile unavailable")
    cert = os.getenv("FOLIO_CERTIFICATE", "")
    domain = os.getenv("FOLIO_DOMAIN", "")
    if bool(cert) != bool(domain):
        raise RuntimeError("Set both FOLIO_CERTIFICATE and FOLIO_DOMAIN for TLS")
    old = stack(DATA)
    origin = next(
        (
            p["ParameterValue"]
            for p in (old or {}).get("Parameters", [])
            if p["ParameterKey"] == "Origin"
        ),
        "",
    )
    data = deploy(DATA, {"Origin": origin})
    store = Store(data)
    initialise(store)
    if not old:
        backup(data)
    image = runtime(store.bucket)
    digest, archive = release()
    key = "config/signing-key"
    try:
        secret = (
            store.s3.get_object(Bucket=store.bucket, Key=key)["Body"].read().decode()
        )
    except store.s3.exceptions.NoSuchKey:
        secret = secrets.token_hex(32)
        store.s3.put_object(
            Bucket=store.bucket, Key=key, Body=secret.encode(), IfNoneMatch="*"
        )
    config = {**data, "SECRET_KEY": secret}
    env = "".join(f"{k}={v}\n" for k, v in config.items())
    for name, blob in [
        (f"releases/{digest}.tar.gz", archive),
        (f"config/{digest}.env", env.encode()),
    ]:
        store.s3.put_object(
            Bucket=store.bucket, Key=name, Body=blob, ServerSideEncryption="AES256"
        )
    live = deploy(
        COMPUTE,
        {
            "Bucket": store.bucket,
            "ImageId": image,
            "Release": digest,
            "CertificateArn": cert,
        },
    )
    origin = "https://" + domain if cert else "http://" + live["Host"]
    deploy(DATA, {"Origin": origin})
    wake_fleet(live["Group"])
    print("Checking both private targets", flush=True)
    verify(live, origin)


def wake_fleet(group_name):
    """Reset ASG launch backoff if a Learner Lab pause left desired capacity empty."""
    scaling = aws.client("autoscaling")
    group = scaling.describe_auto_scaling_groups(AutoScalingGroupNames=[group_name])[
        "AutoScalingGroups"
    ][0]
    if group["DesiredCapacity"] > 0 and not group["Instances"]:
        print("Resetting paused Auto Scaling group", flush=True)
        scaling.update_auto_scaling_group(
            AutoScalingGroupName=group_name, MinSize=0, DesiredCapacity=0
        )
        time.sleep(2)
        scaling.update_auto_scaling_group(
            AutoScalingGroupName=group_name,
            MinSize=group["MinSize"],
            DesiredCapacity=group["DesiredCapacity"],
        )


def verify(live, origin):
    elb = aws.client("elbv2")
    for _ in range(36):
        targets = elb.describe_target_health(TargetGroupArn=live["TargetArn"])[
            "TargetHealthDescriptions"
        ]
        ids = [
            t["Target"]["Id"]
            for t in targets
            if t["TargetHealth"]["State"] == "healthy"
        ]
        if len(ids) >= 2:
            break
        time.sleep(10)
    else:
        raise RuntimeError("Fewer than two targets became healthy")
    nodes = [
        i
        for r in ec2.describe_instances(InstanceIds=ids)["Reservations"]
        for i in r["Instances"]
    ]
    if len({i["Placement"]["AvailabilityZone"] for i in nodes}) < 2 or any(
        i.get("PublicIpAddress")
        or i["MetadataOptions"]["HttpTokens"] != "required"
        or not i["IamInstanceProfile"]["Arn"].endswith("/LabInstanceProfile")
        for i in nodes
    ):
        raise RuntimeError("Fleet isolation, identity or AZ check failed")
    with urllib.request.urlopen(origin + "/api/products", timeout=15) as response:
        products = json.load(response)
    if not products:
        raise RuntimeError("Catalogue empty")
    url = next((p["image_url"] for p in products if p["image_url"]), None)
    if not url:
        raise RuntimeError("No image to verify")
    parsed = urllib.parse.urlsplit(url)
    bucket = outputs(stack(DATA))["BUCKET"]
    if (
        parsed.scheme != "https"
        or parsed.hostname != f"{bucket}.s3.us-east-1.amazonaws.com"
    ):
        raise RuntimeError("Unexpected media origin")
    with urllib.request.urlopen(url, timeout=15) as response:
        if not response.read(1):
            raise RuntimeError("Empty product image")
    try:
        with urllib.request.urlopen(parsed._replace(query="").geturl(), timeout=15):
            raise RuntimeError("Unsigned media access succeeded")
    except urllib.error.HTTPError as exc:
        if exc.code != 403:
            raise
    print("Private S3 image loaded. Unsigned access denied.")
    print(f"Healthy targets in two AZs. {len(products)} products. {origin}", flush=True)


def down():
    current = stack(COMPUTE)
    if current:
        print("Deleting compute and network only", flush=True)
        cf.delete_stack(StackName=COMPUTE)
        cf.get_waiter("stack_delete_complete").wait(
            StackName=COMPUTE, WaiterConfig={"Delay": 10, "MaxAttempts": 120}
        )
    if stack(DATA):
        deploy(DATA, {"Origin": ""})
    print("Compute removed. Data, backups and AMI retained.")


def main():
    global aws, ec2, cf
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=["check", "up", "verify", "backup", "recovery", "down"]
    )
    args = parser.parse_args()
    aws = boto3.Session(region_name=REGION)
    identity = aws.client("sts").get_caller_identity()
    if ":assumed-role/voclabs/" not in identity["Arn"]:
        raise RuntimeError("Expected Learner Lab voclabs identity")
    print("Learner Lab session verified in us-east-1", flush=True)
    ec2 = aws.client("ec2")
    cf = aws.client("cloudformation")
    if args.action == "check":
        for name in ("data", "compute"):
            cf.validate_template(TemplateBody=source(f"infra/{name}.yaml"))
        print("Templates validated by AWS")
    elif args.action == "up":
        up()
    elif args.action == "down":
        down()
    elif args.action == "backup":
        backup(outputs(stack(DATA)))
    elif args.action == "recovery":
        recovery(outputs(stack(DATA)))
    else:
        origin = next(
            p["ParameterValue"]
            for p in stack(DATA)["Parameters"]
            if p["ParameterKey"] == "Origin"
        )
        verify(outputs(stack(COMPUTE)), origin)


if __name__ == "__main__":
    try:
        main()
    except ClientError as exc:
        raise SystemExit(
            f"{exc.operation_name}: {exc.response['Error']['Code']}"
        ) from None
    except (BotoCoreError, OSError) as exc:
        raise SystemExit(f"Operation failed ({type(exc).__name__})") from None
