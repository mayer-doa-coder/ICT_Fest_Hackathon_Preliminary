"""Tests for Tier 1 bugs (single request, deterministic)."""
from datetime import datetime, timedelta, timezone
import jwt

from fastapi.testclient import TestClient

from app.main import app
from app.config import JWT_SECRET, JWT_ALGORITHM

client = TestClient(app)


def _org(prefix: str) -> str:
    return f"{prefix}-{datetime.now().timestamp()}"


def _future(hours: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(
        minute=0, second=0, microsecond=0
    ).isoformat()


def _register_and_login(org_name: str, username: str, password: str) -> tuple[int, str, str]:
    """Register and login, return (user_id, org_id, access_token)."""
    reg = client.post(
        "/auth/register",
        json={"org_name": org_name, "username": username, "password": password},
    )
    user_id = reg.json()["user_id"]
    org_id = reg.json()["org_id"]

    login = client.post(
        "/auth/login",
        json={"org_name": org_name, "username": username, "password": password},
    )
    token = login.json()["access_token"]
    return user_id, org_id, token


# ============================================================================
# BUG #1: GET /bookings/{id} returns wrong start_time
# ============================================================================

def test_bug1_get_booking_returns_created_at_as_start_time():
    """Bug #1: GET /bookings/{id} overwrites start_time with created_at (line 166 of bookings.py)."""
    org = _org("bug1")
    _, _, token = _register_and_login(org, "alice", "pw123")

    # Create room
    room = client.post(
        "/rooms",
        json={"name": "Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers={"Authorization": f"Bearer {token}"},
    ).json()

    # Create booking
    start = _future(2)
    end = _future(4)
    booking_created = client.post(
        "/bookings",
        json={"room_id": room["id"], "start_time": start, "end_time": end},
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    booking_id = booking_created["id"]
    start_time_from_create = booking_created["start_time"]

    # Get booking detail
    booking_detail = client.get(
        f"/bookings/{booking_id}",
        headers={"Authorization": f"Bearer {token}"},
    ).json()

    if booking_detail["start_time"] != start_time_from_create:
        print(
            f"[FOUND] BUG #1 CONFIRMED: GET /bookings/{{id}} returns wrong start_time.\n"
            f"  Expected (from create): {start_time_from_create}\n"
            f"  Got (from detail):     {booking_detail['start_time']}\n"
            f"  (likely showing created_at instead of start_time)"
        )
        return False
    else:
        print("[PASS] BUG #1 NOT FOUND: start_time is correct in GET /bookings/{id}")
        return True


# ============================================================================
# BUG #2: Duplicate registration doesn't return 409 USERNAME_TAKEN
# ============================================================================

def test_bug2_duplicate_registration_should_409():
    """Bug #2: Registering same org+username twice returns 200 instead of 409."""
    org = _org("bug2")

    # First registration
    resp1 = client.post(
        "/auth/register",
        json={"org_name": org, "username": "alice", "password": "pw123"},
    )
    assert resp1.status_code == 201
    user_id_1 = resp1.json()["user_id"]

    # Duplicate registration (same org, same username, different password)
    resp2 = client.post(
        "/auth/register",
        json={"org_name": org, "username": "alice", "password": "different_pw"},
    )

    if resp2.status_code == 409:
        print("[PASS] BUG #2 NOT FOUND: Duplicate registration correctly returns 409")
        return True
    else:
        print(
            f"[FOUND] BUG #2 CONFIRMED: Duplicate registration returns {resp2.status_code} instead of 409.\n"
            f"  Response: {resp2.json()}"
        )
        return False


# ============================================================================
# BUG #3: GET /bookings pagination issues
# ============================================================================

def test_bug3_pagination_sort_direction():
    """Bug #3a: GET /bookings sorts descending instead of ascending."""
    org = _org("bug3a")
    _, _, token = _register_and_login(org, "alice", "pw123")

    # Create room
    room = client.post(
        "/rooms",
        json={"name": "Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers={"Authorization": f"Bearer {token}"},
    ).json()

    # Create 3 bookings with different start times
    start_times = []
    for i in range(1, 4):
        start = _future(i * 5)  # 5h, 10h, 15h from now
        end = _future(i * 5 + 2)
        booking = client.post(
            "/bookings",
            json={"room_id": room["id"], "start_time": start, "end_time": end},
            headers={"Authorization": f"Bearer {token}"},
        ).json()
        start_times.append((booking["id"], booking["start_time"]))

    # Get bookings list
    resp = client.get(
        "/bookings",
        headers={"Authorization": f"Bearer {token}"},
    ).json()

    items = resp["items"]
    if len(items) < 3:
        print(f"[FOUND] BUG #3 WARNING: Only got {len(items)} bookings, expected 3")
        return None

    # Check sort order: should be ASCENDING by start_time
    for i in range(len(items) - 1):
        if items[i]["start_time"] > items[i + 1]["start_time"]:
            print(
                f"[FOUND] BUG #3a CONFIRMED: Bookings sorted DESCENDING, not ASCENDING.\n"
                f"  Item {i}: {items[i]['start_time']}\n"
                f"  Item {i+1}: {items[i + 1]['start_time']}"
            )
            return False

    print("[PASS] BUG #3a NOT FOUND: Bookings correctly sorted ascending by start_time")
    return True


def test_bug3_pagination_offset_formula():
    """Bug #3b: GET /bookings offset formula is (page * limit) instead of ((page-1) * limit)."""
    org = _org("bug3b")
    _, _, token = _register_and_login(org, "alice", "pw123")

    # Create room
    room = client.post(
        "/rooms",
        json={"name": "Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers={"Authorization": f"Bearer {token}"},
    ).json()

    # Create 5 bookings
    for i in range(5):
        start = _future(10 + i)
        end = _future(12 + i)
        client.post(
            "/bookings",
            json={"room_id": room["id"], "start_time": start, "end_time": end},
            headers={"Authorization": f"Bearer {token}"},
        )

    # Get page 1 with limit=2 → should get items 0-1
    page1 = client.get(
        "/bookings?page=1&limit=2",
        headers={"Authorization": f"Bearer {token}"},
    ).json()

    # Get page 2 with limit=2 → should get items 2-3 (NOT items 2-3 with offset 4)
    page2 = client.get(
        "/bookings?page=2&limit=2",
        headers={"Authorization": f"Bearer {token}"},
    ).json()

    # If there's no overlap/skip between pages, the bug doesn't exist
    if page1["items"] and page2["items"]:
        last_id_p1 = page1["items"][-1]["id"]
        first_id_p2 = page2["items"][0]["id"]
        if last_id_p1 >= first_id_p2:
            print(
                f"[FOUND] BUG #3b CONFIRMED: Page offset formula is wrong. Pages overlap/skip.\n"
                f"  Page 1 last ID: {last_id_p1}\n"
                f"  Page 2 first ID: {first_id_p2}"
            )
            return False

    print("[PASS] BUG #3b NOT FOUND: Pagination offset is correct")
    return True


def test_bug3_pagination_hardcoded_limit():
    """Bug #3c: GET /bookings uses hardcoded limit=10 instead of respecting query param."""
    org = _org("bug3c")
    _, _, token = _register_and_login(org, "alice", "pw123")

    # Create room and 5 bookings
    room = client.post(
        "/rooms",
        json={"name": "Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers={"Authorization": f"Bearer {token}"},
    ).json()

    for i in range(5):
        start = _future(10 + i)
        end = _future(12 + i)
        client.post(
            "/bookings",
            json={"room_id": room["id"], "start_time": start, "end_time": end},
            headers={"Authorization": f"Bearer {token}"},
        )

    # Request with limit=2
    resp = client.get(
        "/bookings?limit=2",
        headers={"Authorization": f"Bearer {token}"},
    ).json()

    if len(resp["items"]) != 2:
        print(
            f"[FOUND] BUG #3c CONFIRMED: Hardcoded limit ignores query param.\n"
            f"  Requested limit=2, got {len(resp['items'])} items"
        )
        return False

    print("[PASS] BUG #3c NOT FOUND: Limit query param is respected")
    return True


# ============================================================================
# BUG #4: Access token TTL is 15 hours instead of 900 seconds
# ============================================================================

def test_bug4_access_token_ttl():
    """Bug #4: Access token lifetime is timedelta(minutes=900) = 15 hours, not 900 seconds."""
    org = _org("bug4")
    _, _, token = _register_and_login(org, "alice", "pw123")

    # Decode token without verification (just to extract claims)
    payload = jwt.decode(token, options={"verify_signature": False})
    iat = payload["iat"]
    exp = payload["exp"]
    ttl_seconds = exp - iat

    if ttl_seconds == 900:
        print(f"[PASS] BUG #4 NOT FOUND: Access token TTL is correct (900 seconds)")
        return True
    else:
        print(
            f"[FOUND] BUG #4 CONFIRMED: Access token TTL is {ttl_seconds} seconds.\n"
            f"  Expected: 900 seconds (15 minutes)\n"
            f"  Got: {ttl_seconds} seconds ({ttl_seconds / 3600:.1f} hours)"
        )
        return False


if __name__ == "__main__":
    print("=" * 70)
    print("TIER 1 BUG TESTS")
    print("=" * 70)
    results = {}

    print("\n[BUG #1] GET /bookings/{id} start_time field")
    results["bug1"] = test_bug1_get_booking_returns_created_at_as_start_time()

    print("\n[BUG #2] Duplicate registration 409")
    results["bug2"] = test_bug2_duplicate_registration_should_409()

    print("\n[BUG #3a] Pagination sort order")
    results["bug3a"] = test_bug3_pagination_sort_direction()

    print("\n[BUG #3b] Pagination offset formula")
    results["bug3b"] = test_bug3_pagination_offset_formula()

    print("\n[BUG #3c] Pagination hardcoded limit")
    results["bug3c"] = test_bug3_pagination_hardcoded_limit()

    print("\n[BUG #4] Access token TTL")
    results["bug4"] = test_bug4_access_token_ttl()

    print("\n" + "=" * 70)
    print("SUMMARY")
    print("=" * 70)
    bugs_found = sum(1 for v in results.values() if v is False)
    print(f"Bugs confirmed: {bugs_found} / {len(results)}")
    for bug, found in results.items():
        status = "[FOUND] FOUND" if found is False else "[PASS] NOT FOUND" if found else "? UNCLEAR"
        print(f"  {bug}: {status}")
