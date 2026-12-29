"""Run the disposable product scenario against Folio on AWS with Chrome."""

import atexit
import re
import secrets
import sys
import time
from pathlib import Path

import bcrypt

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import boto3
import requests
from playwright.sync_api import sync_playwright

import lab


def main():
    Path("evidence").mkdir(exist_ok=True)
    lab.cf = boto3.client("cloudformation", region_name="us-east-1")
    host = "http://" + lab.outputs(lab.stack(lab.COMPUTE))["Host"]
    out = Path("evidence")

    def line(name, *args):
        print(datetime.now(UTC).strftime("%H:%M:%S"), name, *args, flush=True)

    def test(resp, status):
        if resp.status_code != status:
            raise ValueError(f"HTTP {resp.status_code} (expected {status})")
        return resp

    def client():
        c = requests.Session()
        csrf = re.search(
            'name="csrf" content="(.*?)"', test(c.get(host + "/", timeout=15), 200).text
        )[1]
        c.headers.update({"X-CSRF-Token": csrf})
        return c

    def jsonsend(c, method, path, data, expected=200):
        return test(c.request(method, host + path, json=data, timeout=20), expected)

    line("AWS browser and API tests", host)
    with sync_playwright() as browser:
        chrome = browser.chromium.launch(channel="chrome", headless=True)
        page = chrome.new_page(viewport={"width": 1360, "height": 900})
        page.goto(host, wait_until="networkidle")
        page.wait_for_selector(".tile img")
        page.wait_for_function(
            "Array.from(document.querySelectorAll('.tile img')).every(i=>i.naturalWidth>0)"
        )
        page.screenshot(path=str(out / "catalogue.png"))
        page.locator(".tile img").first.screenshot(path=str(out / "cover.png"))
        page.locator(".tile").first.click()
        page.locator("#panel").wait_for()
        page.wait_for_timeout(500)
        page.locator("#panel").screenshot(path=str(out / "detail.png"))
        page.locator("#body [data-add]").click()
        page.locator("#bag").click()
        page.locator("#checkout").wait_for()
        page.locator("#panel").screenshot(path=str(out / "bag.png"))
        page.reload(wait_until="networkidle")
        assert page.inner_text("#count") == "1"
        line("PASS images displayed, detail and bag survive reload")

        # Inject failures only in this browser. The fourth read reaches AWS.
        errors = [502, 503, 504]
        page.route(
            "**/api/products",
            lambda route: route.fulfill(status=errors.pop(0), body="Gateway error"),
            times=3,
        )
        page.reload()
        page.locator(".tile").first.wait_for()
        assert not errors
        writes = []

        def fail_write(route):
            writes.append(route.request.method)
            route.fulfill(status=502, body="Gateway error")

        page.route("**/api/cart/*", fail_write)
        page.locator(".add").first.click()
        page.get_by_text("Request interrupted.", exact=False).wait_for()
        assert writes == ["PUT"] and page.inner_text("#count") == "1"
        line("PASS simulated 502/503/504 recovered on read, failed bag PUT sent once")
        chrome.close()
    admin = client()
    jsonsend(admin, "POST", "/api/products", {}, 403)
    test(requests.post(host + "/api/uploads", json={}, timeout=15), 400)
    line("PASS anonymous write 403, missing CSRF token 400")

    admin_table = boto3.resource("dynamodb", region_name="us-east-1").Table(
        lab.outputs(lab.stack(lab.DATA))["ADMINS"]
    )
    temp_user = "exercise-" + secrets.token_hex(6)
    pw = secrets.token_urlsafe(23)
    admin_table.put_item(
        Item={
            "admin_id": temp_user,
            "username": temp_user,
            "role": "admin",
            "password_hash": bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode(),
        },
        ConditionExpression="attribute_not_exists(admin_id)",
    )
    atexit.register(admin_table.delete_item, Key={"admin_id": temp_user})
    jsonsend(
        admin,
        "POST",
        "/api/login",
        {"username": temp_user, "password": pw},
    )
    admin.headers["X-CSRF-Token"] = re.search(
        'name="csrf" content="(.*?)"', admin.get(host + "/", timeout=15).text
    )[1]
    data = (out / "cover.png").read_bytes()
    sign = jsonsend(
        admin, "POST", "/api/uploads", {"type": "image/png", "size": len(data)}
    ).json()
    cors = test(
        requests.options(
            sign["url"],
            headers={
                "Origin": host,
                "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": "content-type",
            },
            timeout=10,
        ),
        200,
    )
    assert cors.headers["Access-Control-Allow-Origin"] == host
    test(
        requests.put(
            sign["url"],
            data=data,
            headers={"Content-Type": "image/png", "Origin": host},
            timeout=20,
        ),
        200,
    )
    line("PASS staff login, restricted CORS, signed S3 upload")
    p = jsonsend(
        admin,
        "POST",
        "/api/products",
        {
            "product_name": "Test notebook",
            "price": "4.75",
            "category": "Lab",
            "stock_quantity": 2,
            "upload": sign["key"],
        },
        201,
    ).json()
    path = "/api/products/" + p["product_id"]
    try:
        assert (
            test(requests.get(p["image_url"], timeout=15), 200).headers["Content-Type"]
            == "image/webp"
        )
        test(requests.get(p["image_url"].split("?")[0], timeout=15), 403)
        p["stock_quantity"] = 1
        jsonsend(admin, "PUT", path, p).json()
        jsonsend(admin, "PUT", path, p, 409)
        time.sleep(1)
        assert any(
            i["product_id"] == p["product_id"]
            for i in admin.get(
                host + "/api/products?category=Lab&q=notebook", timeout=12
            ).json()
        )
        line(
            "PASS create, WebP download, anonymous S3 403, search with category, stock 2 to 1, stale edit 409"
        )
        carts = [client(), client()]
        for c in carts:
            jsonsend(c, "PUT", "/api/cart/" + p["product_id"], {"qty": 1})

        def buy(c):
            return c.post(host + "/api/checkout", json={}, timeout=15)

        # Reuse the original signed bag, as if the successful response was lost.
        original = [c.cookies.copy() for c in carts]
        with ThreadPoolExecutor(2) as pool:
            receipts = list(pool.map(buy, carts))
        statuses = [r.status_code for r in receipts]
        codes = sorted(statuses)
        assert codes == [200, 409], codes
        winner = statuses.index(200)
        carts[winner].cookies = original[winner]
        replay = test(buy(carts[winner]), 200)
        assert replay.json()["reservation"] == receipts[winner].json()["reservation"]
        line("PASS checkout replay returned the original reservation")
        remaining = test(admin.get(host + path, timeout=12), 200).json()[
            "stock_quantity"
        ]
        line("Two concurrent reservations for one unit", codes, "remaining", remaining)
        assert remaining == 0
    finally:
        record = admin.get(host + path, timeout=12).json()
        jsonsend(admin, "DELETE", path, record, 204)
        test(admin.get(host + path, timeout=12), 404)
        line("PASS delete test item and confirm 404")
    line("Functional checks complete")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions must be enabled")
    try:
        main()
    except requests.RequestException as e:
        raise SystemExit("Request failed: " + type(e).__name__) from None
