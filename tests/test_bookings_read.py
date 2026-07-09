"""Targeted tests for GET /bookings and GET /bookings/{id} (rules #1, #9, #10, #11)."""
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


def _make_room(headers: dict) -> int:
    room = client.post(
        "/rooms", json={"name": "R", "capacity": 4, "hourly_rate_cents": 1000}, headers=headers
    )
    return room.json()["id"]


def test_list_bookings_sorted_ascending_by_start_time():
    org = f"listorder-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)

    # Create out of order: 40h, 10h, 25h from now.
    hours = [40, 10, 25]
    created_ids = []
    for h in hours:
        b = client.post(
            "/bookings",
            json={"room_id": room_id, "start_time": _future(h), "end_time": _future(h + 1)},
            headers=headers,
        )
        assert b.status_code == 201, b.json()
        created_ids.append(b.json()["id"])

    listing = client.get("/bookings?page=1&limit=10", headers=headers)
    assert listing.status_code == 200
    items = listing.json()["items"]
    start_times = [it["start_time"] for it in items]
    assert start_times == sorted(start_times), f"expected ascending order, got {start_times}"


def test_list_bookings_pagination_no_skip_no_repeat():
    org = f"listpage-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)

    for i in range(3):
        b = client.post(
            "/bookings",
            json={"room_id": room_id, "start_time": _future(10 + i * 2), "end_time": _future(11 + i * 2)},
            headers=headers,
        )
        assert b.status_code == 201, b.json()

    page1 = client.get("/bookings?page=1&limit=2", headers=headers)
    assert page1.status_code == 200
    assert page1.json()["total"] == 3
    assert len(page1.json()["items"]) == 2, page1.json()

    page2 = client.get("/bookings?page=2&limit=2", headers=headers)
    assert page2.status_code == 200
    assert len(page2.json()["items"]) == 1, page2.json()

    ids_page1 = {it["id"] for it in page1.json()["items"]}
    ids_page2 = {it["id"] for it in page2.json()["items"]}
    assert ids_page1.isdisjoint(ids_page2), "pages must not repeat items"
    assert len(ids_page1 | ids_page2) == 3, "pages must not skip items"


def test_list_bookings_respects_limit_param():
    org = f"listlimit-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)

    for i in range(3):
        b = client.post(
            "/bookings",
            json={"room_id": room_id, "start_time": _future(10 + i * 2), "end_time": _future(11 + i * 2)},
            headers=headers,
        )
        assert b.status_code == 201, b.json()

    listing = client.get("/bookings?page=1&limit=2", headers=headers)
    assert listing.status_code == 200
    assert len(listing.json()["items"]) == 2, (
        f"expected limit=2 to cap results at 2, got {len(listing.json()['items'])}: {listing.json()}"
    )


def test_get_booking_start_time_matches_actual_start():
    org = f"getstart-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)

    b = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": _future(30), "end_time": _future(31)},
        headers=headers,
    )
    assert b.status_code == 201
    created_start_time = b.json()["start_time"]

    detail = client.get(f"/bookings/{b.json()['id']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["start_time"] == created_start_time, (
        f"expected start_time {created_start_time!r}, got {detail.json()['start_time']!r} "
        "(looks like it was overwritten with created_at)"
    )


def test_member_cannot_read_another_members_booking():
    org = f"getvis-{datetime.now().timestamp()}"
    admin_headers = _register(org, "admin")
    room_id = _make_room(admin_headers)

    admin_booking = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": _future(20), "end_time": _future(21)},
        headers=admin_headers,
    )
    assert admin_booking.status_code == 201

    member_headers = _register(org, "member1")
    resp = client.get(f"/bookings/{admin_booking.json()['id']}", headers=member_headers)
    assert resp.status_code == 404, (
        f"expected 404 BOOKING_NOT_FOUND, got {resp.status_code}: {resp.json()}"
    )
    assert resp.json()["code"] == "BOOKING_NOT_FOUND"


def test_owner_can_read_own_booking():
    org = f"getownvis-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)

    b = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": _future(20), "end_time": _future(21)},
        headers=headers,
    )
    assert b.status_code == 201

    resp = client.get(f"/bookings/{b.json()['id']}", headers=headers)
    assert resp.status_code == 200


def test_admin_can_read_member_booking_same_org():
    org = f"getadminread-{datetime.now().timestamp()}"
    admin_headers = _register(org, "admin")
    room_id = _make_room(admin_headers)

    member_headers = _register(org, "member1")
    b = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": _future(20), "end_time": _future(21)},
        headers=member_headers,
    )
    assert b.status_code == 201

    resp = client.get(f"/bookings/{b.json()['id']}", headers=admin_headers)
    assert resp.status_code == 200
