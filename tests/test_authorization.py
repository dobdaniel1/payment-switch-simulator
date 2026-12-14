from datetime import timedelta

import pytest
from conftest import MASTERCARD


def test_check_that_an_approved_purchase_returns_code_00_an_auth_code_an_rrn_and_a_masked_pan(send):
    res = send()
    assert res.status_code == 201
    t = res.json()
    assert t["status"] == "APPROVED"
    assert t["response_code"] == "00"
    assert t["response_message"] == "Approved"
    assert t["host_id"] == "host-a"
    assert len(t["auth_code"]) == 6
    assert len(t["rrn"]) == 12 and t["rrn"].isdigit()
    assert t["pan_masked"] == "411111******1111"
    assert t["attempts"] == [{"host": "host-a", "result": "00"}]


def test_check_that_the_full_pan_never_appears_in_the_transaction_list(client, send):
    send()
    text = client.get("/v1/transactions").text
    assert "4111111111111111" not in text


@pytest.mark.parametrize(
    "pan,host",
    [
        ("4111111111111111", "host-a"),
        (MASTERCARD, "host-b"),
        ("2223000048400011", "host-b"),
        ("5061000000000000007", "host-d"),
    ],
)
def test_check_that_each_card_is_routed_to_its_issuer_host_by_bin(send, pan, host):
    assert send(pan=pan).json()["host_id"] == host


def test_check_that_the_routing_table_lists_each_prefix_with_its_primary_and_fallback(client):
    routes = {r["prefix"]: r for r in client.get("/v1/routes").json()}
    assert routes["5061"]["primary_host_id"] == "host-d"
    assert routes["4"]["fallback_host_id"] == "host-c"


@pytest.mark.parametrize(
    "amount,code",
    [(10005, "05"), (10051, "51"), (10061, "61"), (10091, "91"), (10050, "00")],
)
def test_check_that_test_amounts_ending_in_05_51_61_or_91_are_declined_with_that_code(
    send, amount, code
):
    t = send(amount=amount).json()
    assert t["response_code"] == code
    assert t["status"] == ("APPROVED" if code == "00" else "DECLINED")


def test_check_that_a_refund_with_a_decline_test_amount_is_still_approved(send):
    assert send(type="refund", amount=10051).json()["response_code"] == "00"


def test_check_that_an_expired_card_is_declined_with_54(send):
    assert send(expiry="2610").json()["response_code"] == "54"


def test_check_that_a_card_is_valid_through_the_last_day_of_its_expiry_month(send):
    assert send(expiry="2611").json()["response_code"] == "00"


def test_check_that_a_pan_failing_luhn_is_declined_with_14_without_asking_a_host(send):
    t = send(pan="4111111111111112").json()
    assert t["response_code"] == "14"
    assert t["host_id"] is None and t["attempts"] == []


def test_check_that_an_unrouted_bin_is_declined_with_92(send):
    t = send(pan="6011000990139424").json()
    assert t["response_code"] == "92"
    assert t["response_message"] == "No route to issuer"


def test_check_that_a_purchase_fails_over_to_the_backup_when_the_primary_is_down(send, set_host):
    set_host("host-a", "down")
    t = send().json()
    assert t["status"] == "APPROVED"
    assert t["host_id"] == "host-c"
    assert t["attempts"][0] == {"host": "host-a", "result": "unavailable"}


def test_check_that_a_host_timeout_sends_a_reversal_before_failing_over(send, set_host):
    set_host("host-a", "timeout")
    t = send().json()
    assert t["host_id"] == "host-c"
    assert t["attempts"][0] == {"host": "host-a", "result": "timeout", "reversal_sent": True}


def test_check_that_a_purchase_is_declined_with_91_when_every_host_is_unavailable(send, set_host):
    set_host("host-a", "down")
    set_host("host-c", "timeout")
    t = send().json()
    assert t["response_code"] == "91"
    assert t["status"] == "DECLINED"
    assert [a["result"] for a in t["attempts"]] == ["unavailable", "timeout"]


def test_check_that_a_route_without_fallback_declines_with_91_after_one_attempt(send, set_host):
    set_host("host-d", "down")
    t = send(pan="5061000000000000007").json()
    assert t["response_code"] == "91"
    assert len(t["attempts"]) == 1


def test_check_that_a_repeated_terminal_and_stan_returns_the_original_as_a_duplicate(send):
    first = send(stan="000777")
    second = send(stan="000777", amount=99999)
    assert first.status_code == 201 and second.status_code == 200
    assert second.json()["duplicate"] is True
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["amount"] == 10000


def test_check_that_the_same_stan_on_the_next_day_is_a_new_transaction(send, clock):
    first = send(stan="000777").json()
    clock.now = clock.now.replace(day=12)
    second = send(stan="000777")
    assert second.status_code == 201
    assert second.json()["id"] != first["id"]


def test_check_that_the_same_stan_from_another_terminal_is_a_new_transaction(send):
    send(stan="000777")
    assert send(stan="000777", terminal_id="TERM0002").status_code == 201


@pytest.mark.parametrize(
    "field,value",
    [
        ("pan", "41111"),
        ("pan", "4111x11111111111"),
        ("expiry", "2813"),
        ("amount", 0),
        ("amount", -5),
        ("stan", "12345"),
        ("terminal_id", "TERM01"),
        ("merchant_id", "SHORT"),
        ("currency", "NGN"),
        ("type", "cashback"),
    ],
)
def test_check_that_malformed_purchase_fields_are_rejected_with_422(send, field, value):
    assert send(**{field: value}).status_code == 422


def test_check_that_transactions_can_be_fetched_by_id_and_listed_by_status(client, send):
    t = send().json()
    send(amount=10051)
    assert client.get(f"/v1/transactions/{t['id']}").json()["rrn"] == t["rrn"]
    assert len(client.get("/v1/transactions").json()) == 2
    declined = client.get("/v1/transactions", params={"status": "declined"}).json()
    assert [d["response_code"] for d in declined] == ["51"]
    assert client.get("/v1/transactions/nope").status_code == 404


def test_check_that_paging_with_offset_returns_every_transaction_once(client, send):
    ids = {send().json()["id"] for _ in range(7)}
    pages = [
        client.get("/v1/transactions", params={"limit": 3, "offset": o}).json() for o in (0, 3, 6)
    ]
    assert [len(p) for p in pages] == [3, 3, 1]
    assert {t["id"] for p in pages for t in p} == ids
    assert client.get("/v1/transactions", params={"offset": -1}).status_code == 422


def page(client, before=None, limit=3):
    params = {"limit": limit} | ({"before": before} if before else {})
    return client.get("/v1/transactions", params=params).json()


def test_check_that_paging_with_before_returns_every_transaction_once_while_new_ones_arrive(
    client, clock, send
):
    ids = []
    for _ in range(7):
        clock.now += timedelta(seconds=1)
        ids.append(send().json()["id"])
    first = page(client)
    clock.now += timedelta(seconds=1)
    send()
    second = page(client, first[-1]["id"])
    third = page(client, second[-1]["id"])
    assert [t["id"] for t in first + second + third] == ids[::-1]
    assert page(client, third[-1]["id"]) == []


def test_check_that_paging_with_offset_repeats_a_row_when_a_transaction_arrives_between_pages(
    client, clock, send
):
    for _ in range(6):
        clock.now += timedelta(seconds=1)
        send()
    first = client.get("/v1/transactions", params={"limit": 3}).json()
    clock.now += timedelta(seconds=1)
    send()
    second = client.get("/v1/transactions", params={"limit": 3, "offset": 3}).json()
    assert second[0]["id"] == first[-1]["id"]


def test_check_that_paging_with_before_breaks_ties_on_the_same_time_by_id(client, send):
    ids = sorted(send().json()["id"] for _ in range(5))
    first = page(client, limit=2)
    rest = page(client, first[-1]["id"], limit=10)
    assert [t["id"] for t in first + rest] == ids


def test_check_that_paging_with_before_keeps_the_status_filter(client, clock, send):
    for amount in (10000, 10051, 10000, 10051, 10051):
        clock.now += timedelta(seconds=1)
        send(amount=amount)
    params = {"status": "declined", "limit": 2}
    first = client.get("/v1/transactions", params=params).json()
    rest = client.get("/v1/transactions", params=params | {"before": first[-1]["id"]}).json()
    assert [t["status"] for t in first + rest] == ["DECLINED"] * 3


def test_check_that_paging_before_an_unknown_or_malformed_id_is_refused(client):
    assert client.get("/v1/transactions", params={"before": "nope"}).status_code == 404
    assert client.get("/v1/transactions", params={"before": "a'b"}).status_code == 422
    assert client.get("/v1/transactions", params={"before": "x" * 37}).status_code == 422
