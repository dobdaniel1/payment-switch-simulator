"""Access control, card data in errors and request hardening (found by payment-switch-security)."""

import pytest
from conftest import OPERATOR_KEY, VISA
from fastapi.testclient import TestClient

from app.main import create_app


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def provision(client):
    def _provision(terminal_id="TERM0001", merchant_id="MERCHANT0000001"):
        r = client.put(f"/v1/terminals/{terminal_id}", json={"merchant_id": merchant_id})
        assert r.status_code == 200
        return r.json()["api_key"]

    return _provision


@pytest.fixture
def as_terminal(client, provision):
    """Sends as a provisioned terminal instead of the operator."""

    def _as(terminal_id="TERM0001", merchant_id="MERCHANT0000001"):
        key = provision(terminal_id, merchant_id)
        return lambda method, url, **kw: client.request(method, url, headers=bearer(key), **kw)

    return _as


def body(stan="000001", **overrides):
    return {
        "pan": VISA,
        "expiry": "2812",
        "amount": 10000,
        "stan": stan,
        "terminal_id": "TERM0001",
        "merchant_id": "MERCHANT0000001",
    } | overrides


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/v1/transactions"),
        ("POST", "/v1/transactions"),
        ("POST", "/v1/reversals"),
        ("GET", "/v1/hosts"),
        ("POST", "/v1/settlement/batches"),
        ("PUT", "/v1/terminals/TERM0001"),
        ("POST", "/v1/admin/reset"),
    ],
)
@pytest.mark.parametrize("headers", [{}, bearer("wrong"), {"Authorization": "Basic eDp5"}])
def test_check_that_v1_endpoints_refuse_a_missing_wrong_or_non_bearer_key(
    client, method, path, headers
):
    r = client.request(method, path, headers={"Authorization": ""} | headers, json={})
    assert r.status_code == 401
    assert r.json() == {"detail": "Missing or invalid API key"}
    assert r.headers["www-authenticate"] == "Bearer"


def test_check_that_health_readiness_and_the_console_need_no_key(client):
    for path in ("/health", "/ready", "/", "/static/console.js", "/static/console.css"):
        assert client.get(path, headers={"Authorization": ""}).status_code == 200


def test_check_that_an_empty_operator_key_closes_every_operator_endpoint():
    app = create_app("sqlite://", operator_key="")
    with TestClient(app) as c:
        assert c.get("/v1/hosts", headers=bearer("")).status_code == 401
        assert c.get("/v1/hosts", headers=bearer("anything")).status_code == 401
    app.state.db.engine.dispose()


def test_check_that_a_terminal_key_is_shown_once_and_stored_only_as_a_hash(client, provision):
    key = provision()
    listed = client.get("/v1/terminals")
    assert listed.json()[0]["terminal_id"] == "TERM0001"
    assert key not in listed.text
    from app.models import Terminal

    with client.app.state.db.sessions() as session:
        assert session.get(Terminal, "TERM0001").key_hash != key


def test_check_that_issuing_a_new_key_revokes_the_old_one(client, provision):
    old, new = provision(), provision()
    assert client.get("/v1/transactions", headers=bearer(old)).status_code == 401
    assert client.get("/v1/transactions", headers=bearer(new)).status_code == 200


def test_check_that_removing_a_terminal_revokes_its_key(client, provision):
    key = provision()
    assert client.delete("/v1/terminals/TERM0001").status_code == 204
    assert client.get("/v1/transactions", headers=bearer(key)).status_code == 401
    assert client.delete("/v1/terminals/TERM0001").status_code == 404


def test_check_that_a_terminal_key_is_refused_by_operator_endpoints(client, as_terminal):
    send = as_terminal()
    for method, path in [
        ("GET", "/v1/hosts"),
        ("POST", "/v1/settlement/batches"),
        ("POST", "/v1/reversals/retry"),
        ("GET", "/v1/terminals"),
        ("POST", "/v1/admin/reset"),
    ]:
        assert send(method, path, json={}).status_code == 403, path


def test_check_that_a_terminal_can_send_only_for_itself_and_its_merchant(as_terminal):
    send = as_terminal()
    assert send("POST", "/v1/transactions", json=body()).status_code == 201
    other_terminal = body("000002", terminal_id="TERM0002")
    assert send("POST", "/v1/transactions", json=other_terminal).status_code == 403
    other_merchant = body("000003", merchant_id="MERCHANT0000002")
    assert send("POST", "/v1/transactions", json=other_merchant).status_code == 403


def test_check_that_a_terminal_cannot_see_reverse_or_void_another_terminals_transaction(
    client, as_terminal
):
    owner, other = as_terminal("TERM0001"), as_terminal("TERM0002", "MERCHANT0000002")
    txn = owner("POST", "/v1/transactions", json=body()).json()
    theirs = body(terminal_id="TERM0002", merchant_id="MERCHANT0000002")
    other("POST", "/v1/transactions", json=theirs)

    assert other("GET", f"/v1/transactions/{txn['id']}").status_code == 404
    assert other("POST", f"/v1/transactions/{txn['id']}/reversal").status_code == 404
    assert other("POST", f"/v1/transactions/{txn['id']}/void").status_code == 404
    by_stan = {"terminal_id": "TERM0001", "stan": "000001"}
    assert other("POST", "/v1/reversals", json=by_stan).status_code == 403
    assert [t["terminal_id"] for t in other("GET", "/v1/transactions").json()] == ["TERM0002"]
    assert other("GET", f"/v1/transactions?before={txn['id']}").status_code == 404
    assert client.get(f"/v1/transactions/{txn['id']}").json()["status"] == "APPROVED"

    assert owner("POST", f"/v1/transactions/{txn['id']}/reversal").json()["status"] == "REVERSED"


def test_check_that_the_operator_sees_every_terminals_transactions(client, as_terminal):
    as_terminal("TERM0001")("POST", "/v1/transactions", json=body())
    client.post("/v1/transactions", json=body(terminal_id="TERM0002"))
    assert {t["terminal_id"] for t in client.get("/v1/transactions").json()} == {
        "TERM0001",
        "TERM0002",
    }


@pytest.mark.parametrize(
    "change",
    [{"pan": "4111 1111 1111 1111"}, {"pan": VISA + "0000"}, {"stan": None}, {"amount": "x"}],
)
def test_check_that_validation_errors_name_the_field_without_echoing_its_value(client, change):
    sent = body() | change
    sent = {k: v for k, v in sent.items() if v is not None}
    r = client.post("/v1/transactions", json=sent)
    assert r.status_code == 422
    assert "1111" not in r.text and VISA not in r.text
    assert all("input" not in e for e in r.json()["detail"])
    assert r.json()["detail"][0]["loc"][0] == "body"


def test_check_that_an_invalid_host_file_gets_the_documented_422_shape(client, send):
    send()
    batch = client.post("/v1/settlement/batches", json={"business_date": "2026-11-11"}).json()
    r = client.post(
        f"/v1/settlement/batches/{batch['id']}/reconcile",
        content="nothing,useful\n",
        headers={"Content-Type": "text/csv"},
    )
    assert r.status_code == 422
    assert r.json()["detail"][0]["type"] == "invalid_input"


@pytest.mark.parametrize("host_file", ["\r0", 'rrn,amount\n"unclosed,1\n', "rrn,amount\r1,\r"])
def test_check_that_malformed_host_files_get_422_instead_of_a_crash(client, send, host_file):
    send()
    batch = client.post("/v1/settlement/batches", json={"business_date": "2026-11-11"}).json()
    r = client.post(
        f"/v1/settlement/batches/{batch['id']}/reconcile",
        content=host_file,
        headers={"Content-Type": "text/csv"},
    )
    assert r.status_code == 422, r.text


@pytest.mark.parametrize("amount", [True, "10000", 10.5])
def test_check_that_an_amount_that_is_not_a_json_integer_is_rejected(client, amount):
    assert client.post("/v1/transactions", json=body(amount=amount)).status_code == 422


@pytest.mark.parametrize(
    "path", ["/v1/transactions/%00", "/v1/transactions?status=%00", "/v1/hosts/a%00b"]
)
def test_check_that_nul_characters_in_the_path_or_query_are_refused_with_400(client, path):
    r = client.get(path)
    assert r.status_code == 400
    assert r.headers["x-content-type-options"] == "nosniff"


def test_check_that_offset_and_status_filters_are_bounded(client):
    assert client.get("/v1/transactions", params={"offset": 2**63}).status_code == 422
    assert client.get("/v1/transactions", params={"status": "' OR 1=1"}).status_code == 422
    assert client.get("/v1/transactions", params={"status": "approved"}).status_code == 200


def test_check_that_bodies_over_1_mib_are_refused_with_413_chunked_or_not(client):
    big = b'{"pan": "' + b"1" * 1_100_000 + b'"}'
    assert client.post("/v1/transactions", content=big).status_code == 413

    def chunks():
        for _ in range(20):
            yield b"x" * 100_000

    assert client.post("/v1/transactions", content=chunks()).status_code == 413


def test_check_that_a_chunked_body_within_the_limit_is_accepted(client):
    r = client.post("/v1/transactions", json=body(), headers={"Transfer-Encoding": "chunked"})
    assert r.status_code == 201


def test_check_that_responses_carry_security_headers_and_a_strict_csp(client):
    api = client.get("/v1/hosts").headers
    assert api["x-content-type-options"] == "nosniff"
    assert api["x-frame-options"] == "DENY"
    assert api["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in api["content-security-policy"]
    console = client.get("/").headers["content-security-policy"]
    assert "default-src 'self'" in console and "unsafe-inline" not in console
    assert "https://cdn.jsdelivr.net" in client.get("/docs").headers["content-security-policy"]


def test_check_that_the_console_has_no_inline_script_or_style(client):
    page = client.get("/").text
    assert "<script>" not in page and "style=" not in page and "<style>" not in page


def test_check_that_admin_reset_keeps_terminals_and_their_keys(client, provision):
    key = provision()
    assert client.post("/v1/admin/reset").status_code == 204
    assert client.get("/v1/transactions", headers=bearer(key)).status_code == 200


def test_check_that_only_the_exact_configured_operator_key_is_accepted():
    app = create_app("sqlite://", operator_key=OPERATOR_KEY)
    with TestClient(app) as c:
        assert c.get("/v1/hosts", headers=bearer(OPERATOR_KEY)).status_code == 200
        assert c.get("/v1/hosts", headers=bearer(OPERATOR_KEY + "x")).status_code == 401
    app.state.db.engine.dispose()
