"""Folio storefront and JSON API."""

import os
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
from uuid import uuid4

import bcrypt
from botocore.exceptions import BotoCoreError, ClientError
from flask import Flask, abort, jsonify, render_template, request, session
from werkzeug.exceptions import HTTPException

from store import Conflict, Store


def field(name, limit, optional=False):
    value = request.json.get(name, "")
    if (
        not isinstance(value, str)
        or len(value.strip()) > limit
        or (not optional and not value.strip())
    ):
        raise ValueError(
            f"Check {name.replace('_', ' ')} (maximum {limit} characters)."
        )
    return value.strip()


def integer(name, maximum):
    n = request.json.get(name)
    if type(n) is not int or not 0 <= n <= maximum:
        raise ValueError(f"Enter a whole number from 0 to {maximum}.")
    return n


def admin(fn):
    @wraps(fn)
    def protected(*args, **kwargs):
        if session.get("role") != "admin":
            abort(403)
        return fn(*args, **kwargs)

    return protected


def create_app(config=None):
    app = Flask(__name__)
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("HTTPS") == "true",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        MAX_CONTENT_LENGTH=32768,
    )
    app.config.update(
        config
        if config
        else {
            key: os.environ[key]
            for key in ("PRODUCTS", "ADMINS", "EVENTS", "BUCKET", "SECRET_KEY")
        }
    )
    store = Store(app.config)
    app.extensions["store"] = store

    @app.before_request
    def check_request():
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            if request.endpoint == "local_upload":
                return
            if not session.get("csrf") or not secrets.compare_digest(
                request.headers.get("X-CSRF-Token", ""), session["csrf"]
            ):
                abort(400, description="Session expired. Reload this page.")
            if not request.is_json or not isinstance(request.json, dict):
                abort(400)

    @app.after_request
    def headers(response):
        response.headers.update(
            {
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; img-src 'self' https://*.amazonaws.com; connect-src 'self' https://*.amazonaws.com; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            }
        )
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(HTTPException)
    def http_error(e):
        return jsonify(error=e.description), e.code

    @app.errorhandler(ValueError)
    def invalid(e):
        return jsonify(error=str(e)), 400

    @app.errorhandler(Conflict)
    def conflict(e):
        return jsonify(error=str(e)), 409

    @app.errorhandler(BotoCoreError)
    @app.errorhandler(ClientError)
    def unavailable(e):
        if (
            isinstance(e, ClientError)
            and e.response["Error"]["Code"] == "ConditionalCheckFailedException"
        ):
            return jsonify(error="Product changed. Refresh before editing again."), 409
        app.logger.error("Storage request failed (%s)", type(e).__name__)
        return jsonify(error="Storage unavailable. Please retry."), 503

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/")
    def index():
        session.setdefault("csrf", secrets.token_hex(24))
        return render_template(
            "index.html", csrf=session["csrf"], is_admin=session.get("role") == "admin"
        )

    def present(item):
        data = dict(item)
        data["price"] = f"{item['price']:.2f}"
        data["stock_quantity"] = int(item["stock_quantity"])
        data["image_url"] = store.image_url(data.pop("image_key", ""))
        return data

    @app.get("/api/products")
    def products():
        search = request.args.get("q", "").casefold().strip()
        category = request.args.get("category", "")
        items = [
            present(p)
            for p in store.catalogue(category)
            if search
            in (
                p["product_name"] + " " + p["description"] + " " + p["category"]
            ).casefold()
        ]
        return jsonify(sorted(items, key=lambda p: p["product_name"].casefold()))

    @app.get("/api/products/<uuid:pid>")
    def product(pid):
        return present(store.product(str(pid)) or abort(404))

    @app.post("/api/login")
    def login():
        name = field("username", 64)
        password = request.json.get("password")
        if not isinstance(password, str) or not 1 <= len(password.encode()) <= 72:
            abort(401)
        # Only the ALB can reach Gunicorn. ALB appends the client address last.
        address = (
            request.access_route[-1]
            if not app.config.get("LOCAL")
            else request.remote_addr
        )
        try:
            store.allow_login(address)
        except store.db.exceptions.ConditionalCheckFailedException:
            abort(429, description="Too many attempts. Try again in five minutes.")
        user = store.get(store.admins, {"admin_id": name})
        if user.get("role") != "admin" or not bcrypt.checkpw(
            password.encode(), user["password_hash"].encode()
        ):
            abort(401, description="Incorrect username or password.")
        session.update(role="admin", csrf=secrets.token_hex(24))
        return {"ok": True}

    @app.post("/api/logout")
    def logout():
        session.pop("role", None)
        session["csrf"] = secrets.token_hex(24)
        return {"ok": True}

    @app.post("/api/uploads")
    @admin
    def uploads():
        key, url = store.upload(field("type", 32), integer("size", 5242880))
        return {"key": key, "url": url}

    @app.post("/api/products")
    @app.put("/api/products/<uuid:pid>")
    @admin
    def save(pid=None):
        previous = field("updated_at", 64) if pid else None
        existing = (store.product(str(pid)) or abort(404)) if pid else {}
        if existing.get("updated_at") != previous:
            raise Conflict("Product changed. Refresh before saving.")
        try:
            price = Decimal(str(request.json.get("price")))
            if (
                not price.is_finite()
                or not 0 < price <= 999999
                or price != price.quantize(Decimal(".01"))
            ):
                raise InvalidOperation
        except InvalidOperation:
            raise ValueError(
                "Enter a positive price with at most two decimal places."
            ) from None
        item = {
            "product_id": str(pid or uuid4()),
            "product_name": field("product_name", 80),
            "price": price,
            "description": field("description", 800, True),
            "category": field("category", 40),
            "stock_quantity": integer("stock_quantity", 999999),
            "updated_at": datetime.now(UTC).isoformat(),
            "image_key": existing.get("image_key", ""),
        }
        if request.json.get("upload"):
            item["image_key"] = store.publish(request.json["upload"])
        store.save(item, previous)
        return present(item), 200 if pid else 201

    @app.delete("/api/products/<uuid:pid>")
    @admin
    def delete(pid):
        store.delete(str(pid), field("updated_at", 64))
        return "", 204

    @app.get("/api/cart")
    def cart():
        return jsonify(session.get("cart", {}))

    @app.put("/api/cart/<uuid:pid>")
    def change(pid):
        pid = str(pid)
        qty = integer("qty", 99)
        lines = session.get("cart", {})
        if qty:
            item = store.product(pid) or abort(404)
            if qty > item["stock_quantity"]:
                raise Conflict("Insufficient stock.")
            lines[pid] = {"qty": qty, "price": f"{item['price']:.2f}"}
            if len(lines) > 25:
                abort(400, description="A bag holds up to 25 different items.")
        else:
            lines.pop(pid, None)
        session.update(cart=lines, token=uuid4().hex)
        return jsonify(lines)

    @app.post("/api/checkout")
    def checkout():
        lines = session.get("cart")
        if not lines:
            abort(400, description="Your bag is empty.")
        token = session["token"]
        store.reserve(lines, token)
        session.pop("cart")
        session.pop("token")
        return {"reservation": token[:10].upper()}

    return app
