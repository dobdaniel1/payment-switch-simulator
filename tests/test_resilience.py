"""Behaviour when the database is slow or unreachable (found by payment-switch-chaos)."""

import logging
import time

import pytest
from conftest import OPERATOR, OPERATOR_KEY
from fastapi.testclient import TestClient

from app.api.deps import get_clock
from app.db import make_engine
from app.main import create_app
from app.services import authorization


def test_check_that_health_reports_ok_while_the_database_is_down(client, monkeypatch):
    monkeypatch.setattr(client.app.state.db, "ping", _fail)
    assert client.get("/health").json() == {"status": "ok"}


def test_check_that_readiness_is_ok_when_the_database_answers(client):
    res = client.get("/ready")
    assert res.status_code == 200
    assert res.json() == {"status": "ready", "database": "ok"}


def test_check_that_readiness_fails_when_the_database_fails(client, monkeypatch):
    monkeypatch.setattr(client.app.state.db, "ping", _fail)
    res = client.get("/ready")
    assert res.status_code == 503
    assert res.json()["database"] == "unreachable"


def test_check_that_readiness_fails_fast_when_the_database_is_too_slow(client, monkeypatch):
    monkeypatch.setattr(client.app.state.db, "ping", lambda: time.sleep(1.5))
    started = time.monotonic()
    assert client.get("/ready").status_code == 503
    assert time.monotonic() - started < 1.4


def test_check_that_the_postgres_pool_limits_its_wait_and_checks_connections():
    engine = make_engine("postgresql+psycopg://switch:switch@localhost:1/switch")
    assert engine.pool.timeout() == 3
    assert engine.pool._pre_ping


@pytest.fixture
def slow_client(clock):
    app = create_app("sqlite://", request_timeout=0.3, operator_key=OPERATOR_KEY)
    app.dependency_overrides[get_clock] = lambda: clock
    with TestClient(app, headers=OPERATOR) as c:
        yield c
    app.state.db.engine.dispose()


def _purchase(stan="000001"):
    return {
        "pan": "4111111111111111",
        "expiry": "2812",
        "amount": 10000,
        "stan": stan,
        "terminal_id": "TERM0001",
        "merchant_id": "MERCHANT0000001",
    }


def test_check_that_a_stalled_request_gets_503_at_the_deadline_and_its_result_still_lands(
    slow_client, monkeypatch
):
    real = authorization.authorize

    def stalled(*args):
        time.sleep(0.6)
        return real(*args)

    monkeypatch.setattr(authorization, "authorize", stalled)
    started = time.monotonic()
    res = slow_client.post("/v1/transactions", json=_purchase())
    assert res.status_code == 503
    assert "Retry with the same terminal and STAN" in res.json()["detail"]
    assert time.monotonic() - started < 0.55

    time.sleep(0.6)  # the abandoned request finishes in the background
    monkeypatch.setattr(authorization, "authorize", real)
    retry = slow_client.post("/v1/transactions", json=_purchase())
    assert retry.status_code == 200
    assert retry.json()["duplicate"] is True


def test_check_that_a_failure_after_the_deadline_is_logged(slow_client, monkeypatch, caplog):
    def stalled_then_fails(*args):
        time.sleep(0.5)
        raise RuntimeError("database went away")

    monkeypatch.setattr(authorization, "authorize", stalled_then_fails)
    with caplog.at_level(logging.WARNING, logger="app.deadline"):
        assert slow_client.post("/v1/transactions", json=_purchase()).status_code == 503
        time.sleep(0.5)
        slow_client.get("/health")  # lets the event loop run the abandoned task to its end
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "passed the 0.3 s deadline" in messages
    assert "later failed" in messages


def test_check_that_fast_requests_are_not_affected_by_the_deadline(slow_client):
    assert slow_client.post("/v1/transactions", json=_purchase()).status_code == 201


def _fail():
    raise OSError("connection refused")
