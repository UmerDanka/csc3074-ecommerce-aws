"""Isolated, in-memory demo. Use only on loopback."""

import logging
import os
import secrets

import bcrypt
from flask import Response, abort, request
from itsdangerous import BadSignature, URLSafeTimedSerializer
from moto import mock_aws

from app import create_app
from seed import seed
from store import MAX_BYTES, record


def demo(password):
    app = create_app(
        {
            "LOCAL": True,
            "SECRET_KEY": secrets.token_hex(32),
            "PRODUCTS": "Products",
            "ADMINS": "Admins",
            "EVENTS": "Carts",
            "BUCKET": "folio-local-demo",
        }
    )
    s = app.extensions["store"]
    s.s3.create_bucket(Bucket=s.bucket)
    for table, pk in [
        (s.products, "product_id"),
        (s.admins, "admin_id"),
        (s.events, "session_id"),
    ]:
        keys = [{"AttributeName": pk, "AttributeType": "S"}]
        options = {}
        if table == s.products:
            keys.append({"AttributeName": "category", "AttributeType": "S"})
            options["GlobalSecondaryIndexes"] = [
                {
                    "IndexName": "category-index",
                    "KeySchema": [{"AttributeName": "category", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ]
        s.db.create_table(
            TableName=table,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=keys,
            KeySchema=[{"AttributeName": pk, "KeyType": "HASH"}],
            **options,
        )
    s.db.put_item(
        TableName=s.admins,
        Item=record(
            {
                "admin_id": "admin",
                "username": "admin",
                "role": "admin",
                "password_hash": bcrypt.hashpw(
                    password.encode(), bcrypt.gensalt(10)
                ).decode(),
            }
        ),
    )
    seed(s)

    # Browser requests cannot reach Moto's in-process S3 interceptor.
    signer = URLSafeTimedSerializer(app.secret_key, salt="demo")
    original = s.upload

    def upload(mime, size):
        key, _ = original(mime, size)
        return key, "/local/upload/" + signer.dumps([key, mime, size])

    s.upload = upload
    s.image_url = lambda key: "/local/" + key if key.startswith("media/") else ""

    @app.get("/local/media/<name>")
    def local_media(name):
        obj = s.s3.get_object(Bucket=s.bucket, Key="media/" + name)
        return Response(obj["Body"].read(), mimetype=obj["ContentType"])

    @app.put("/local/upload/<token>")
    def local_upload(token):
        try:
            key, mime, size = signer.loads(token, max_age=300)
        except BadSignature:
            abort(403)
        request.max_content_length = MAX_BYTES
        if request.content_length != size or request.content_type != mime:
            abort(400)
        s.s3.put_object(
            Bucket=s.bucket, Key=key, Body=request.get_data(), ContentType=mime
        )
        return "", 204

    return app


if __name__ == "__main__":
    # Keep signed demo upload paths out of access logs.
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    with mock_aws():
        app = demo(os.environ.get("DEMO_PASSWORD", "folio-local"))
        print("In-memory demo on http://127.0.0.1:5050", flush=True)
        app.run(host="127.0.0.1", port=5050, threaded=False)
