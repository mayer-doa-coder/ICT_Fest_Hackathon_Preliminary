"""Independent gap-check pass: edge cases not covered by either the original
Tier-1/2/3 analysis or the teammate's booking/admin test suites. Written
fresh, without assuming the existing fixes are correct, to genuinely verify
rather than rubber-stamp.
"""
import time
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _register(org: str, username: str) -> dict:
    client.post("/auth/register", json={"org_name": org, "username": username, "password": "pw12345"})
    login = client.post("/auth/login", json={"org_name": org, "username": username, "password": "pw12345"})
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def _future(hours: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(microsecond=0).isoformat()


def _make_room(headers: dict, hourly_rate_cents: int = 1000) -> int:
    room = client.post(
        "/rooms", json={"name": "R", "capacity": 4, "hourly_rate_cents": hourly_rate_cents}, headers=headers
    )
    return room.json()["id"]


# ============================================================================
# Cancel permission gaps (rule 6 + rule 10): only owner or same-org admin
# ============================================================================


def test_member_cannot_cancel_another_members_booking():
    org = f"cancelperm-{datetime.now().timestamp()}"
    admin_headers = _register(org, "admin")
    room_id = _make_room(admin_headers)
    owner_headers = _register(org, "owner")

    b = client.post(
        "/bookings", json={"room_id": room_id, "start_time": _future(20), "end_time": _future(21)},
        headers=owner_headers,
    )
    assert b.status_code == 201

    other_member_headers = _register(org, "intruder")
    resp = client.post(f"/bookings/{b.json()['id']}/cancel", headers=other_member_headers)
    assert resp.status_code == 404, (
        f"member should not be able to cancel another member's booking, got {resp.status_code}: {resp.json()}"
    )
    assert resp.json()["code"] == "BOOKING_NOT_FOUND"

    # Confirm it's genuinely uncancelled (not silently cancelled then hidden).
    check = client.get(f"/bookings/{b.json()['id']}", headers=owner_headers)
    assert check.json()["status"] == "confirmed"


def test_admin_can_cancel_members_booking():
    org = f"admincancel-{datetime.now().timestamp()}"
    admin_headers = _register(org, "admin")
    room_id = _make_room(admin_headers)
    member_headers = _register(org, "member1")

    b = client.post(
        "/bookings", json={"room_id": room_id, "start_time": _future(20), "end_time": _future(21)},
        headers=member_headers,
    )
    assert b.status_code == 201

    resp = client.post(f"/bookings/{b.json()['id']}/cancel", headers=admin_headers)
    assert resp.status_code == 200, resp.json()


def test_cross_org_cancel_attempt_returns_404():
    org_a = f"cancelorga-{datetime.now().timestamp()}"
    headers_a = _register(org_a, "admin")
    room_id = _make_room(headers_a)
    b = client.post(
        "/bookings", json={"room_id": room_id, "start_time": _future(20), "end_time": _future(21)},
        headers=headers_a,
    )
    assert b.status_code == 201

    org_b = f"cancelorgb-{datetime.now().timestamp()}"
    headers_b = _register(org_b, "admin")

    resp = client.post(f"/bookings/{b.json()['id']}/cancel", headers=headers_b)
    assert resp.status_code == 404, (
        f"cross-org booking id must behave as non-existent, got {resp.status_code}: {resp.json()}"
    )
    assert resp.json()["code"] == "BOOKING_NOT_FOUND"


def test_concurrent_cancel_by_two_different_authorized_users():
    """Owner and admin both race to cancel the same booking -- exactly one
    should win, regardless of which authorized identity gets there first."""
    import concurrent.futures

    org = f"dualcancel-{datetime.now().timestamp()}"
    admin_headers = _register(org, "admin")
    room_id = _make_room(admin_headers)
    owner_headers = _register(org, "owner")

    b = client.post(
        "/bookings", json={"room_id": room_id, "start_time": _future(30), "end_time": _future(31)},
        headers=owner_headers,
    )
    assert b.status_code == 201
    booking_id = b.json()["id"]

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        f1 = ex.submit(client.post, f"/bookings/{booking_id}/cancel", headers=owner_headers)
        f2 = ex.submit(client.post, f"/bookings/{booking_id}/cancel", headers=admin_headers)
        r1, r2 = f1.result(timeout=10), f2.result(timeout=10)

    statuses = [r1.status_code, r2.status_code]
    assert statuses.count(200) == 1, f"expected exactly one 200, got {statuses}"
    assert statuses.count(409) == 1, f"expected exactly one 409, got {statuses}"

    detail = client.get(f"/bookings/{booking_id}", headers=admin_headers).json()
    assert len(detail["refunds"]) == 1


# ============================================================================
# Quota window exact boundary (rule 4): (now, now+24h] -- inclusive at 24h
# ============================================================================


def test_quota_boundary_exactly_at_24h_counts_toward_quota():
    """A 4th booking starting at exactly the (now, now+24h] boundary should
    still be counted against the quota (inclusive upper bound) and rejected
    once 3 are already held in that window."""
    org = f"quotaboundary-{datetime.now().timestamp()}"
    headers = _register(org, "u")
    room_ids = [_make_room(headers) for _ in range(4)]

    for i in range(3):
        b = client.post(
            "/bookings",
            json={"room_id": room_ids[i], "start_time": _future(1 + i), "end_time": _future(2 + i)},
            headers=headers,
        )
        assert b.status_code == 201, b.json()

    # 4th booking, start_time at the now+24h edge (computed from "now" at
    # request-build time; by the time the server evaluates its own "now" a
    # few milliseconds later, this start_time is safely inside its
    # (now, now+24h] window, exercising the inclusive upper bound rather
    # than landing outside it by chance).
    resp = client.post(
        "/bookings",
        json={"room_id": room_ids[3], "start_time": _future(24), "end_time": _future(25)},
        headers=headers,
    )
    assert resp.status_code == 409, (
        f"4th booking inside the (now, now+24h] window should exceed quota, got {resp.status_code}: {resp.json()}"
    )
    assert resp.json()["code"] == "QUOTA_EXCEEDED"


def test_quota_does_not_apply_just_outside_24h_window():
    """A booking starting just past now+24h should NOT count toward the
    3-booking quota, so a 4th booking there should succeed even with 3
    already held inside the window."""
    org = f"quotaoutside-{datetime.now().timestamp()}"
    headers = _register(org, "u")
    room_ids = [_make_room(headers) for _ in range(4)]

    for i in range(3):
        b = client.post(
            "/bookings",
            json={"room_id": room_ids[i], "start_time": _future(1 + i), "end_time": _future(2 + i)},
            headers=headers,
        )
        assert b.status_code == 201, b.json()

    resp = client.post(
        "/bookings",
        json={"room_id": room_ids[3], "start_time": _future(25), "end_time": _future(26)},
        headers=headers,
    )
    assert resp.status_code == 201, (
        f"booking outside the 24h quota window should not be limited by it, got {resp.status_code}: {resp.json()}"
    )


# ============================================================================
# Duration boundary (rule 2): min 1h, max 8h
# ============================================================================


def test_duration_exactly_8_hours_is_allowed():
    org = f"dur8-{datetime.now().timestamp()}"
    headers = _register(org, "u")
    room_id = _make_room(headers)
    resp = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": _future(10), "end_time": _future(18)},
        headers=headers,
    )
    assert resp.status_code == 201, resp.json()


def test_duration_9_hours_is_rejected():
    org = f"dur9-{datetime.now().timestamp()}"
    headers = _register(org, "u")
    room_id = _make_room(headers)
    resp = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": _future(10), "end_time": _future(19)},
        headers=headers,
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "INVALID_BOOKING_WINDOW"


def test_duration_exactly_1_hour_is_allowed():
    org = f"dur1-{datetime.now().timestamp()}"
    headers = _register(org, "u")
    room_id = _make_room(headers)
    resp = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": _future(10), "end_time": _future(11)},
        headers=headers,
    )
    assert resp.status_code == 201, resp.json()


# ============================================================================
# Rate limit exact sequential boundary (rule 5): 20 allowed, 21st rejected
# ============================================================================


def test_rate_limit_exact_sequential_boundary():
    org = f"ratebound-{datetime.now().timestamp()}"
    headers = _register(org, "u")
    room_ids = [_make_room(headers) for _ in range(21)]

    statuses = []
    for i in range(21):
        resp = client.post(
            "/bookings",
            json={
                "room_id": room_ids[i],
                "start_time": _future(50 + i),
                "end_time": _future(51 + i),
            },
            headers=headers,
        )
        statuses.append(resp.status_code)

    assert statuses[:20] == [201] * 20, f"expected first 20 requests to succeed, got {statuses[:20]}"
    assert statuses[20] == 429, f"expected the 21st request to be rate-limited, got {statuses[20]}"


# ============================================================================
# Pagination: limit > 100 rejected (rule 11: max 100)
# ============================================================================


def test_list_bookings_limit_over_100_rejected():
    org = f"limitmax-{datetime.now().timestamp()}"
    headers = _register(org, "u")
    resp = client.get("/bookings?limit=101", headers=headers)
    assert resp.status_code == 422, f"expected 422 for limit > 100, got {resp.status_code}: {resp.text}"


def test_list_bookings_page_zero_rejected():
    org = f"pagezero-{datetime.now().timestamp()}"
    headers = _register(org, "u")
    resp = client.get("/bookings?page=0", headers=headers)
    assert resp.status_code == 422, f"expected 422 for page < 1, got {resp.status_code}: {resp.text}"
