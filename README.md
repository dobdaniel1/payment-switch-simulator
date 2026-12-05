# payment-switch-simulator

[![ci](https://github.com/dobdaniel1/payment-switch-simulator/actions/workflows/ci.yml/badge.svg)](https://github.com/dobdaniel1/payment-switch-simulator/actions/workflows/ci.yml)
![coverage](https://img.shields.io/badge/coverage-99%25-brightgreen)
![python](https://img.shields.io/badge/python-3.11%2B-blue)

A small card payment switch you can run locally and break on purpose.

It routes card transactions by BIN to simulated issuer hosts, fails over when a host is down or slow, reverses transactions safely, settles the day's approvals and reconciles the result against a host settlement file. Every failure mode can be triggered from the API or the built-in console, which makes it a realistic target for test automation. The [qa-automation-framework](https://github.com/dobdaniel1/qa-automation-framework) repo tests it end to end.

![Switch console](docs/console.png)

## Run it

```bash
docker compose up --build
```

- Console: http://localhost:8000
- API docs (OpenAPI): http://localhost:8000/docs
- Readiness: http://localhost:8000/ready (200 only when the database answers)

Without Docker (SQLite):

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
uvicorn app.main:create_app --factory --reload
pytest
```

## How it works

```mermaid
flowchart LR
    T[Terminal / API client] -->|POST /v1/transactions| S[Switch]
    S --> D{Duplicate?<br/>terminal + STAN + day}
    D -->|yes| R[Return original result]
    D -->|no| L{Luhn valid?}
    L -->|no| X[Decline 14]
    L -->|yes| B{BIN route<br/>longest prefix}
    B -->|none| N[Decline 92]
    B --> P[Primary host]
    P -->|down| F[Fallback host]
    P -->|timeout| RV[Send reversal] --> F
    P -->|response| DB[(PostgreSQL)]
    F -->|response| DB
    F -->|fails too| E[Decline 91]
```

### Routing

| BIN prefix | Primary | Fallback |
|---|---|---|
| 4 | host-a | host-c |
| 51 to 55, 2 | host-b | host-c |
| 5061 | host-d | none |

### Test triggers

| To get | Do this |
|---|---|
| Approval | Any valid test card, amount not ending in a decline value |
| 05, 51, 61, 91 decline | Purchase amount whose minor units end in 05, 51, 61 or 91 (for example 10051) |
| 54 expired card | Expiry before the current month |
| 14 invalid card | PAN that fails the Luhn check |
| 92 no route | PAN with an unrouted BIN, such as 6011000990139424 |
| Failover | `PATCH /v1/hosts/host-a {"status": "down"}` |
| Timeout with reversal | `PATCH /v1/hosts/host-a {"status": "timeout"}` |
| Store and forward | Reverse while the host is down, then `POST /v1/reversals/retry` once it is up |
| Duplicate | Repeat terminal ID and STAN on the same day |
| Reversal before its purchase | `POST /v1/reversals` with the terminal ID and STAN, then send the purchase: it is approved and reversed at once |

## API

| Method | Path | Purpose |
|---|---|---|
| POST | /v1/transactions | Authorize a purchase or refund (201 new, 200 duplicate) |
| GET | /v1/transactions | List newest first, filter by `status`, page with `limit` (up to 500) and `offset` |
| GET | /v1/transactions/{id} | Fetch one |
| POST | /v1/transactions/{id}/reversal | Reverse an approved, unsettled transaction (idempotent) |
| POST | /v1/reversals | Reverse by terminal ID and STAN, for a terminal without the transaction id (200 reversed, 202 recorded until the purchase arrives) |
| POST | /v1/reversals/retry | Resend queued reversals |
| GET, PATCH | /v1/hosts, /v1/hosts/{id} | View hosts, set `up`, `down` or `timeout` |
| GET | /v1/routes | BIN routing table |
| POST | /v1/settlement/batches | Close the day's batch |
| GET | /v1/settlement/batches/{id}/file | Settlement file (CSV) |
| POST | /v1/settlement/batches/{id}/reconcile | Upload host CSV, get matched, mismatched, missing and duplicate items |
| POST | /v1/admin/reset | Reset data for test runs (disable with `ENABLE_ADMIN=false`) |
| GET | /health | Liveness: the process is serving |
| GET | /ready | Readiness: the database answers within a second (503 otherwise) |

## Design decisions

- **No clear PANs stored.** The switch keeps a masked PAN for display and a keyed HMAC for matching.
- **Idempotency by terminal, STAN and business date**, backed by a unique constraint so concurrent retries cannot double charge. Only that constraint is treated as a duplicate; any other database conflict surfaces as an error.
- **RRNs from a database sequence**: hour stamp (YDDDHH) plus the last six digits of a PostgreSQL sequence, unique up to a million transactions an hour without locking. An earlier random suffix collided after a few thousand transactions an hour, which [payment-switch-perf](https://github.com/dobdaniel1/payment-switch-perf) caught under load.
- **Reverse before failover.** A timed out host may still have approved, so the switch reverses there before trying the fallback.
- **Store and forward reversals** when the original host is unreachable.
- **Reversal by terminal and STAN**, the identifiers a terminal has after a timeout, as an ISO 8583 0400 does. If the purchase has not arrived yet, the reversal is recorded and the purchase is reversed the moment it is approved. A per-transaction advisory lock (shared by purchases, exclusive for reversals) makes a purchase and its reversal take turns, so neither can miss the other.
- **Answer within 4 seconds.** A request still running at the deadline gets a 503, so a stalled database never leaves a terminal waiting. The work continues in the background; a retry with the same terminal and STAN, or a reversal by STAN, settles the outcome. Connecting, waiting for a pooled connection and each statement are also bounded.
- **Liveness and readiness are separate.** `/health` says the process is up; `/ready` checks the database. Both run on the event loop, so they answer even when every request thread is blocked. Docker's health check uses `/ready`.
- **Settled transactions cannot be reversed**; a refund is the correct path after settlement.
- **Totals per currency**, so a mixed batch never sums naira and dollars together.
- **Clock injected as a dependency**, so tests control business dates.

## Tests

83 tests at 99% coverage: routing, every decline path, failover, timeouts, duplicates, RRN uniqueness, reversals by id and by terminal and STAN, store and forward, readiness, the request deadline, settlement totals, settlement files and reconciliation exceptions. CI also starts the Docker stack and runs a smoke test against PostgreSQL. Load, spike, soak and failover tests live in [payment-switch-perf](https://github.com/dobdaniel1/payment-switch-perf), and network and database faults in [payment-switch-chaos](https://github.com/dobdaniel1/payment-switch-chaos).

All card numbers are public test numbers.

## License

MIT
