"""Rule 12 (Usage report): must reflect current state immediately.

GET /admin/usage-report caches its result keyed by (org_id, from, to).
cancel_booking correctly invalidates that cache; create_booking does not.
"""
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


def test_usage_report_reflects_new_booking_immediately():
    org = _org("usage-report-stale")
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

    room = client.post(
        "/rooms",
        json={"name": "Report Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers=headers,
    ).json()

    today = datetime.now(timezone.utc).date().isoformat()
    far_future = (datetime.now(timezone.utc) + timedelta(days=7)).date().isoformat()

    # Warm the usage-report cache for this date range with zero bookings.
    report_before = client.get(
        f"/admin/usage-report?from={today}&to={far_future}",
        headers=headers,
    ).json()
    room_row_before = next(r for r in report_before["rooms"] if r["room_id"] == room["id"])
    assert room_row_before["confirmed_bookings"] == 0

    # Create a booking that falls inside that same range.
    start = _future(24)
    end = _future(26)
    booking = client.post(
        "/bookings",
        json={"room_id": room["id"], "start_time": start, "end_time": end},
        headers=headers,
    ).json()
    assert booking.get("id") is not None, f"booking creation failed: {booking}"

    report_after = client.get(
        f"/admin/usage-report?from={today}&to={far_future}",
        headers=headers,
    ).json()
    room_row_after = next(r for r in report_after["rooms"] if r["room_id"] == room["id"])

    assert room_row_after["confirmed_bookings"] == 1, (
        f"BUG: usage-report still shows {room_row_after['confirmed_bookings']} confirmed "
        f"bookings after a new booking was created in-range (rule 12: must reflect "
        f"current state immediately)"
    )
    assert room_row_after["revenue_cents"] == booking["price_cents"]
