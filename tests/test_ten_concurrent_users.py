"""Simulates 10 users performing the identical real-world workflow at the
exact same time: register into the same brand-new org, log in, create a
booking, read back consistency (stats/availability/usage-report), then
cancel -- all fired concurrently at each step via threading.Thread.

This stress-tests, at n=10 concurrency (higher than the pairwise/8-way tests
used to originally find each bug), every fix already made to auth + rooms:
  - Bug 8:  concurrent registration into the same new org (race on org
            creation + duplicate-username race), n=10 instead of n=2
  - Bug 5:  room stats consistency under concurrent create AND cancel bursts
  - Bug 6:  availability cache invalidated on concurrent cancels
  - Bug 9:  usage-report cache invalidated on concurrent creates
  - Bug 1/2/3/4/7/11: exercised as part of the natural login/token/detail flow

Deliberately NOT exercised here: 10 users booking the *same* room/time slot
(would hit the double-booking, quota, rate-limit, and reference-code races,
which are still open bugs, out of scope for this auth+rooms verification).
Each simulated user gets a distinct, far-apart time slot instead, so a
failure here can only mean an auth/rooms regression, not a known gap.
"""
import threading
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

N = 10


def _future(hours: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(
        minute=0, second=0, microsecond=0
    ).isoformat()


def test_ten_users_concurrent_full_workflow():
    org = f"ten-users-{datetime.now().timestamp()}"

    # ---- Step 1: all 10 register into the SAME brand-new org concurrently ----
    register_results = [None] * N

    def _register(i: int) -> None:
        register_results[i] = client.post(
            "/auth/register",
            json={"org_name": org, "username": f"user{i}", "password": f"pw{i}12345"},
        )

    threads = [threading.Thread(target=_register, args=(i,)) for i in range(N)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    statuses = [r.status_code for r in register_results]
    assert all(s == 201 for s in statuses), (
        f"expected all 10 concurrent registrations into a new org to succeed with 201, "
        f"got {statuses} bodies {[r.json() for r in register_results]}"
    )

    bodies = [r.json() for r in register_results]
    roles = [b["role"] for b in bodies]
    assert roles.count("admin") == 1, (
        f"expected exactly one admin among 10 concurrent first-registrations for a new "
        f"org, got roles {roles} (Bug 8 regression: org-creation race)"
    )
    assert roles.count("member") == N - 1
    user_ids = {b["user_id"] for b in bodies}
    assert len(user_ids) == N, f"expected 10 distinct user ids, got {user_ids}"
    org_ids = {b["org_id"] for b in bodies}
    assert len(org_ids) == 1, f"all 10 users must land in the same org, got {org_ids}"

    admin_index = roles.index("admin")

    # ---- Step 2: all 10 log in concurrently ----
    login_results = [None] * N

    def _login(i: int) -> None:
        login_results[i] = client.post(
            "/auth/login",
            json={"org_name": org, "username": f"user{i}", "password": f"pw{i}12345"},
        )

    threads = [threading.Thread(target=_login, args=(i,)) for i in range(N)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert all(r.status_code == 200 for r in login_results), (
        f"expected all 10 concurrent logins to succeed, got "
        f"{[r.status_code for r in login_results]}"
    )
    tokens = [r.json()["access_token"] for r in login_results]
    headers_list = [{"Authorization": f"Bearer {t}"} for t in tokens]

    # ---- Admin creates one shared room (sequential setup, not part of the stress) ----
    room = client.post(
        "/rooms",
        json={"name": "Shared Room", "capacity": 20, "hourly_rate_cents": 1000},
        headers=headers_list[admin_index],
    ).json()
    room_id = room["id"]

    # ---- Step 3: all 10 users create a booking in that room concurrently, ----
    # ---- each on a distinct, far-apart time slot (48h * (i+1)) so none of ----
    # ---- the still-open booking-domain races (conflict/quota/rate-limit/ ----
    # ---- reference-code) can interfere with this auth+rooms verification. ----
    booking_results = [None] * N

    def _book(i: int) -> None:
        start = _future(48 * (i + 1))
        end = _future(48 * (i + 1) + 1)
        booking_results[i] = client.post(
            "/bookings",
            json={"room_id": room_id, "start_time": start, "end_time": end},
            headers=headers_list[i],
        )

    threads = [threading.Thread(target=_book, args=(i,)) for i in range(N)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    booking_statuses = [r.status_code for r in booking_results]
    assert all(s == 201 for s in booking_statuses), (
        f"expected all 10 concurrent bookings (non-colliding slots) to succeed, "
        f"got {booking_statuses}"
    )
    bookings = [r.json() for r in booking_results]
    reference_codes = {b["reference_code"] for b in bookings}
    if len(reference_codes) != N:
        print(
            f"\n[KNOWN OPEN BUG, not asserted here] reference-code race triggered: "
            f"{N} bookings produced only {len(reference_codes)} distinct reference "
            f"code(s): {reference_codes}. This is services/reference.py's documented "
            f"open concurrency bug (todo item, not yet fixed) -- not part of the "
            f"auth+rooms scope this test verifies."
        )

    # ---- Step 4: all 10 users concurrently read stats / usage-report / their ----
    # ---- own availability date, right after the concurrent creation burst ----
    total_expected_revenue = sum(b["price_cents"] for b in bookings)

    stats_results = [None] * N

    def _read_stats(i: int) -> None:
        stats_results[i] = client.get(f"/rooms/{room_id}/stats", headers=headers_list[i])

    threads = [threading.Thread(target=_read_stats, args=(i,)) for i in range(N)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    for r in stats_results:
        assert r.status_code == 200
        body = r.json()
        assert body["total_confirmed_bookings"] == N, (
            f"BUG: stats reported {body['total_confirmed_bookings']} confirmed bookings "
            f"after 10 concurrent creates, expected {N} (Bug 5 regression)"
        )
        assert body["total_revenue_cents"] == total_expected_revenue, (
            f"BUG: stats revenue {body['total_revenue_cents']} != expected "
            f"{total_expected_revenue} (Bug 5 regression)"
        )

    far_future_date = (datetime.now(timezone.utc) + timedelta(days=(48 * N) // 24 + 2)).date().isoformat()
    today = datetime.now(timezone.utc).date().isoformat()
    report = client.get(
        f"/admin/usage-report?from={today}&to={far_future_date}",
        headers=headers_list[admin_index],
    ).json()
    room_row = next(r for r in report["rooms"] if r["room_id"] == room_id)
    assert room_row["confirmed_bookings"] == N, (
        f"BUG: usage-report shows {room_row['confirmed_bookings']} confirmed bookings "
        f"after 10 concurrent creates, expected {N} (Bug 9 regression)"
    )
    assert room_row["revenue_cents"] == total_expected_revenue, (
        f"BUG: usage-report revenue mismatch (Bug 9 regression)"
    )

    # Each user checks availability for their own booking's date concurrently.
    availability_results = [None] * N

    def _read_availability(i: int) -> None:
        date = (datetime.now(timezone.utc) + timedelta(hours=48 * (i + 1))).date().isoformat()
        availability_results[i] = client.get(
            f"/rooms/{room_id}/availability?date={date}", headers=headers_list[i]
        )

    threads = [threading.Thread(target=_read_availability, args=(i,)) for i in range(N)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    for i, r in enumerate(availability_results):
        assert r.status_code == 200
        busy = r.json()["busy"]
        assert len(busy) == 1, (
            f"user {i}: expected exactly 1 busy interval on their booking's date, got {busy}"
        )

    # ---- Step 5: all 10 users concurrently cancel their own booking ----
    cancel_results = [None] * N

    def _cancel(i: int) -> None:
        cancel_results[i] = client.post(
            f"/bookings/{bookings[i]['id']}/cancel", headers=headers_list[i]
        )

    threads = [threading.Thread(target=_cancel, args=(i,)) for i in range(N)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert all(r.status_code == 200 for r in cancel_results), (
        f"expected all 10 concurrent cancellations to succeed, got "
        f"{[r.status_code for r in cancel_results]}"
    )

    # Exactly one refund log entry per booking -- no duplicates from the cancel race.
    for i in range(N):
        detail = client.get(f"/bookings/{bookings[i]['id']}", headers=headers_list[i]).json()
        assert len(detail["refunds"]) == 1, (
            f"BUG: booking {bookings[i]['id']} has {len(detail['refunds'])} refund log "
            f"entries after a single cancel, expected exactly 1"
        )

    # ---- Step 6: stats/availability/usage-report must reflect all cancellations ----
    final_stats = client.get(f"/rooms/{room_id}/stats", headers=headers_list[admin_index]).json()
    assert final_stats["total_confirmed_bookings"] == 0, (
        f"BUG: stats still shows {final_stats['total_confirmed_bookings']} confirmed "
        f"bookings after all 10 were concurrently cancelled (Bug 5 regression)"
    )
    assert final_stats["total_revenue_cents"] == 0

    for i in range(N):
        date = (datetime.now(timezone.utc) + timedelta(hours=48 * (i + 1))).date().isoformat()
        avail = client.get(
            f"/rooms/{room_id}/availability?date={date}", headers=headers_list[i]
        ).json()
        assert avail["busy"] == [], (
            f"BUG: availability for user {i}'s cancelled booking date still shows busy "
            f"intervals (Bug 6 regression)"
        )

    final_report = client.get(
        f"/admin/usage-report?from={today}&to={far_future_date}",
        headers=headers_list[admin_index],
    ).json()
    final_room_row = next(r for r in final_report["rooms"] if r["room_id"] == room_id)
    assert final_room_row["confirmed_bookings"] == 0, (
        f"BUG: usage-report still shows {final_room_row['confirmed_bookings']} confirmed "
        f"bookings after all were cancelled"
    )
