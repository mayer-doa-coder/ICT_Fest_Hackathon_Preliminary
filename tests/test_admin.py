"""Targeted tests for GET /admin/usage-report and GET /admin/export
(rules #9, #12)."""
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


def _make_room(headers: dict, hourly_rate_cents: int = 1000, name: str = "R") -> int:
    room = client.post(
        "/rooms", json={"name": name, "capacity": 4, "hourly_rate_cents": hourly_rate_cents}, headers=headers
    )
    return room.json()["id"]


def test_usage_report_counts_and_revenue_including_zero_booking_rooms():
    org = f"usagereport-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    booked_room = _make_room(headers, hourly_rate_cents=500, name="Booked")
    empty_room = _make_room(headers, hourly_rate_cents=500, name="Empty")

    start = datetime.now(timezone.utc) + timedelta(hours=10)
    start = start.replace(microsecond=0)
    end = start + timedelta(hours=2)
    date_str = start.date().isoformat()

    b = client.post(
        "/bookings",
        json={"room_id": booked_room, "start_time": start.isoformat(), "end_time": end.isoformat()},
        headers=headers,
    )
    assert b.status_code == 201, b.json()

    report = client.get(f"/admin/usage-report?from={date_str}&to={date_str}", headers=headers)
    assert report.status_code == 200
    rooms_by_id = {r["room_id"]: r for r in report.json()["rooms"]}

    assert rooms_by_id[booked_room]["confirmed_bookings"] == 1
    assert rooms_by_id[booked_room]["revenue_cents"] == 1000
    assert rooms_by_id[empty_room]["confirmed_bookings"] == 0
    assert rooms_by_id[empty_room]["revenue_cents"] == 0


def test_usage_report_is_org_scoped():
    org_a = f"reportorga-{datetime.now().timestamp()}"
    headers_a = _register(org_a, "adminA")
    _make_room(headers_a, name="RoomA")

    org_b = f"reportorgb-{datetime.now().timestamp()}"
    headers_b = _register(org_b, "adminB")

    report_b = client.get("/admin/usage-report?from=2020-01-01&to=2030-01-01", headers=headers_b)
    assert report_b.status_code == 200
    room_names = [r["room_name"] for r in report_b.json()["rooms"]]
    assert "RoomA" not in room_names


def test_export_csv_header_and_own_booking_visible():
    org = f"exportbasic-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)
    b = client.post(
        "/bookings", json={"room_id": room_id, "start_time": _future(10), "end_time": _future(11)}, headers=headers
    )
    assert b.status_code == 201, b.json()

    resp = client.get("/admin/export?include_all=true", headers=headers)
    assert resp.status_code == 200
    lines = resp.text.strip().splitlines()
    assert lines[0] == "id,reference_code,room_id,user_id,start_time,end_time,status,price_cents"
    assert any(str(b.json()["id"]) == line.split(",")[0] for line in lines[1:])


def test_export_cross_org_room_id_is_not_leaked():
    org_a = f"exportvictim-{datetime.now().timestamp()}"
    headers_a = _register(org_a, "adminA")
    room_a_id = _make_room(headers_a, hourly_rate_cents=1234, name="SecretRoom")
    booking_a = client.post(
        "/bookings",
        json={"room_id": room_a_id, "start_time": _future(10), "end_time": _future(11)},
        headers=headers_a,
    )
    assert booking_a.status_code == 201, booking_a.json()

    org_b = f"exportattacker-{datetime.now().timestamp()}"
    headers_b = _register(org_b, "adminB")

    resp = client.get(f"/admin/export?room_id={room_a_id}&include_all=true", headers=headers_b)
    assert resp.status_code == 404, (
        f"expected 404 ROOM_NOT_FOUND for a cross-org room_id, got {resp.status_code}: {resp.text}"
    )
    assert booking_a.json()["reference_code"] not in resp.text


def test_export_same_org_room_id_with_include_all_still_works():
    org = f"exportownroom-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)
    b = client.post(
        "/bookings", json={"room_id": room_id, "start_time": _future(10), "end_time": _future(11)}, headers=headers
    )
    assert b.status_code == 201, b.json()

    resp = client.get(f"/admin/export?room_id={room_id}&include_all=true", headers=headers)
    assert resp.status_code == 200
    assert b.json()["reference_code"] in resp.text
