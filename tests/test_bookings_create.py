"""Targeted tests for POST /bookings creation validation (rules #1, #2, #3)."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _fresh_user(prefix: str):
    org = f"{prefix}-{datetime.now().timestamp()}"
    client.post("/auth/register", json={"org_name": org, "username": "u", "password": "pw12345"})
    login = client.post("/auth/login", json={"org_name": org, "username": "u", "password": "pw12345"})
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    room = client.post(
        "/rooms", json={"name": "R", "capacity": 4, "hourly_rate_cents": 1000}, headers=headers
    )
    return headers, room.json()["id"]


def _future(hours: float) -> str:
    return (
        (datetime.now(timezone.utc) + timedelta(hours=hours))
        .replace(microsecond=0)
        .isoformat()
    )


def test_utc_offset_input_is_converted_not_stripped():
    headers, room_id = _fresh_user("offset")
    # +05:00 local time is 5 hours behind UTC. Pick a start that's 30h in the
    # future in UTC terms, expressed in a +05:00 offset, so the *UTC* instant
    # is unambiguous and far from any DST/day-boundary edge case.
    start_utc = datetime.now(timezone.utc) + timedelta(hours=30)
    start_utc = start_utc.replace(microsecond=0)
    start_plus5 = start_utc.astimezone(timezone(timedelta(hours=5)))
    end_plus5 = (start_utc + timedelta(hours=1)).astimezone(timezone(timedelta(hours=5)))

    resp = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": start_plus5.isoformat(),
            "end_time": end_plus5.isoformat(),
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.json()
    # The response must report the UTC instant, not the naive local clock time.
    assert resp.json()["start_time"] == start_utc.isoformat()


def test_zero_duration_booking_is_rejected():
    headers, room_id = _fresh_user("zerodur")
    t = _future(10)
    resp = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": t, "end_time": t},
        headers=headers,
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "INVALID_BOOKING_WINDOW"


def test_end_before_start_is_rejected():
    headers, room_id = _fresh_user("endbeforestart")
    resp = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": _future(10), "end_time": _future(9)},
        headers=headers,
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "INVALID_BOOKING_WINDOW"


def test_no_grace_window_on_past_start_time():
    headers, room_id = _fresh_user("gracewindow")
    past_start = (datetime.now(timezone.utc) - timedelta(seconds=60)).replace(microsecond=0)
    past_end = past_start + timedelta(hours=1)
    resp = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": past_start.isoformat(),
            "end_time": past_end.isoformat(),
        },
        headers=headers,
    )
    assert resp.status_code == 400, (
        f"expected 400 INVALID_BOOKING_WINDOW (no grace window), got {resp.status_code}: {resp.json()}"
    )
    assert resp.json()["code"] == "INVALID_BOOKING_WINDOW"


def test_back_to_back_bookings_are_allowed():
    headers, room_id = _fresh_user("b2b")
    base = (datetime.now(timezone.utc) + timedelta(hours=20)).replace(microsecond=0)
    s1, e1 = base, base + timedelta(hours=1)
    s2, e2 = e1, e1 + timedelta(hours=1)

    b1 = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": s1.isoformat(), "end_time": e1.isoformat()},
        headers=headers,
    )
    assert b1.status_code == 201, b1.json()

    b2 = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": s2.isoformat(), "end_time": e2.isoformat()},
        headers=headers,
    )
    assert b2.status_code == 201, (
        f"expected 201 (back-to-back allowed), got {b2.status_code}: {b2.json()}"
    )


def test_overlapping_bookings_still_conflict():
    headers, room_id = _fresh_user("overlap")
    base = (datetime.now(timezone.utc) + timedelta(hours=20)).replace(microsecond=0)
    s1, e1 = base, base + timedelta(hours=2)
    s2, e2 = base + timedelta(hours=1), base + timedelta(hours=3)

    b1 = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": s1.isoformat(), "end_time": e1.isoformat()},
        headers=headers,
    )
    assert b1.status_code == 201

    b2 = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": s2.isoformat(), "end_time": e2.isoformat()},
        headers=headers,
    )
    assert b2.status_code == 409
    assert b2.json()["code"] == "ROOM_CONFLICT"
