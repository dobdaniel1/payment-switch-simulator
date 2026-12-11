"""Reversal by terminal and STAN, for a terminal that never got the transaction id."""

from datetime import timedelta


def reverse_by_stan(client, stan, terminal_id="TERM0001", **extra):
    return client.post("/v1/reversals", json={"terminal_id": terminal_id, "stan": stan} | extra)


def test_check_that_a_purchase_can_be_reversed_by_terminal_and_stan(client, send):
    t = send(stan="000500").json()
    res = reverse_by_stan(client, "000500")
    assert res.status_code == 200
    assert res.json()["id"] == t["id"]
    assert res.json()["status"] == "REVERSED"


def test_check_that_repeating_a_reversal_by_stan_is_safe(client, send):
    send(stan="000500")
    assert reverse_by_stan(client, "000500").json() == reverse_by_stan(client, "000500").json()


def test_check_that_a_declined_original_is_left_unchanged(client, send):
    send(stan="000500", amount=10051)
    res = reverse_by_stan(client, "000500")
    assert res.status_code == 200
    assert res.json()["status"] == "DECLINED"


def test_check_that_a_settled_original_cannot_be_reversed_by_stan(client, send):
    send(stan="000500")
    client.post("/v1/settlement/batches", json={})
    assert reverse_by_stan(client, "000500").status_code == 409


def test_check_that_a_reversal_by_stan_is_queued_while_the_host_is_down(client, send, set_host):
    send(stan="000500")
    set_host("host-a", "down")
    assert reverse_by_stan(client, "000500").json()["status"] == "REVERSAL_PENDING"


def test_check_that_a_reversal_for_an_unknown_purchase_is_recorded_with_202(client):
    res = reverse_by_stan(client, "000501")
    assert res.status_code == 202
    assert res.json()["status"] == "RECORDED"
    assert res.json()["business_date"] == "2026-11-11"
    assert reverse_by_stan(client, "000501").status_code == 202


def test_check_that_a_purchase_arriving_after_its_reversal_is_approved_then_reversed(client, send):
    reverse_by_stan(client, "000502")
    late = send(stan="000502")
    assert late.status_code == 201
    assert late.json()["response_code"] == "00"
    assert late.json()["status"] == "REVERSED"
    assert late.json()["reversed_at"] is not None

    retry = send(stan="000502")
    assert retry.json()["duplicate"] is True
    assert retry.json()["status"] == "REVERSED"


def test_check_that_a_late_purchase_that_declines_stays_declined(client, send):
    reverse_by_stan(client, "000503")
    assert send(stan="000503", amount=10051).json()["status"] == "DECLINED"


def test_check_that_a_late_purchase_reversed_on_arrival_is_left_out_of_settlement(client, send):
    reverse_by_stan(client, "000504")
    send(stan="000504")
    assert client.post("/v1/settlement/batches", json={}).status_code == 409


def test_check_that_a_recorded_reversal_applies_only_on_its_own_business_day(client, send, clock):
    yesterday = (clock.now - timedelta(days=1)).date().isoformat()
    reverse_by_stan(client, "000505", business_date=yesterday)
    assert send(stan="000505").json()["status"] == "APPROVED"


def test_check_that_a_recorded_reversal_applies_only_to_its_own_terminal(client, send):
    reverse_by_stan(client, "000506", terminal_id="TERM0002")
    assert send(stan="000506").json()["status"] == "APPROVED"


def test_check_that_a_reversal_by_stan_with_bad_identifiers_is_rejected_with_422(client):
    assert reverse_by_stan(client, "12").status_code == 422
    assert reverse_by_stan(client, "000507", terminal_id="T1").status_code == 422


def test_check_that_admin_reset_clears_recorded_reversals(client, send):
    reverse_by_stan(client, "000508")
    client.post("/v1/admin/reset")
    assert send(stan="000508").json()["status"] == "APPROVED"
