"""Targeted sequential tests for POST /bookings/{id}/cancel (rule #6) and
cache freshness (rules #12, #13)."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _register(org: str, username: str) -> dict:
    client.post("/auth/register", json={"org_name": org, "username": username, "password": "pw12345"})
    login = client.post("/auth/login", json={"org_name": org, "username": username, "password": "pw12345"})
    token = login.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _future(hours: float) -> str:
    return (
        (datetime.now(timezone.utc) + timedelta(hours=hours))
        .replace(microsecond=0)
        .isoformat()
    )


def _make_room(headers: dict, hourly_rate_cents: int = 1000) -> int:
    room = client.post(
        "/rooms", json={"name": "R", "capacity": 4, "hourly_rate_cents": hourly_rate_cents}, headers=headers
    )
    return room.json()["id"]


def test_refund_percent_100_at_exactly_48h_notice():
    org = f"refund48-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)
    # Use 48h + a small buffer so request/processing latency between booking
    # creation and cancellation can't drop the *actual* notice below 48h.
    b = client.post(
        "/bookings", json={"room_id": room_id, "start_time": _future(48.1), "end_time": _future(49.1)}, headers=headers
    )
    assert b.status_code == 201, b.json()
    c = client.post(f"/bookings/{b.json()['id']}/cancel", headers=headers)
    assert c.status_code == 200
    assert c.json()["refund_percent"] == 100, c.json()


def test_refund_percent_50_between_24_and_48h_notice():
    org = f"refund36-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)
    b = client.post(
        "/bookings", json={"room_id": room_id, "start_time": _future(36), "end_time": _future(37)}, headers=headers
    )
    assert b.status_code == 201, b.json()
    c = client.post(f"/bookings/{b.json()['id']}/cancel", headers=headers)
    assert c.status_code == 200
    assert c.json()["refund_percent"] == 50, c.json()


def test_refund_percent_0_below_24h_notice():
    org = f"refund2-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)
    b = client.post(
        "/bookings", json={"room_id": room_id, "start_time": _future(2), "end_time": _future(3)}, headers=headers
    )
    assert b.status_code == 201, b.json()
    c = client.post(f"/bookings/{b.json()['id']}/cancel", headers=headers)
    assert c.status_code == 200
    assert c.json()["refund_percent"] == 0, c.json()
    assert c.json()["refund_amount_cents"] == 0


def test_refund_amount_response_matches_stored_refundlog():
    org = f"refundmatch-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    # price_cents = 3 at 50% refund => exact 1.5 cents, a classic float/rounding trap.
    room_id = _make_room(headers, hourly_rate_cents=3)
    b = client.post(
        "/bookings", json={"room_id": room_id, "start_time": _future(30), "end_time": _future(31)}, headers=headers
    )
    assert b.status_code == 201, b.json()
    assert b.json()["price_cents"] == 3

    c = client.post(f"/bookings/{b.json()['id']}/cancel", headers=headers)
    assert c.status_code == 200
    assert c.json()["refund_percent"] == 50

    detail = client.get(f"/bookings/{b.json()['id']}", headers=headers)
    stored_amount = detail.json()["refunds"][0]["amount_cents"]
    assert c.json()["refund_amount_cents"] == stored_amount, (
        f"cancel response amount {c.json()['refund_amount_cents']} != stored RefundLog amount {stored_amount}"
    )
    # Half-cents round up: 1.5 -> 2, not 1.
    assert c.json()["refund_amount_cents"] == 2, c.json()


def test_refund_amount_half_cent_rounds_up_not_down():
    org = f"refundhalf-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    # price_cents = 1 at 50% => exact 0.5 cents, must round up to 1, not down to 0.
    room_id = _make_room(headers, hourly_rate_cents=1)
    b = client.post(
        "/bookings", json={"room_id": room_id, "start_time": _future(30), "end_time": _future(31)}, headers=headers
    )
    assert b.status_code == 201, b.json()
    assert b.json()["price_cents"] == 1

    c = client.post(f"/bookings/{b.json()['id']}/cancel", headers=headers)
    assert c.status_code == 200
    assert c.json()["refund_amount_cents"] == 1, (
        f"expected half-cent (0.5) to round up to 1, got {c.json()}"
    )


def test_already_cancelled_returns_409():
    org = f"alreadycancel-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)
    b = client.post(
        "/bookings", json={"room_id": room_id, "start_time": _future(2), "end_time": _future(3)}, headers=headers
    )
    assert b.status_code == 201
    first = client.post(f"/bookings/{b.json()['id']}/cancel", headers=headers)
    assert first.status_code == 200
    second = client.post(f"/bookings/{b.json()['id']}/cancel", headers=headers)
    assert second.status_code == 409
    assert second.json()["code"] == "ALREADY_CANCELLED"


def test_cancel_invalidates_availability_cache():
    org = f"availfresh-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)
    start = datetime.now(timezone.utc) + timedelta(hours=30)
    start = start.replace(microsecond=0)
    date_str = start.date().isoformat()
    end = start + timedelta(hours=1)

    b = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": start.isoformat(), "end_time": end.isoformat()},
        headers=headers,
    )
    assert b.status_code == 201, b.json()

    before = client.get(f"/rooms/{room_id}/availability?date={date_str}", headers=headers)
    assert before.status_code == 200
    assert len(before.json()["busy"]) == 1

    cancel = client.post(f"/bookings/{b.json()['id']}/cancel", headers=headers)
    assert cancel.status_code == 200

    after = client.get(f"/rooms/{room_id}/availability?date={date_str}", headers=headers)
    assert after.status_code == 200
    assert len(after.json()["busy"]) == 0, (
        f"expected availability to reflect the cancellation immediately, got {after.json()}"
    )


def test_create_invalidates_usage_report_cache():
    org = f"reportfresh-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers, hourly_rate_cents=500)
    start = datetime.now(timezone.utc) + timedelta(hours=10)
    start = start.replace(microsecond=0)
    end = start + timedelta(hours=1)
    date_str = start.date().isoformat()

    # Warm the report cache before the booking exists.
    before = client.get(f"/admin/usage-report?from={date_str}&to={date_str}", headers=headers)
    assert before.status_code == 200
    assert before.json()["rooms"][0]["confirmed_bookings"] == 0

    b = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": start.isoformat(), "end_time": end.isoformat()},
        headers=headers,
    )
    assert b.status_code == 201, b.json()

    after = client.get(f"/admin/usage-report?from={date_str}&to={date_str}", headers=headers)
    assert after.status_code == 200
    assert after.json()["rooms"][0]["confirmed_bookings"] == 1, (
        f"expected usage report to reflect the new booking immediately, got {after.json()}"
    )
