import hashlib
import io
import tarfile
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import boto3
import pytest
from moto import mock_aws

import lab
from local import demo
from store import Store


def test_release_manifest_and_checksum():
    digest, archive = lab.release()
    assert hashlib.sha256(archive).hexdigest() == digest
    assert lab.release() == (digest, archive)
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        assert set(bundle.getnames()) == {
            "app.py",
            "store.py",
            "templates/index.html",
            "static/shop.css",
            "static/shop.js",
        }


@mock_aws
def test_signed_upload_is_scoped():
    store = Store(
        {"BUCKET": "folio-demo", "PRODUCTS": "p", "ADMINS": "a", "EVENTS": "e"}
    )
    key, url = store.upload("image/png", 123)
    parts = urlparse(url)
    query = parse_qs(parts.query)
    assert parts.hostname == "folio-demo.s3.us-east-1.amazonaws.com"
    assert parts.path == "/" + key and key.startswith("pending/")
    assert query["X-Amz-SignedHeaders"] == ["content-length;content-type;host"]
    assert query["X-Amz-Expires"] == ["300"]
    assert store.image_url("config/signing-key") == ""


@mock_aws
def test_recovery_isolated(monkeypatch):
    app = demo("local")
    store = app.extensions["store"]
    store.s3.put_bucket_versioning(
        Bucket=store.bucket, VersioningConfiguration={"Status": "Enabled"}
    )
    before = list(store.catalogue())
    monkeypatch.setattr(
        lab, "aws", boto3.Session(region_name="us-east-1"), raising=False
    )
    lab.recovery(app.config)
    assert list(store.catalogue()) == before
    assert sorted(store.db.list_tables()["TableNames"]) == [
        "Admins",
        "Carts",
        "Products",
    ]
    assert not store.s3.list_object_versions(
        Bucket=store.bucket, Prefix="recovery/"
    ).get("Versions")


def test_reject_unrelated_stack(monkeypatch):
    cf = Mock()
    cf.describe_stacks.return_value = {"Stacks": [{"Tags": []}]}
    monkeypatch.setattr(lab, "cf", cf, raising=False)
    with pytest.raises(RuntimeError, match="unrecognised"):
        lab.down()
    cf.delete_stack.assert_not_called()


def test_down_only_deletes_compute(monkeypatch):
    cf = Mock()
    cf.describe_stacks.return_value = {"Stacks": [{"Tags": [lab.PROJECT]}]}
    monkeypatch.setattr(lab, "cf", cf, raising=False)
    apply = Mock()
    monkeypatch.setattr(lab, "deploy", apply)
    lab.down()
    cf.delete_stack.assert_called_once_with(StackName=lab.COMPUTE)
    apply.assert_called_once_with(lab.DATA, {"Origin": ""})


def test_builder_terminated_on_error(monkeypatch):
    session = Mock()
    session.client.return_value.generate_presigned_url.return_value = (
        "https://example.invalid"
    )
    monkeypatch.setattr(lab, "aws", session, raising=False)
    ec2 = Mock()
    ec2.run_instances.return_value = {"Instances": [{"InstanceId": "temporary"}]}
    ec2.get_waiter.return_value.wait.side_effect = [RuntimeError("build failed"), None]
    monkeypatch.setattr(lab, "ec2", ec2, raising=False)
    with pytest.raises(RuntimeError, match="build failed"):
        lab.bake(
            {"BuilderGroupId": "sg", "BuilderSubnet": "subnet"},
            "base",
            "script",
            "abc",
            "bucket",
        )
    ec2.terminate_instances.assert_called_once_with(InstanceIds=["temporary"])


def test_image_capture_requires_ready_signal(monkeypatch):
    session = Mock()
    s3 = session.client.return_value
    s3.generate_presigned_url.return_value = "https://example.invalid"
    s3.get_object.return_value = {"Body": io.BytesIO(b"packages")}
    ec2 = Mock()
    ec2.run_instances.return_value = {"Instances": [{"InstanceId": "builder"}]}
    monkeypatch.setattr(lab, "aws", session, raising=False)
    monkeypatch.setattr(lab, "ec2", ec2, raising=False)
    with pytest.raises(RuntimeError, match="packages"):
        lab.bake(
            {"BuilderGroupId": "sg", "BuilderSubnet": "subnet"},
            "base",
            "script",
            "test",
            "bucket",
        )
    assert [call.args[0] for call in ec2.get_waiter.call_args_list] == [
        "instance_running",
        "instance_stopped",
        "instance_terminated",
    ]
    ec2.create_image.assert_not_called()
    ec2.terminate_instances.assert_called_once_with(InstanceIds=["builder"])


def test_target_group_failover_settings():
    import yaml

    class CfnLoader(yaml.SafeLoader):
        pass

    CfnLoader.add_multi_constructor("!", lambda loader, suffix, node: None)
    tpl = yaml.load(lab.source("infra/compute.yaml"), Loader=CfnLoader)
    props = tpl["Resources"]["Targets"]["Properties"]
    attrs = {a["Key"]: a["Value"] for a in props["TargetGroupAttributes"]}
    assert props["HealthCheckIntervalSeconds"] == 5
    assert props["HealthCheckTimeoutSeconds"] == 2
    assert props["UnhealthyThresholdCount"] == 2
    assert attrs["deregistration_delay.timeout_seconds"] == "15"
    assert attrs["load_balancing.algorithm.type"] == "least_outstanding_requests"


def test_wake_fleet_resets_empty_asg(monkeypatch):
    session = Mock()
    scaling = session.client.return_value
    scaling.describe_auto_scaling_groups.return_value = {
        "AutoScalingGroups": [{"MinSize": 2, "DesiredCapacity": 2, "Instances": []}]
    }
    monkeypatch.setattr(lab, "aws", session, raising=False)
    monkeypatch.setattr(lab.time, "sleep", lambda _: None)
    lab.wake_fleet("folio-fleet")
    assert [c.kwargs for c in scaling.update_auto_scaling_group.call_args_list] == [
        {"AutoScalingGroupName": "folio-fleet", "MinSize": 0, "DesiredCapacity": 0},
        {"AutoScalingGroupName": "folio-fleet", "MinSize": 2, "DesiredCapacity": 2},
    ]
