"""Concurrency tests for booking creation/cancellation (rules #3, #4, #5, #6,
#7, #14, #16 and Liveness rule #16... see business-rules doc for numbering).

These fire real concurrent requests via a thread pool against the shared
TestClient/app, since FastAPI's sync `def` endpoints run on a real worker
thread pool under the hood (anyio.to_thread), so genuine races are
observable here.
"""
import concurrent.futures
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


def _make_room(headers: dict, hourly_rate_cents: int = 1000) -> int:
    room = client.post(
        "/rooms", json={"name": "R", "capacity": 4, "hourly_rate_cents": hourly_rate_cents}, headers=headers
    )
    return room.json()["id"]


def test_concurrent_cancel_of_same_booking_refunds_exactly_once():
    org = f"conccancel-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)
    b = client.post(
        "/bookings", json={"room_id": room_id, "start_time": _future(30), "end_time": _future(31)}, headers=headers
    )
    assert b.status_code == 201, b.json()
    booking_id = b.json()["id"]

    N = 8
    with concurrent.futures.ThreadPoolExecutor(max_workers=N) as ex:
        futures = [
            ex.submit(client.post, f"/bookings/{booking_id}/cancel", headers=headers) for _ in range(N)
        ]
        results = [f.result(timeout=20) for f in futures]

    statuses = [r.status_code for r in results]
    assert statuses.count(200) == 1, f"expected exactly one 200, got statuses={statuses}"
    assert statuses.count(409) == N - 1, f"expected the rest to be 409 ALREADY_CANCELLED, got statuses={statuses}"

    detail = client.get(f"/bookings/{booking_id}", headers=headers)
    assert len(detail.json()["refunds"]) == 1, (
        f"expected exactly one RefundLog entry, got {detail.json()['refunds']}"
    )


def test_concurrent_booking_creation_produces_unique_reference_codes():
    org = f"concref-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    N = 12
    room_ids = [_make_room(headers) for _ in range(N)]

    def _create(i):
        # Distinct rooms and times >24h out to dodge ROOM_CONFLICT and
        # QUOTA_EXCEEDED, isolating the reference-code race.
        return client.post(
            "/bookings",
            json={
                "room_id": room_ids[i],
                "start_time": _future(30 + i),
                "end_time": _future(31 + i),
            },
            headers=headers,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=N) as ex:
        futures = [ex.submit(_create, i) for i in range(N)]
        results = [f.result(timeout=20) for f in futures]

    statuses = [r.status_code for r in results]
    assert all(s == 201 for s in statuses), f"expected all 201, got {statuses}: {[r.json() for r in results]}"
    codes = [r.json()["reference_code"] for r in results]
    assert len(set(codes)) == len(codes), f"expected unique reference codes, got {codes}"


def test_rate_limit_holds_under_concurrent_requests():
    org = f"concrate-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    N = 30
    room_ids = [_make_room(headers) for _ in range(N)]

    def _create(i):
        # All >24h out and on distinct rooms so only the rate limiter (not
        # quota or room conflict) can produce a non-201 status.
        return client.post(
            "/bookings",
            json={
                "room_id": room_ids[i],
                "start_time": _future(50 + i),
                "end_time": _future(51 + i),
            },
            headers=headers,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=N) as ex:
        futures = [ex.submit(_create, i) for i in range(N)]
        results = [f.result(timeout=30) for f in futures]

    statuses = [r.status_code for r in results]
    created = statuses.count(201)
    limited = statuses.count(429)
    assert created <= 20, f"rate limit must hold under concurrency: expected <=20 created, got {created} ({statuses})"
    assert limited >= 1, f"expected at least one 429 RATE_LIMITED among {N} concurrent requests, got {statuses}"
    assert created + limited == N, f"unexpected status codes: {statuses}"


def test_stats_consistent_after_concurrent_creation_burst():
    org = f"concstats-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers, hourly_rate_cents=700)
    N = 10

    def _create(i):
        return client.post(
            "/bookings",
            json={
                "room_id": room_id,
                "start_time": _future(40 + i * 2),
                "end_time": _future(41 + i * 2),
            },
            headers=headers,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=N) as ex:
        futures = [ex.submit(_create, i) for i in range(N)]
        results = [f.result(timeout=20) for f in futures]

    assert all(r.status_code == 201 for r in results), [r.json() for r in results]

    stats = client.get(f"/rooms/{room_id}/stats", headers=headers)
    assert stats.status_code == 200
    assert stats.json()["total_confirmed_bookings"] == N, stats.json()
    assert stats.json()["total_revenue_cents"] == N * 700, stats.json()


def test_no_double_booking_under_concurrent_requests_same_slot():
    org = f"concconflict-{datetime.now().timestamp()}"
    admin_headers = _register(org, "admin")
    room_id = _make_room(admin_headers)

    N = 6
    member_headers = [_register(org, f"member{i}") for i in range(N)]
    start = _future(80)
    end = _future(81)

    def _book(headers):
        return client.post(
            "/bookings", json={"room_id": room_id, "start_time": start, "end_time": end}, headers=headers
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=N) as ex:
        futures = [ex.submit(_book, h) for h in member_headers]
        results = [f.result(timeout=20) for f in futures]

    statuses = [r.status_code for r in results]
    assert statuses.count(201) == 1, (
        f"expected exactly one booking to win the same room/slot under concurrency, got statuses={statuses}"
    )
    assert statuses.count(409) == N - 1, f"expected the rest to be 409 ROOM_CONFLICT, got statuses={statuses}"
    for r in results:
        if r.status_code == 409:
            assert r.json()["code"] == "ROOM_CONFLICT", r.json()


def test_quota_holds_under_concurrent_requests():
    org = f"concquota-{datetime.now().timestamp()}"
    headers = _register(org, "quser")
    N = 6
    room_ids = [_make_room(headers) for _ in range(N)]

    def _book(i):
        # Distinct rooms so only the per-user quota (not room conflict) can
        # produce a non-201, all inside the (now, now+24h] quota window.
        return client.post(
            "/bookings",
            json={
                "room_id": room_ids[i],
                "start_time": _future(2 + i * 0.1),
                "end_time": _future(3 + i * 0.1),
            },
            headers=headers,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=N) as ex:
        futures = [ex.submit(_book, i) for i in range(N)]
        results = [f.result(timeout=20) for f in futures]

    statuses = [r.status_code for r in results]
    created = statuses.count(201)
    exceeded = statuses.count(409)
    assert created <= 3, f"quota must hold under concurrency: expected <=3 created, got {created} ({statuses})"
    assert created + exceeded == N, f"unexpected status codes: {statuses}"
    for r in results:
        if r.status_code == 409:
            assert r.json()["code"] == "QUOTA_EXCEEDED", r.json()


def test_no_deadlock_on_concurrent_create_and_cancel():
    org = f"concdeadlock-{datetime.now().timestamp()}"
    headers = _register(org, "admin")
    room_id = _make_room(headers)

    # Pre-create some bookings to cancel concurrently with new creations.
    existing_ids = []
    for i in range(4):
        b = client.post(
            "/bookings",
            json={"room_id": room_id, "start_time": _future(60 + i * 3), "end_time": _future(61 + i * 3)},
            headers=headers,
        )
        assert b.status_code == 201, b.json()
        existing_ids.append(b.json()["id"])

    def _create(i):
        return client.post(
            "/bookings",
            json={
                "room_id": room_id,
                "start_time": _future(100 + i * 3),
                "end_time": _future(101 + i * 3),
            },
            headers=headers,
        )

    def _cancel(booking_id):
        return client.post(f"/bookings/{booking_id}/cancel", headers=headers)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futures = []
        for i in range(4):
            futures.append(ex.submit(_create, i))
        for bid in existing_ids:
            futures.append(ex.submit(_cancel, bid))

        # If create/cancel notification locks deadlock, this raises
        # TimeoutError instead of hanging the whole test suite forever.
        results = [f.result(timeout=20) for f in futures]

    # Liveness: every request must have actually completed with *some* status.
    assert len(results) == 8
    for r in results:
        assert r.status_code in (200, 201, 409), (r.status_code, r.text)
