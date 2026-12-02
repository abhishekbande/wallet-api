# Small Wallet API

A small JSON API for creating accounts, depositing paise, transferring funds, and reading balances. It uses Python's standard library and SQLite, so balances survive restarts without installing dependencies.

## Run

Requires Python 3.10 or newer. From this directory run:

```sh
python wallet.py
```

The service listens on `http://127.0.0.1:8000` and creates `wallet.sqlite3` in the current directory. Configure it with `--host`, `--port`, and `--database`, or `WALLET_HOST`, `WALLET_PORT`, and `WALLET_DATABASE` environment variables.

Open [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) in a browser for interactive Swagger UI. The OpenAPI document is available at `/openapi.json`. Swagger UI assets are loaded from unpkg, so the browser needs internet access to render the interactive page.

## Free hosted demo

The repository includes a Render Blueprint in `render.yaml`. To create a free web service, sign in to Render and use its Blueprint flow with this repository. Swagger UI will be available at the generated `onrender.com` URL followed by `/docs`. Free Render instances sleep after 15 minutes without traffic and have an ephemeral filesystem, so the hosted demo's SQLite accounts can reset after sleep, restart, or deploy. The service is unauthenticated and is intended for demonstration only.

## API

All money values are integer paise. Amounts must be between 1 and 9,000,000,000,000,000. JSON errors use `{"error":{"code":"...","message":"..."}}`.

| Method | Path | Body | Result |
| --- | --- | --- | --- |
| `POST` | `/accounts` | `{}` | `201` with a new zero-balance account |
| `POST` | `/accounts/{account_id}/deposits` | `{"amount_paise":1000}` | Updated account balance |
| `POST` | `/transfers` | `{"from_account_id":"…","to_account_id":"…","amount_paise":100}` | Completed transfer, or `409` if funds are insufficient |
| `GET` | `/accounts/{account_id}/balance` | — | Current balance |

Add an `Idempotency-Key` header to a transfer request to make retries safe. Replaying the same key and payload returns the original result; using the key with a different payload returns `409 idempotency_key_reused`. Transfers are serialized in SQLite transactions, so concurrent requests cannot overspend. The API has no authentication and is intended as a take-home example, not an internet-facing financial service.

## Tests

Run the required successful and refused transfer tests, plus validation, idempotency, and concurrent conservation checks:

```sh
python -m unittest -v
```

The tests use a temporary SQLite database and do not alter the run database.
