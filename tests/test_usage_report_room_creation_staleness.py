"""Rule 12 (Usage report): must include every room in the org, including
rooms with zero bookings, and must reflect current state immediately.

Hypothesis under test: if an admin warms the usage-report cache for a date
range BEFORE creating a new room, does the cached report ever pick up the
new room, or does it stay stuck at the room list from when it was cached?
"""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _org(prefix: str) -> str:
    return f"{prefix}-{datetime.now().timestamp()}"


def test_usage_report_includes_room_created_after_cache_warm():
    org = _org("report-newroom")
    client.post(
        "/auth/register",
        json={"org_name": org, "username": "alice", "password": "pw12345"},
    )
    login = client.post(
        "/auth/login",
        json={"org_name": org, "username": "alice", "password": "pw12345"},
    )
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    room_a = client.post(
        "/rooms",
        json={"name": "Room A", "capacity": 4, "hourly_rate_cents": 1000},
        headers=headers,
    ).json()

    today = datetime.now(timezone.utc).date().isoformat()
    far_future = (datetime.now(timezone.utc) + timedelta(days=7)).date().isoformat()

    # Warm the cache: report should show only Room A so far, with zero bookings.
    report_before = client.get(
        f"/admin/usage-report?from={today}&to={far_future}",
        headers=headers,
    ).json()
    room_ids_before = {r["room_id"] for r in report_before["rooms"]}
    assert room_ids_before == {room_a["id"]}

    # Now create a second room.
    room_b = client.post(
        "/rooms",
        json={"name": "Room B", "capacity": 2, "hourly_rate_cents": 500},
        headers=headers,
    ).json()

    report_after = client.get(
        f"/admin/usage-report?from={today}&to={far_future}",
        headers=headers,
    ).json()
    room_ids_after = {r["room_id"] for r in report_after["rooms"]}

    assert room_b["id"] in room_ids_after, (
        f"BUG: usage-report cache is stale after creating a new room -- "
        f"room {room_b['id']} missing from report rooms {room_ids_after} "
        f"(rule 12: must include every room in the org, including zero-booking "
        f"rooms, and reflect current state immediately)"
    )
