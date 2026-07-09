"""Edge-case tests for /rooms endpoints: GET /rooms, POST /rooms,
GET /rooms/{id}/availability, GET /rooms/{id}/stats.

Every assertion here uses `assert` (not print+return) so pytest actually
fails when behavior is wrong.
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


def _register_and_login(org_name: str, username: str, password: str) -> str:
    client.post(
        "/auth/register",
        json={"org_name": org_name, "username": username, "password": password},
    )
    login = client.post(
        "/auth/login",
        json={"org_name": org_name, "username": username, "password": password},
    )
    return login.json()["access_token"]


def _create_room(token: str, name="Room", capacity=4, rate=1000) -> dict:
    return client.post(
        "/rooms",
        json={"name": name, "capacity": capacity, "hourly_rate_cents": rate},
        headers={"Authorization": f"Bearer {token}"},
    ).json()


# ============================================================================
# GET /rooms edge cases
# ============================================================================


def test_list_rooms_empty_when_none_created():
    org = _org("empty-rooms")
    token = _register_and_login(org, "alice", "pw123")
    resp = client.get("/rooms", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json() == []


def test_list_rooms_no_auth_token_401():
    resp = client.get("/rooms")
    assert resp.status_code == 401


def test_list_rooms_returns_all_org_rooms_no_truncation():
    org = _org("many-rooms")
    token = _register_and_login(org, "alice", "pw123")
    created_ids = {_create_room(token, name=f"Room {i}")["id"] for i in range(15)}
    resp = client.get("/rooms", headers={"Authorization": f"Bearer {token}"}).json()
    returned_ids = {r["id"] for r in resp}
    assert created_ids <= returned_ids, "GET /rooms should return every room in the org, unpaginated"


# ============================================================================
# POST /rooms edge cases
# ============================================================================


def test_create_room_no_auth_401():
    resp = client.post("/rooms", json={"name": "X", "capacity": 1, "hourly_rate_cents": 100})
    assert resp.status_code == 401


def test_create_room_response_schema_exact_fields():
    org = _org("schema-check")
    token = _register_and_login(org, "alice", "pw123")
    resp = client.post(
        "/rooms",
        json={"name": "Focus Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert set(body.keys()) == {"id", "org_id", "name", "capacity", "hourly_rate_cents"}, (
        f"POST /rooms response has unexpected fields: {body.keys()}"
    )


def test_create_room_always_scoped_to_admins_own_org_not_injectable():
    """The request body has no org_id field; confirm a room always lands in
    the creating admin's org even if extra/unexpected fields are sent."""
    org_a = _org("inject-a")
    org_b = _org("inject-b")
    token_a = _register_and_login(org_a, "alice", "pw123")
    _, = (_register_and_login(org_b, "bob", "pw123"),)  # just to allocate org_b id

    # Try sneaking an org_id into the payload — schema should ignore/reject unknown fields
    # gracefully rather than letting it override the authenticated admin's org.
    resp = client.post(
        "/rooms",
        json={"name": "Sneaky", "capacity": 1, "hourly_rate_cents": 1, "org_id": 999999},
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert resp.status_code == 201
    body = resp.json()
    # Must be the admin's real org, not the injected 999999.
    assert body["org_id"] != 999999


# ============================================================================
# GET /rooms/{id}/availability edge cases
# ============================================================================


def test_availability_nonexistent_room_404():
    org = _org("avail-404")
    token = _register_and_login(org, "alice", "pw123")
    today = datetime.now(timezone.utc).date().isoformat()
    resp = client.get(
        f"/rooms/999999999/availability?date={today}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "ROOM_NOT_FOUND"


def test_availability_invalid_date_format_400():
    org = _org("avail-baddate")
    token = _register_and_login(org, "alice", "pw123")
    room = _create_room(token)
    resp = client.get(
        f"/rooms/{room['id']}/availability?date=not-a-date",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "INVALID_BOOKING_WINDOW"


def test_availability_excludes_cancelled_bookings():
    org = _org("avail-cancelled")
    token = _register_and_login(org, "alice", "pw123")
    room = _create_room(token)

    start = _future(24)
    end = _future(26)
    date = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()

    booking = client.post(
        "/bookings",
        json={"room_id": room["id"], "start_time": start, "end_time": end},
        headers={"Authorization": f"Bearer {token}"},
    ).json()

    cancel = client.post(
        f"/bookings/{booking['id']}/cancel",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert cancel.status_code == 200

    avail = client.get(
        f"/rooms/{room['id']}/availability?date={date}",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    assert avail["busy"] == [], "cancelled bookings must not appear as busy intervals"


def test_availability_does_not_leak_bookings_from_other_dates():
    org = _org("avail-date-scope")
    token = _register_and_login(org, "alice", "pw123")
    room = _create_room(token)

    # Booking on day+1
    start_d1 = _future(24)
    end_d1 = _future(25)
    date_d1 = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    client.post(
        "/bookings",
        json={"room_id": room["id"], "start_time": start_d1, "end_time": end_d1},
        headers={"Authorization": f"Bearer {token}"},
    )

    # Booking on day+3 (different date)
    start_d3 = _future(24 * 3)
    end_d3 = _future(24 * 3 + 1)
    date_d3 = (datetime.now(timezone.utc) + timedelta(days=3)).date().isoformat()
    client.post(
        "/bookings",
        json={"room_id": room["id"], "start_time": start_d3, "end_time": end_d3},
        headers={"Authorization": f"Bearer {token}"},
    )

    # Querying day+1 should show exactly 1 busy interval, not both.
    avail_d1 = client.get(
        f"/rooms/{room['id']}/availability?date={date_d1}",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    assert len(avail_d1["busy"]) == 1, (
        f"day+1 availability leaked bookings from other dates: {avail_d1['busy']}"
    )

    avail_d3 = client.get(
        f"/rooms/{room['id']}/availability?date={date_d3}",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    assert len(avail_d3["busy"]) == 1


def test_availability_sorted_ascending_by_start_time():
    org = _org("avail-sort")
    token = _register_and_login(org, "alice", "pw123")
    room = _create_room(token)

    date = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()

    # Create bookings out of chronological order.
    for hours_offset in (28, 24, 30):  # tomorrow +4h, +0h, +6h
        start = _future(hours_offset)
        end = _future(hours_offset + 1)
        client.post(
            "/bookings",
            json={"room_id": room["id"], "start_time": start, "end_time": end},
            headers={"Authorization": f"Bearer {token}"},
        )

    avail = client.get(
        f"/rooms/{room['id']}/availability?date={date}",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    starts = [b["start_time"] for b in avail["busy"]]
    assert starts == sorted(starts), f"busy intervals not sorted ascending: {starts}"


def test_availability_reflects_new_booking_immediately_no_stale_cache():
    """Query availability BEFORE any booking exists (cold cache miss, caches
    empty result), then create a booking for that same date and re-query —
    must show the new booking, not the cached empty result."""
    org = _org("avail-immediate")
    token = _register_and_login(org, "alice", "pw123")
    room = _create_room(token)

    date = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()

    # Warm cache with an empty result.
    avail_empty = client.get(
        f"/rooms/{room['id']}/availability?date={date}",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    assert avail_empty["busy"] == []

    start = _future(24)
    end = _future(25)
    client.post(
        "/bookings",
        json={"room_id": room["id"], "start_time": start, "end_time": end},
        headers={"Authorization": f"Bearer {token}"},
    )

    avail_after = client.get(
        f"/rooms/{room['id']}/availability?date={date}",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    assert len(avail_after["busy"]) == 1, (
        "BUG: availability cache served a stale empty result after a new booking was created"
    )


# ============================================================================
# GET /rooms/{id}/stats edge cases
# ============================================================================


def test_stats_nonexistent_room_404():
    org = _org("stats-404")
    token = _register_and_login(org, "alice", "pw123")
    resp = client.get(
        "/rooms/999999999/stats",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "ROOM_NOT_FOUND"


def test_stats_zero_for_new_room():
    org = _org("stats-zero")
    token = _register_and_login(org, "alice", "pw123")
    room = _create_room(token)
    stats = client.get(
        f"/rooms/{room['id']}/stats",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    assert stats == {
        "room_id": room["id"],
        "total_confirmed_bookings": 0,
        "total_revenue_cents": 0,
    }


def test_stats_after_mixed_create_and_cancel():
    """Create 3 bookings, cancel 1: stats should show 2 confirmed and revenue
    equal to the sum of the 2 remaining bookings' price_cents (not reduced by
    the refund percentage — stats track confirmed booking revenue, not
    actual money kept)."""
    org = _org("stats-mixed")
    token = _register_and_login(org, "alice", "pw123")
    room = _create_room(token, rate=1000)

    bookings = []
    for i in range(3):
        start = _future(48 * (i + 1))
        end = _future(48 * (i + 1) + 2)  # 2h => 2000 cents each
        b = client.post(
            "/bookings",
            json={"room_id": room["id"], "start_time": start, "end_time": end},
            headers={"Authorization": f"Bearer {token}"},
        ).json()
        bookings.append(b)

    cancel = client.post(
        f"/bookings/{bookings[0]['id']}/cancel",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert cancel.status_code == 200

    stats = client.get(
        f"/rooms/{room['id']}/stats",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    expected_revenue = bookings[1]["price_cents"] + bookings[2]["price_cents"]
    assert stats["total_confirmed_bookings"] == 2
    assert stats["total_revenue_cents"] == expected_revenue


def test_stats_no_auth_401():
    org = _org("stats-noauth")
    token = _register_and_login(org, "alice", "pw123")
    room = _create_room(token)
    resp = client.get(f"/rooms/{room['id']}/stats")
    assert resp.status_code == 401
