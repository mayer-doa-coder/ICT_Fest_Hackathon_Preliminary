"""Comprehensive tests for /rooms endpoints against business rules #1, #9, #13, #14."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _org(prefix: str) -> str:
    return f"{prefix}-{datetime.now().timestamp()}"


def _future(hours: int) -> str:
    """Return an ISO 8601 datetime string hours in the future."""
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(
        minute=0, second=0, microsecond=0
    ).isoformat()


def _register_and_login(org_name: str, username: str, password: str) -> tuple[int, str, str]:
    """Register a user and return (user_id, org_id, access_token)."""
    reg = client.post(
        "/auth/register",
        json={"org_name": org_name, "username": username, "password": password},
    )
    assert reg.status_code == 201
    user_id = reg.json()["user_id"]
    org_id = reg.json()["org_id"]

    login = client.post(
        "/auth/login",
        json={"org_name": org_name, "username": username, "password": password},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    return user_id, org_id, token


# ============================================================================
# POST /rooms — Admin-only creation (Rule 9: multi-tenancy)
# ============================================================================


def test_admin_can_create_room():
    """Admin should be able to create a room."""
    org = _org("admin-create")
    _, _, admin_token = _register_and_login(org, "alice", "pw123")

    resp = client.post(
        "/rooms",
        json={"name": "Focus Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 201, f"Expected 201, got {resp.status_code}: {resp.json()}"
    body = resp.json()
    assert body["name"] == "Focus Room"
    assert body["capacity"] == 4
    assert body["hourly_rate_cents"] == 1000
    print("✓ test_admin_can_create_room: PASS")


def test_member_cannot_create_room():
    """Member should NOT be able to create a room (403 FORBIDDEN)."""
    org = _org("member-create")
    # Register admin (creates org)
    client.post(
        "/auth/register",
        json={"org_name": org, "username": "alice", "password": "pw123"},
    )
    # Register member
    client.post(
        "/auth/register",
        json={"org_name": org, "username": "bob", "password": "pw123"},
    )
    # Login as member
    login = client.post(
        "/auth/login",
        json={"org_name": org, "username": "bob", "password": "pw123"},
    )
    member_token = login.json()["access_token"]

    resp = client.post(
        "/rooms",
        json={"name": "Illegal Room", "capacity": 2, "hourly_rate_cents": 500},
        headers={"Authorization": f"Bearer {member_token}"},
    )
    assert resp.status_code == 403, (
        f"Expected 403 FORBIDDEN for member creating room, got {resp.status_code}: {resp.json()}"
    )
    print("✓ test_member_cannot_create_room: PASS")


def test_admin_cannot_create_room_in_other_org():
    """Admin of org A should not be able to create room in org B."""
    org_a = _org("orga")
    org_b = _org("orgb")

    _, org_a_id, admin_a_token = _register_and_login(org_a, "alice", "pw123")
    _, org_b_id, _ = _register_and_login(org_b, "bob", "pw123")

    # Admin from org A tries to create room (org A is auto-assigned, so this should succeed for own org).
    # But we can't specify org_id in the request, so this is more about verifying it doesn't leak to B.
    resp = client.post(
        "/rooms",
        json={"name": "Room in A", "capacity": 4, "hourly_rate_cents": 1000},
        headers={"Authorization": f"Bearer {admin_a_token}"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["org_id"] == org_a_id, f"Room should belong to org {org_a_id}, got {body['org_id']}"
    assert body["org_id"] != org_b_id, "Room should not be in org B"
    print("✓ test_admin_cannot_create_room_in_other_org: PASS")


# ============================================================================
# GET /rooms — Multi-tenancy (Rule 9)
# ============================================================================


def test_user_sees_only_own_org_rooms():
    """User should only see rooms in their own organization."""
    org_a = _org("list-orga")
    org_b = _org("list-orgb")

    _, org_a_id, admin_a_token = _register_and_login(org_a, "alice", "pw123")
    _, org_b_id, admin_b_token = _register_and_login(org_b, "bob", "pw123")

    # Admin A creates a room in org A
    room_a = client.post(
        "/rooms",
        json={"name": "Room A", "capacity": 4, "hourly_rate_cents": 1000},
        headers={"Authorization": f"Bearer {admin_a_token}"},
    ).json()

    # Admin B creates a room in org B
    room_b = client.post(
        "/rooms",
        json={"name": "Room B", "capacity": 2, "hourly_rate_cents": 500},
        headers={"Authorization": f"Bearer {admin_b_token}"},
    ).json()

    # Admin A lists rooms — should only see room_a
    resp_a = client.get(
        "/rooms",
        headers={"Authorization": f"Bearer {admin_a_token}"},
    ).json()
    room_a_ids = [r["id"] for r in resp_a]
    assert room_a["id"] in room_a_ids, f"Admin A should see their room {room_a['id']}"
    assert room_b["id"] not in room_a_ids, (
        f"Admin A should NOT see room {room_b['id']} from org B (rule 9 violation)"
    )

    # Admin B lists rooms — should only see room_b
    resp_b = client.get(
        "/rooms",
        headers={"Authorization": f"Bearer {admin_b_token}"},
    ).json()
    room_b_ids = [r["id"] for r in resp_b]
    assert room_b["id"] in room_b_ids, f"Admin B should see their room {room_b['id']}"
    assert room_a["id"] not in room_b_ids, (
        f"Admin B should NOT see room {room_a['id']} from org A (rule 9 violation)"
    )
    print("✓ test_user_sees_only_own_org_rooms: PASS")


# ============================================================================
# GET /rooms/{room_id}/availability — Cross-org access + Rule 13 (immediate consistency)
# ============================================================================


def test_cannot_access_other_org_room_availability():
    """User should get 404 (not 403) when requesting availability for another org's room."""
    org_a = _org("avail-orga")
    org_b = _org("avail-orgb")

    _, _, admin_a_token = _register_and_login(org_a, "alice", "pw123")
    _, _, admin_b_token = _register_and_login(org_b, "bob", "pw123")

    # Admin A creates room
    room_a = client.post(
        "/rooms",
        json={"name": "Room A", "capacity": 4, "hourly_rate_cents": 1000},
        headers={"Authorization": f"Bearer {admin_a_token}"},
    ).json()
    room_a_id = room_a["id"]

    # Admin B tries to access room A's availability
    today = datetime.now(timezone.utc).date().isoformat()
    resp = client.get(
        f"/rooms/{room_a_id}/availability?date={today}",
        headers={"Authorization": f"Bearer {admin_b_token}"},
    )
    assert resp.status_code == 404, (
        f"Expected 404 for cross-org room access, got {resp.status_code}: {resp.json()} (rule 9 violation)"
    )
    print("✓ test_cannot_access_other_org_room_availability: PASS")


def test_availability_reflects_current_bookings():
    """Availability should immediately reflect newly created bookings (Rule 13)."""
    org = _org("avail-consistency")
    user_id, _, token = _register_and_login(org, "alice", "pw123")

    # Create room
    room = client.post(
        "/rooms",
        json={"name": "Test Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    room_id = room["id"]

    # Get availability before booking
    today = datetime.now(timezone.utc).date().isoformat()
    avail_before = client.get(
        f"/rooms/{room_id}/availability?date={today}",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    assert len(avail_before["busy"]) == 0, "Room should have no bookings initially"

    # Create a booking for today
    start = _future(1)
    end = _future(3)
    booking = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": start, "end_time": end},
        headers={"Authorization": f"Bearer {token}"},
    ).json()

    # Get availability after booking — should immediately show the busy interval
    avail_after = client.get(
        f"/rooms/{room_id}/availability?date={today}",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    assert len(avail_after["busy"]) == 1, (
        f"Availability should immediately reflect booking (rule 13). Got {len(avail_after['busy'])} busy intervals"
    )
    assert avail_after["busy"][0]["start_time"] == booking["start_time"]
    assert avail_after["busy"][0]["end_time"] == booking["end_time"]
    print("✓ test_availability_reflects_current_bookings: PASS")


# ============================================================================
# GET /rooms/{room_id}/stats — Cross-org access + Rule 14 (consistency)
# ============================================================================


def test_cannot_access_other_org_room_stats():
    """User should get 404 when requesting stats for another org's room."""
    org_a = _org("stats-orga")
    org_b = _org("stats-orgb")

    _, _, admin_a_token = _register_and_login(org_a, "alice", "pw123")
    _, _, admin_b_token = _register_and_login(org_b, "bob", "pw123")

    # Admin A creates room
    room_a = client.post(
        "/rooms",
        json={"name": "Room A", "capacity": 4, "hourly_rate_cents": 1000},
        headers={"Authorization": f"Bearer {admin_a_token}"},
    ).json()
    room_a_id = room_a["id"]

    # Admin B tries to access stats
    resp = client.get(
        f"/rooms/{room_a_id}/stats",
        headers={"Authorization": f"Bearer {admin_b_token}"},
    )
    assert resp.status_code == 404, (
        f"Expected 404 for cross-org room stats, got {resp.status_code}: {resp.json()} (rule 9 violation)"
    )
    print("✓ test_cannot_access_other_org_room_stats: PASS")


def test_stats_reflect_confirmed_bookings():
    """Stats should match the count and revenue of confirmed bookings (Rule 14)."""
    org = _org("stats-consistency")
    user_id, _, token = _register_and_login(org, "alice", "pw123")

    # Create room
    room = client.post(
        "/rooms",
        json={"name": "Test Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    room_id = room["id"]

    # Check stats before any bookings
    stats_before = client.get(
        f"/rooms/{room_id}/stats",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    assert stats_before["total_confirmed_bookings"] == 0
    assert stats_before["total_revenue_cents"] == 0

    # Create a 2-hour booking (rate is 1000 cents/hour = 2000 cents total)
    start = _future(1)
    end = _future(3)
    booking = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": start, "end_time": end},
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    expected_price = booking["price_cents"]

    # Check stats after booking
    stats_after = client.get(
        f"/rooms/{room_id}/stats",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    assert stats_after["total_confirmed_bookings"] == 1, (
        f"Stats should show 1 confirmed booking, got {stats_after['total_confirmed_bookings']}"
    )
    assert stats_after["total_revenue_cents"] == expected_price, (
        f"Stats revenue should be {expected_price}, got {stats_after['total_revenue_cents']}"
    )
    print("✓ test_stats_reflect_confirmed_bookings: PASS")
