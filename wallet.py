"""A small, durable wallet API implemented with Python's standard library."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit


MAX_BODY_BYTES = 16_384
MAX_AMOUNT_PAISE = 9_000_000_000_000_000
ACCOUNT_ID_RE = re.compile(r"^[0-9a-f]{32}$")

OPENAPI_SPEC: dict[str, Any] = {
    "openapi": "3.0.3",
    "info": {"title": "Small Wallet API", "version": "1.0.0", "description": "Create accounts, deposit paise, transfer funds, and read balances."},
    "servers": [{"url": "http://127.0.0.1:8000", "description": "Local development server"}],
    "tags": [{"name": "Accounts"}, {"name": "Transfers"}],
    "paths": {
        "/accounts": {"post": {"tags": ["Accounts"], "summary": "Create an account", "requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "additionalProperties": False}}}}, "responses": {"201": {"description": "Account created", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Balance"}}}}, "400": {"$ref": "#/components/responses/ApiError"}}}},
        "/accounts/{account_id}/deposits": {"post": {"tags": ["Accounts"], "summary": "Deposit paise into an account", "parameters": [{"$ref": "#/components/parameters/AccountId"}], "requestBody": {"$ref": "#/components/requestBodies/Amount"}, "responses": {"200": {"description": "Deposit completed", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Balance"}}}}, "400": {"$ref": "#/components/responses/ApiError"}, "404": {"$ref": "#/components/responses/ApiError"}, "409": {"$ref": "#/components/responses/ApiError"}}}},
        "/accounts/{account_id}/balance": {"get": {"tags": ["Accounts"], "summary": "Read an account balance", "parameters": [{"$ref": "#/components/parameters/AccountId"}], "responses": {"200": {"description": "Current balance", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Balance"}}}}, "404": {"$ref": "#/components/responses/ApiError"}}}},
        "/transfers": {"post": {"tags": ["Transfers"], "summary": "Transfer funds between accounts", "parameters": [{"name": "Idempotency-Key", "in": "header", "required": False, "description": "Optional retry key. Repeating the same key and payload returns the original result.", "schema": {"type": "string", "minLength": 1, "maxLength": 255}}], "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/TransferRequest"}}}}, "responses": {"200": {"description": "Transfer completed", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/TransferResult"}}}}, "400": {"$ref": "#/components/responses/ApiError"}, "404": {"$ref": "#/components/responses/ApiError"}, "409": {"description": "Insufficient funds or idempotency key reused", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiError"}}}}}}},
    },
    "components": {
        "parameters": {"AccountId": {"name": "account_id", "in": "path", "required": True, "schema": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}},
        "requestBodies": {"Amount": {"required": True, "content": {"application/json": {"schema": {"type": "object", "required": ["amount_paise"], "additionalProperties": False, "properties": {"amount_paise": {"type": "integer", "minimum": 1, "maximum": MAX_AMOUNT_PAISE, "description": "Amount in paise."}}}}}}},
        "schemas": {
            "Balance": {"type": "object", "required": ["account_id", "balance_paise"], "properties": {"account_id": {"type": "string"}, "balance_paise": {"type": "integer", "minimum": 0},}},
            "TransferRequest": {"type": "object", "required": ["from_account_id", "to_account_id", "amount_paise"], "additionalProperties": False, "properties": {"from_account_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}, "to_account_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}, "amount_paise": {"type": "integer", "minimum": 1, "maximum": MAX_AMOUNT_PAISE}}},
            "TransferResult": {"type": "object", "required": ["from_account_id", "to_account_id", "amount_paise", "status"], "properties": {"from_account_id": {"type": "string"}, "to_account_id": {"type": "string"}, "amount_paise": {"type": "integer"}, "status": {"type": "string", "enum": ["completed"]}}},
            "ApiError": {"type": "object", "required": ["error"], "properties": {"error": {"type": "object", "required": ["code", "message"], "properties": {"code": {"type": "string"}, "message": {"type": "string"}}}}},
        },
        "responses": {"ApiError": {"description": "Request failed", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiError"}}}}},
    },
}

SWAGGER_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Small Wallet API · Swagger UI</title>
<link rel="stylesheet" href="https://unpkg.com/swagger-ui-dist@5.11.0/swagger-ui.css">
<style>body{margin:0;background:#fafafa}</style></head><body>
<div id="swagger-ui"></div>
<script src="https://unpkg.com/swagger-ui-dist@5.11.0/swagger-ui-bundle.js" crossorigin></script>
<script>window.onload=()=>{window.ui=SwaggerUIBundle({url:'/openapi.json',dom_id:'#swagger-ui',deepLinking:true,validatorUrl:null});};</script>
</body></html>"""


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class WalletStore:
    """SQLite-backed storage. Each operation owns its connection and transaction."""

    def __init__(self, database_path: str = "wallet.sqlite3"):
        self.database_path = database_path
        if database_path != ":memory:":
            parent = os.path.dirname(os.path.abspath(database_path))
            os.makedirs(parent, exist_ok=True)
        self._memory_uri = f"file:wallet-{uuid.uuid4().hex}?mode=memory&cache=shared"
        self._uri = database_path == ":memory:"
        self._dsn = self._memory_uri if self._uri else database_path
        self._keeper = self._connect() if self._uri else None
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._dsn, timeout=10, isolation_level=None, uri=self._uri)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as db:
            if not self._uri:
                db.execute("PRAGMA journal_mode = WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY,
                    balance_paise INTEGER NOT NULL DEFAULT 0 CHECK(balance_paise >= 0)
                );
                CREATE TABLE IF NOT EXISTS idempotency_keys (
                    key TEXT PRIMARY KEY,
                    from_account TEXT NOT NULL,
                    to_account TEXT NOT NULL,
                    amount_paise INTEGER NOT NULL,
                    status INTEGER NOT NULL,
                    response_json TEXT NOT NULL
                );
            """)

    @staticmethod
    def _account_id(value: str) -> str:
        if not ACCOUNT_ID_RE.fullmatch(value):
            raise ApiError(404, "account_not_found", "Account was not found.")
        return value

    @staticmethod
    def _ensure_account(db: sqlite3.Connection, account_id: str) -> None:
        if db.execute("SELECT 1 FROM accounts WHERE id = ?", (account_id,)).fetchone() is None:
            raise ApiError(404, "account_not_found", "Account was not found.")

    def create_account(self) -> dict[str, Any]:
        account_id = uuid.uuid4().hex
        with self._connection() as db:
            db.execute("INSERT INTO accounts(id, balance_paise) VALUES (?, 0)", (account_id,))
        return {"account_id": account_id, "balance_paise": 0}

    def balance(self, account_id: str) -> dict[str, Any]:
        account_id = self._account_id(account_id)
        with self._connection() as db:
            row = db.execute("SELECT balance_paise FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if row is None:
            raise ApiError(404, "account_not_found", "Account was not found.")
        return {"account_id": account_id, "balance_paise": row["balance_paise"]}

    def deposit(self, account_id: str, amount: int) -> dict[str, Any]:
        account_id = self._account_id(account_id)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._ensure_account(db, account_id)
            current = db.execute("SELECT balance_paise FROM accounts WHERE id = ?", (account_id,)).fetchone()["balance_paise"]
            if current > MAX_AMOUNT_PAISE - amount:
                raise ApiError(409, "balance_limit_exceeded", "Deposit would exceed the maximum supported balance.")
            db.execute("UPDATE accounts SET balance_paise = balance_paise + ? WHERE id = ?", (amount, account_id))
            row = db.execute("SELECT balance_paise FROM accounts WHERE id = ?", (account_id,)).fetchone()
            db.commit()
        return {"account_id": account_id, "balance_paise": row["balance_paise"]}

    def transfer(self, source: str, destination: str, amount: int, key: str | None) -> tuple[int, dict[str, Any]]:
        source, destination = self._account_id(source), self._account_id(destination)
        if source == destination:
            raise ApiError(400, "same_account", "Source and destination accounts must differ.")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if key:
                previous = db.execute("SELECT * FROM idempotency_keys WHERE key = ?", (key,)).fetchone()
                if previous:
                    if (previous["from_account"], previous["to_account"], previous["amount_paise"]) != (source, destination, amount):
                        raise ApiError(409, "idempotency_key_reused", "This idempotency key was already used for a different transfer.")
                    db.commit()
                    return previous["status"], json.loads(previous["response_json"])

            self._ensure_account(db, source)
            self._ensure_account(db, destination)
            row = db.execute("SELECT balance_paise FROM accounts WHERE id = ?", (source,)).fetchone()
            if row["balance_paise"] < amount:
                status = 409
                result = {"error": {"code": "insufficient_funds", "message": "Transfer would make the source balance negative."}}
            else:
                destination_balance = db.execute("SELECT balance_paise FROM accounts WHERE id = ?", (destination,)).fetchone()["balance_paise"]
                if destination_balance > MAX_AMOUNT_PAISE - amount:
                    raise ApiError(409, "balance_limit_exceeded", "Transfer would exceed the destination's maximum supported balance.")
                db.execute("UPDATE accounts SET balance_paise = balance_paise - ? WHERE id = ?", (amount, source))
                db.execute("UPDATE accounts SET balance_paise = balance_paise + ? WHERE id = ?", (amount, destination))
                status = 200
                result = {"from_account_id": source, "to_account_id": destination, "amount_paise": amount, "status": "completed"}
            if key:
                db.execute("INSERT INTO idempotency_keys(key, from_account, to_account, amount_paise, status, response_json) VALUES (?, ?, ?, ?, ?, ?)",
                           (key, source, destination, amount, status, json.dumps(result, separators=(",", ":"))))
            db.commit()
        return status, result


def _positive_amount(value: Any) -> int:
    # bool is an int subclass; reject it explicitly. Floats and numeric strings are also invalid.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(400, "invalid_amount", "amount_paise must be a positive integer.")
    if value <= 0 or value > MAX_AMOUNT_PAISE:
        raise ApiError(400, "invalid_amount", f"amount_paise must be between 1 and {MAX_AMOUNT_PAISE}.")
    return value


def make_handler(store: WalletStore):
    class WalletHandler(BaseHTTPRequestHandler):
        server_version = "WalletAPI/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            # Keep request logs useful without leaking request bodies or idempotency keys.
            super().log_message(fmt, *args)

        def _send(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, status: int, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json_body(self) -> dict[str, Any]:
            content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type != "application/json":
                raise ApiError(415, "unsupported_media_type", "Content-Type must be application/json.")
            raw_length = self.headers.get("Content-Length")
            try:
                length = int(raw_length or "")
            except ValueError:
                raise ApiError(400, "invalid_content_length", "A valid Content-Length header is required.")
            if length < 0 or length > MAX_BODY_BYTES:
                raise ApiError(413, "payload_too_large", f"Request body must be at most {MAX_BODY_BYTES} bytes.")
            try:
                value = json.loads(self.rfile.read(length))
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise ApiError(400, "invalid_json", "Request body must contain valid JSON.")
            if not isinstance(value, dict):
                raise ApiError(400, "invalid_body", "Request body must be a JSON object.")
            return value

        def _required(self, data: dict[str, Any], name: str) -> Any:
            if name not in data:
                raise ApiError(400, "missing_field", f"{name} is required.")
            return data[name]

        def _route(self) -> tuple[int, dict[str, Any] | str]:
            path = urlsplit(self.path).path
            if self.command == "GET" and path in ("/", "/docs"):
                return 200, SWAGGER_HTML
            if self.command == "GET" and path == "/openapi.json":
                return 200, OPENAPI_SPEC
            if self.command == "POST" and path == "/accounts":
                if self._json_body() not in ({},):
                    raise ApiError(400, "unexpected_fields", "Account creation does not accept fields.")
                return 201, store.create_account()
            match = re.fullmatch(r"/accounts/([^/]+)/deposits", path)
            if self.command == "POST" and match:
                data = self._json_body()
                unknown = set(data) - {"amount_paise"}
                if unknown:
                    raise ApiError(400, "unexpected_fields", "Only amount_paise is accepted.")
                result = store.deposit(match.group(1), _positive_amount(self._required(data, "amount_paise")))
                return 200, result
            match = re.fullmatch(r"/accounts/([^/]+)/balance", path)
            if self.command == "GET" and match:
                return 200, store.balance(match.group(1))
            if self.command == "POST" and path == "/transfers":
                data = self._json_body()
                unknown = set(data) - {"from_account_id", "to_account_id", "amount_paise"}
                if unknown:
                    raise ApiError(400, "unexpected_fields", "Only from_account_id, to_account_id, and amount_paise are accepted.")
                source = self._required(data, "from_account_id")
                destination = self._required(data, "to_account_id")
                if not isinstance(source, str) or not isinstance(destination, str):
                    raise ApiError(400, "invalid_account_id", "Account IDs must be strings.")
                key = self.headers.get("Idempotency-Key")
                if key is not None and (not key.strip() or len(key) > 255):
                    raise ApiError(400, "invalid_idempotency_key", "Idempotency-Key must be 1 to 255 characters.")
                status, result = store.transfer(source, destination, _positive_amount(self._required(data, "amount_paise")), key)
                return status, result
            if path in ("/accounts", "/transfers") or path.startswith("/accounts/"):
                raise ApiError(405, "method_not_allowed", "This HTTP method is not allowed for this path.")
            raise ApiError(404, "route_not_found", "Route was not found.")

        def _handle(self) -> None:
            try:
                status, body = self._route()
                if isinstance(body, str):
                    self._send_html(status, body)
                else:
                    self._send(status, body)
            except ApiError as error:
                self._send(error.status, {"error": {"code": error.code, "message": error.message}})
            except (sqlite3.Error, OSError):
                # Do not expose database details or filesystem paths to API callers.
                self._send(503, {"error": {"code": "storage_unavailable", "message": "The wallet storage is temporarily unavailable."}})
            except Exception:
                self._send(500, {"error": {"code": "internal_error", "message": "An unexpected server error occurred."}})

        do_GET = _handle
        do_POST = _handle
        do_PUT = _handle
        do_PATCH = _handle
        do_DELETE = _handle
        do_OPTIONS = _handle

    return WalletHandler


def serve(host: str = "127.0.0.1", port: int = 8000, database_path: str = "wallet.sqlite3") -> None:
    server = ThreadingHTTPServer((host, port), make_handler(WalletStore(database_path)))
    server.daemon_threads = True
    print(f"Wallet API listening on http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run the wallet API")
    parser.add_argument("--host", default=os.getenv("WALLET_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("WALLET_PORT", "8000")))
    parser.add_argument("--database", default=os.getenv("WALLET_DATABASE", "wallet.sqlite3"))
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    serve(args.host, args.port, args.database)
