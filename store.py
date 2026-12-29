"""DynamoDB catalogue and private S3 media. One client per Gunicorn worker."""

import io
import re
import time
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.config import Config
from PIL import Image, UnidentifiedImageError

MAX_BYTES = 5 * 1024 * 1024
TYPES = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
encode = TypeSerializer().serialize
decode = TypeDeserializer().deserialize


def record(data):
    return {k: encode(v) for k, v in data.items()}


def unpack(data):
    return {k: decode(v) for k, v in data.items()}


class Conflict(Exception):
    pass


class Store:
    def __init__(self, config):
        self.products, self.admins, self.events, self.bucket = (
            config[k] for k in ("PRODUCTS", "ADMINS", "EVENTS", "BUCKET")
        )
        session = boto3.Session(region_name="us-east-1")
        self.db = session.client("dynamodb")
        self.s3 = session.client(
            "s3",
            config=Config(
                signature_version="s3v4", s3={"us_east_1_regional_endpoint": "regional"}
            ),
        )

    def get(self, table, key):
        result = self.db.get_item(TableName=table, Key=record(key), ConsistentRead=True)
        return unpack(result.get("Item", {}))

    def product(self, pid):
        return self.get(self.products, {"product_id": pid})

    def catalogue(self, category=""):
        args = {"TableName": self.products}
        method = "scan"
        if category:
            method = "query"
            args.update(
                IndexName="category-index",
                KeyConditionExpression="category = :cat",
                ExpressionAttributeValues=record({":cat": category}),
            )
        else:
            args.update(ConsistentRead=True)
        for page in self.db.get_paginator(method).paginate(**args):
            yield from map(unpack, page["Items"])

    def save(self, item, previous):
        conditions = (
            {
                "ConditionExpression": "updated_at = :version",
                "ExpressionAttributeValues": record({":version": previous}),
            }
            if previous
            else {"ConditionExpression": "attribute_not_exists(product_id)"}
        )
        self.db.put_item(TableName=self.products, Item=record(item), **conditions)

    def delete(self, pid, version):
        self.db.delete_item(
            TableName=self.products,
            Key=record({"product_id": pid}),
            ConditionExpression="updated_at = :v",
            ExpressionAttributeValues=record({":v": version}),
        )

    def allow_login(self, address):
        now = int(time.time())
        self.db.update_item(
            TableName=self.events,
            Key=record({"session_id": f"login:{address}:{now // 300}"}),
            UpdateExpression="SET expires_at=:ttl ADD attempts :one",
            ConditionExpression="attribute_not_exists(attempts) OR attempts < :limit",
            ExpressionAttributeValues=record(
                {":ttl": now + 600, ":one": 1, ":limit": 12}
            ),
        )

    def reserve(self, cart, token):
        # The marker and all lines commit together, including on simultaneous retries.
        marker = {"session_id": "checkout:" + token}
        writes = [
            {
                "Put": {
                    "TableName": self.events,
                    "Item": record(
                        {
                            **marker,
                            "items": cart,
                            "expires_at": int(time.time()) + 86400,
                        }
                    ),
                    "ConditionExpression": "attribute_not_exists(session_id)",
                }
            }
        ]
        now = datetime.now(UTC).isoformat()
        for pid, line in cart.items():
            writes.append(
                {
                    "Update": {
                        "TableName": self.products,
                        "Key": record({"product_id": pid}),
                        "UpdateExpression": "SET stock_quantity=stock_quantity-:q, updated_at=:now",
                        "ConditionExpression": "attribute_exists(product_id) AND stock_quantity >= :q AND price = :price",
                        "ExpressionAttributeValues": record(
                            {
                                ":q": line["qty"],
                                ":price": Decimal(line["price"]),
                                ":now": now,
                            }
                        ),
                    }
                }
            )
        try:
            self.db.transact_write_items(TransactItems=writes)
        except self.db.exceptions.TransactionCanceledException as exc:
            if self.get(self.events, marker).get("items") == cart:
                return
            if not any(
                x.get("Code") in ("ConditionalCheckFailed", "TransactionConflict")
                for x in exc.response.get("CancellationReasons", [])
            ):
                raise
            raise Conflict(
                "Stock or pricing changed. Review your bag and update affected items."
            ) from exc

    def upload(self, mime, size):
        if mime not in TYPES or not 0 < size <= MAX_BYTES:
            raise ValueError("Choose a JPEG, PNG or WebP up to 5 MB.")
        key = "pending/" + uuid4().hex
        return key, self.s3.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ContentType": mime,
                "ContentLength": size,
            },
            ExpiresIn=300,
        )

    def publish(self, key):
        if not isinstance(key, str) or not re.fullmatch(r"pending/[a-f0-9]{32}", key):
            raise ValueError("Invalid upload.")
        try:
            obj = self.s3.get_object(Bucket=self.bucket, Key=key)
            if obj["ContentLength"] > MAX_BYTES:
                raise ValueError("Image exceeds 5 MB.")
            with Image.open(
                io.BytesIO(obj["Body"].read()), formats=list(TYPES.values())
            ) as img:
                if (
                    img.format != TYPES.get(obj["ContentType"])
                    or img.width * img.height > 16000000
                ):
                    raise ValueError("Invalid image or resolution above 16 MP.")
                img.thumbnail((1600, 1600))
                data = io.BytesIO()
                img.convert("RGBA").save(data, format="WEBP", quality=88)
        except (
            UnidentifiedImageError,
            Image.DecompressionBombError,
            OSError,
            self.s3.exceptions.NoSuchKey,
        ) as exc:
            raise ValueError("Image missing or unreadable.") from exc
        final = "media/" + uuid4().hex + ".webp"
        self.s3.put_object(
            Bucket=self.bucket,
            Key=final,
            Body=data.getvalue(),
            ContentType="image/webp",
        )
        return final

    def image_url(self, key):
        if not key.startswith("media/"):
            return ""
        return self.s3.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=600
        )
