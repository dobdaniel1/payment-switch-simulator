"""A void is the merchant cancelling a sale. A reversal is the system undoing one whose outcome is
unknown. Both stop the sale from settling, but they are recorded apart."""


def test_check_that_an_approved_purchase_can_be_voided(client, send):
    t = send().json()
    r = client.post(f"/v1/transactions/{t['id']}/void")
    assert r.status_code == 200
    assert r.json()["status"] == "VOIDED"
    assert r.json()["reversed_at"] is None, "a void is not a reversal"


def test_check_that_an_approved_refund_can_be_voided(client, send):
    t = send(type="refund").json()
    assert client.post(f"/v1/transactions/{t['id']}/void").json()["status"] == "VOIDED"


def test_check_that_voiding_twice_returns_the_same_void(client, send):
    t = send().json()
    first = client.post(f"/v1/transactions/{t['id']}/void").json()
    second = client.post(f"/v1/transactions/{t['id']}/void").json()
    assert first == second


def test_check_that_a_declined_transaction_cannot_be_voided(client, send):
    t = send(amount=10051).json()
    r = client.post(f"/v1/transactions/{t['id']}/void")
    assert r.status_code == 409
    assert "approved" in r.json()["detail"]


def test_check_that_a_reversed_transaction_cannot_be_voided(client, send):
    t = send().json()
    client.post(f"/v1/transactions/{t['id']}/reversal")
    r = client.post(f"/v1/transactions/{t['id']}/void")
    assert r.status_code == 409
    assert "REVERSED" in r.json()["detail"]


def test_check_that_a_reversal_leaves_a_voided_transaction_voided(client, send):
    t = send().json()
    client.post(f"/v1/transactions/{t['id']}/void")
    assert client.post(f"/v1/transactions/{t['id']}/reversal").json()["status"] == "VOIDED"
    by_stan = {"terminal_id": t["terminal_id"], "stan": t["stan"]}
    assert client.post("/v1/reversals", json=by_stan).json()["status"] == "VOIDED"


def test_check_that_a_settled_transaction_cannot_be_voided(client, send):
    t = send().json()
    client.post("/v1/settlement/batches", json={})
    r = client.post(f"/v1/transactions/{t['id']}/void")
    assert r.status_code == 409
    assert "refund" in r.json()["detail"]


def test_check_that_a_voided_transaction_is_left_out_of_settlement(client, send):
    kept, voided = send().json(), send(amount=20000).json()
    client.post(f"/v1/transactions/{voided['id']}/void")
    batch = client.post("/v1/settlement/batches", json={}).json()
    assert batch["transaction_count"] == 1
    assert batch["totals"]["566"]["purchase"] == kept["amount"]


def test_check_that_voiding_an_unknown_transaction_returns_404(client):
    assert client.post("/v1/transactions/nope/void").status_code == 404


def test_check_that_a_void_is_queued_while_its_host_is_down_and_sent_on_retry(
    client, send, set_host
):
    t = send().json()
    set_host("host-a", "down")
    assert client.post(f"/v1/transactions/{t['id']}/void").json()["status"] == "VOID_PENDING"
    retry = client.post("/v1/reversals/retry").json()
    assert retry == {"delivered": [], "still_pending": [t["id"]]}

    set_host("host-a", "up")
    retry = client.post("/v1/reversals/retry").json()
    assert retry == {"delivered": [t["id"]], "still_pending": []}
    assert client.get(f"/v1/transactions/{t['id']}").json()["status"] == "VOIDED"


def test_check_that_the_status_filter_finds_voided_transactions(client, send):
    t = send().json()
    send()
    client.post(f"/v1/transactions/{t['id']}/void")
    voided = client.get("/v1/transactions", params={"status": "voided"}).json()
    assert [v["id"] for v in voided] == [t["id"]]
