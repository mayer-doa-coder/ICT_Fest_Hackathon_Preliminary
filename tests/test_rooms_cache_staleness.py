"""Tests for room endpoint cache staleness bugs (Rules 12, 13)."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _org(prefix: str) -> str:
    return f"{prefix}-{datetime.now().timestamp()}"


def _future(hours: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(
        minute=0, second=0, microsecond=0
    ).isoformat()


def _register_and_login(org_name: str, username: str, password: str) -> str:
    """Register a user and return access_token."""
    client.post(
        "/auth/register",
        json={"org_name": org_name, "username": username, "password": password},
    )
    login = client.post(
        "/auth/login",
        json={"org_name": org_name, "username": username, "password": password},
    )
    return login.json()["access_token"]


def test_availability_cache_invalidated_on_booking_cancel():
    """Rule 13: availability must reflect current state immediately, including
    after a cancellation. GET /rooms/{id}/availability caches its result and
    POST /bookings/{id}/cancel must invalidate that cache entry.
    """
    org = _org("avail-cancel")
    token = _register_and_login(org, "alice", "pw123")

    room = client.post(
        "/rooms",
        json={"name": "Test Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    room_id = room["id"]

    start = _future(24)
    end = _future(26)
    tomorrow_date = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()

    booking = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": start, "end_time": end},
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    booking_id = booking["id"]

    # Warm the availability cache for this room/date.
    avail_before = client.get(
        f"/rooms/{room_id}/availability?date={tomorrow_date}",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    assert len(avail_before["busy"]) == 1, "before cancel: expected 1 busy interval"

    cancel_resp = client.post(
        f"/bookings/{booking_id}/cancel",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert cancel_resp.status_code == 200, f"cancel failed: {cancel_resp.status_code} {cancel_resp.text}"

    avail_after = client.get(
        f"/rooms/{room_id}/availability?date={tomorrow_date}",
        headers={"Authorization": f"Bearer {token}"},
    ).json()

    assert len(avail_after["busy"]) == 0, (
        f"BUG: availability still shows {len(avail_after['busy'])} busy interval(s) "
        f"after cancellation (rule 13: must reflect current state immediately)"
    )
