import json
import threading
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from wallet import WalletStore, make_handler


class WalletApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.TemporaryDirectory()
        cls.store = WalletStore(cls.tempdir.name + "/wallet.sqlite3")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.store))
        cls.server.daemon_threads = True
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)
        cls.tempdir.cleanup()

    def request(self, method, path, payload=None, headers=None):
        body = None if payload is None else json.dumps(payload).encode()
        request_headers = dict(headers or {})
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        request = Request(self.base + path, data=body, headers=request_headers, method=method)
        try:
            response = urlopen(request)
        except HTTPError as exc:
            response = exc
        return response.code, json.loads(response.read())

    def create_account(self):
        status, result = self.request("POST", "/accounts", {})
        self.assertEqual(status, 201)
        return result["account_id"]

    def deposit(self, account_id, amount):
        return self.request("POST", f"/accounts/{account_id}/deposits", {"amount_paise": amount})

    def test_successful_transfer(self):
        source, destination = self.create_account(), self.create_account()
        self.deposit(source, 2500)
        status, result = self.request("POST", "/transfers", {
            "from_account_id": source, "to_account_id": destination, "amount_paise": 1000,
        })
        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.request("GET", f"/accounts/{source}/balance")[1]["balance_paise"], 1500)
        self.assertEqual(self.request("GET", f"/accounts/{destination}/balance")[1]["balance_paise"], 1000)

    def test_transfer_refused_when_insufficient_funds(self):
        source, destination = self.create_account(), self.create_account()
        status, result = self.request("POST", "/transfers", {
            "from_account_id": source, "to_account_id": destination, "amount_paise": 1,
        })
        self.assertEqual(status, 409)
        self.assertEqual(result["error"]["code"], "insufficient_funds")
        self.assertEqual(self.request("GET", f"/accounts/{source}/balance")[1]["balance_paise"], 0)
        self.assertEqual(self.request("GET", f"/accounts/{destination}/balance")[1]["balance_paise"], 0)

    def test_idempotency_replays_response_and_rejects_key_reuse(self):
        source, destination = self.create_account(), self.create_account()
        self.deposit(source, 100)
        payload = {"from_account_id": source, "to_account_id": destination, "amount_paise": 70}
        headers = {"Idempotency-Key": "transfer-123"}
        first = self.request("POST", "/transfers", payload, headers)
        replay = self.request("POST", "/transfers", payload, headers)
        self.assertEqual(first, replay)
        self.assertEqual(self.request("GET", f"/accounts/{source}/balance")[1]["balance_paise"], 30)
        changed = dict(payload, amount_paise=71)
        status, result = self.request("POST", "/transfers", changed, headers)
        self.assertEqual(status, 409)
        self.assertEqual(result["error"]["code"], "idempotency_key_reused")

    def test_validation_and_missing_account_errors(self):
        account = self.create_account()
        status, error = self.request("POST", f"/accounts/{account}/deposits", {"amount_paise": True})
        self.assertEqual(status, 400)
        self.assertEqual(error["error"]["code"], "invalid_amount")
        status, error = self.request("GET", "/accounts/not-an-id/balance")
        self.assertEqual(status, 404)
        self.assertEqual(error["error"]["code"], "account_not_found")

    def test_data_survives_store_restart(self):
        account = self.create_account()
        self.deposit(account, 9876)
        reopened_store = WalletStore(self.tempdir.name + "/wallet.sqlite3")
        self.assertEqual(reopened_store.balance(account)["balance_paise"], 9876)

    def test_swagger_docs_and_openapi_spec(self):
        with urlopen(self.base + "/docs") as response:
            self.assertEqual(response.status, 200)
            self.assertIn("text/html", response.headers["Content-Type"])
            self.assertIn(b"swagger-ui-bundle.js", response.read())
        with urlopen(self.base + "/openapi.json") as response:
            spec = json.loads(response.read())
        self.assertEqual(spec["openapi"], "3.0.3")
        self.assertIn("/transfers", spec["paths"])
        self.assertEqual(spec["servers"][0]["url"], "/")

    def test_concurrent_transfers_conserve_money(self):
        source, left, right = self.create_account(), self.create_account(), self.create_account()
        self.deposit(source, 1000)
        barrier = threading.Barrier(3)
        results = []

        def transfer(destination):
            barrier.wait()
            results.append(self.request("POST", "/transfers", {
                "from_account_id": source, "to_account_id": destination, "amount_paise": 700,
            })[0])

        threads = [threading.Thread(target=transfer, args=(account,)) for account in (left, right)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(timeout=5)
        balances = [self.request("GET", f"/accounts/{account}/balance")[1]["balance_paise"] for account in (source, left, right)]
        self.assertEqual(sorted(results), [200, 409])
        self.assertEqual(sum(balances), 1000)


if __name__ == "__main__":
    unittest.main()
