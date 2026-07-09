"""GET /bookings/{id} must return the booking's actual start_time, not its
created_at timestamp (API contract, Section 5: Booking response schema).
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


def test_get_booking_detail_start_time_matches_creation_start_time():
    org = _org("booking-detail-start-time")
    client.post(
        "/auth/register",
        json={"org_name": org, "username": "alice", "password": "pw12345"},
    )
    login = client.post(
        "/auth/login",
        json={"org_name": org, "username": "alice", "password": "pw12345"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    room = client.post(
        "/rooms",
        json={"name": "Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers=headers,
    ).json()

    start = _future(2)
    end = _future(4)
    created = client.post(
        "/bookings",
        json={"room_id": room["id"], "start_time": start, "end_time": end},
        headers=headers,
    ).json()

    detail = client.get(f"/bookings/{created['id']}", headers=headers).json()

    assert detail["start_time"] == created["start_time"], (
        f"BUG: GET /bookings/{{id}} start_time ({detail['start_time']}) does not match "
        f"the booking's actual start_time from creation ({created['start_time']}) -- "
        f"likely returning created_at instead"
    )
    assert detail["start_time"] != detail["created_at"], (
        "start_time and created_at should not be identical for a booking made well "
        "before its scheduled start"
    )
