import io
import re

import pytest
from moto import mock_aws
from PIL import Image

from local import demo


def token(client):
    html = client.get("/").data
    return {
        "X-CSRF-Token": re.search(b'name="csrf" content="([a-f0-9]+)"', html)[
            1
        ].decode()
    }


@pytest.fixture
def client():
    with mock_aws():
        app = demo("local-test")
        app.testing = True
        yield app.test_client()


def login(c):
    assert (
        c.post(
            "/api/login",
            headers=token(c),
            json={"username": "admin", "password": "local-test"},
        ).status_code
        == 200
    )
    return token(c)


def test_catalogue(client):
    assert client.get("/health").json == {"status": "ok"}
    page = client.get("/api/products?category=Notebooks&q=Forest").json
    assert len(page) == 1
    assert client.get(page[0]["image_url"]).mimetype == "image/svg+xml"
    assert client.get("/api/products/" + page[0]["product_id"]).json == page[0]


def test_permissions(client):
    assert client.post("/api/products", json={}).status_code == 400
    headers = token(client)
    assert client.post("/api/products", headers=headers, json={}).status_code == 403
    assert client.post("/api/uploads", headers=headers, json={}).status_code == 403
    assert (
        client.post(
            "/api/login",
            headers=headers,
            json={"username": "admin", "password": "wrong"},
        ).status_code
        == 401
    )
    signed = login(client)
    assert client.post("/api/logout", headers=signed, json={}).status_code == 200
    assert (
        client.post("/api/uploads", headers=token(client), json={}).status_code == 403
    )


def test_crud_and_media(client):
    h = login(client)
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), "orange").save(buf, format="PNG")
    data = buf.getvalue()
    signed = client.post(
        "/api/uploads", headers=h, json={"type": "image/png", "size": len(data)}
    ).json
    assert (
        client.put(signed["url"], data=data, content_type="image/png").status_code
        == 204
    )
    product = {
        "product_name": "Pen",
        "category": "Writing",
        "price": "1.50",
        "stock_quantity": 2,
        "upload": signed["key"],
    }
    created = client.post("/api/products", headers=h, json=product)
    assert created.status_code == 201
    item = created.json
    assert client.get(item["image_url"]).mimetype == "image/webp"
    url = "/api/products/" + item["product_id"]
    item["stock_quantity"] = 7
    saved = client.put(url, headers=h, json=item)
    assert saved.json["stock_quantity"] == 7
    assert client.put(url, headers=h, json=item).status_code == 409
    assert client.delete(url, headers=h, json=item).status_code == 409
    assert client.delete(url, headers=h, json=saved.json).status_code == 204
    assert client.get(url).status_code == 404


def test_validation(client):
    h = login(client)
    candidate = {
        "product_name": "Test",
        "price": "1",
        "category": "Paper",
        "stock_quantity": 0,
    }
    for change in [
        {"stock_quantity": -1},
        {"price": "NaN"},
        {"price": "1.002"},
        {"product_name": " "},
        {"upload": "config/secret.env"},
    ]:
        assert (
            client.post("/api/products", headers=h, json=candidate | change).status_code
            == 400
        )
    assert (
        client.post(
            "/api/uploads", headers=h, json={"type": "text/html", "size": 2}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/uploads", headers=h, json={"type": "image/png", "size": 5242881}
        ).status_code
        == 400
    )


def test_competing_carts_atomic_and_retry_safe(client):
    other = client.application.test_client()
    a, b = token(client), token(other)
    first, last = client.get("/api/products").json[:2]
    for shopper, h in [(client, a), (other, b)]:
        url = "/api/cart/" + last["product_id"]
        assert (
            shopper.put(
                url, headers=h, json={"qty": last["stock_quantity"]}
            ).status_code
            == 200
        )
    assert (
        client.put(
            "/api/cart/" + first["product_id"], headers=a, json={"qty": 1}
        ).status_code
        == 200
    )
    cookie = other.get_cookie("session").value
    winner = other.post("/api/checkout", headers=b, json={})
    assert winner.status_code == 200
    other.set_cookie("session", cookie)
    assert other.post("/api/checkout", headers=b, json={}).json == winner.json
    assert client.post("/api/checkout", headers=a, json={}).status_code == 409
    assert len(client.get("/api/cart").json) == 2
    assert client.get("/api/products/" + first["product_id"]).json == first
    assert client.get("/api/products/" + last["product_id"]).json["stock_quantity"] == 0


def test_bag_cannot_override_price_or_stock(client):
    p = client.get("/api/products").json[0]
    h = token(client)
    url = "/api/cart/" + p["product_id"]
    assert client.put(url, headers=h, json={"qty": -1}).status_code == 400
    assert client.put(url, headers=h, json={"qty": 99}).status_code == 409
    assert (
        client.put(url, headers=h, json={"qty": 1, "price": "0"}).json[p["product_id"]][
            "price"
        ]
        == p["price"]
    )
    h = login(client)
    p["price"] = "9.99"
    assert (
        client.put("/api/products/" + p["product_id"], headers=h, json=p).status_code
        == 200
    )
    assert client.post("/api/checkout", headers=h, json={}).status_code == 409
    assert client.put(url, headers=h, json={"qty": 0}).json == {}
