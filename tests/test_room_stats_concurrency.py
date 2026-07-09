"""Concurrency test for room stats (business rule #14).

Rule 14: "Room stats returns the room's current count of confirmed bookings
and their summed price_cents, always consistent with the bookings
themselves, including after bursts of concurrent activity."

services/stats.py updates its in-memory counters with a
read -> sleep -> write pattern and no locking, so concurrent bookings for
the same room can lose updates.
"""
import threading
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _org(prefix: str) -> str:
    return f"{prefix}-{datetime.now().timestamp()}"


def _future(hours: int) -> str:
    # Round off sub-hour precision so that start/end computed via separate
    # datetime.now() calls a few microseconds apart always yield an exact
    # whole-hour duration (avoids spurious INVALID_BOOKING_WINDOW flakiness).
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(
        minute=0, second=0, microsecond=0
    ).isoformat()


def test_stats_count_matches_confirmed_bookings_under_concurrent_creation():
    """Fire N concurrent booking creations for the same room (non-overlapping
    slots, no quota/rate-limit interference) and assert the room's stats
    counter ends up exactly N, matching the true number of confirmed
    bookings in the database.
    """
    org = _org("stats-race")
    reg = client.post(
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
        json={"name": "Race Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers=headers,
    ).json()
    room_id = room["id"]

    N = 8
    results = [None] * N

    def _book(i: int) -> None:
        # Space bookings far apart (48h apart) so they never overlap and never
        # trip the double-booking or 3-booking/24h quota checks; only the
        # stats-race behavior is under test here.
        start = _future(48 * (i + 1))
        end = _future(48 * (i + 1) + 1)
        resp = client.post(
            "/bookings",
            json={"room_id": room_id, "start_time": start, "end_time": end},
            headers=headers,
        )
        results[i] = resp.status_code

    threads = [threading.Thread(target=_book, args=(i,)) for i in range(N)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    created = sum(1 for code in results if code == 201)
    assert created == N, f"expected all {N} bookings to be created, got statuses {results}"

    # Ground truth: query the admin usage-report over a wide date range covering
    # all the far-future booking start times. This endpoint queries the DB
    # directly (no pagination involved), so it is unaffected by the separate
    # GET /bookings pagination bug and gives a reliable independent count.
    far_future_date = (datetime.now(timezone.utc) + timedelta(days=30)).date().isoformat()
    today = datetime.now(timezone.utc).date().isoformat()
    report = client.get(
        f"/admin/usage-report?from={today}&to={far_future_date}",
        headers=headers,
    ).json()
    room_row = next(r for r in report["rooms"] if r["room_id"] == room_id)
    true_count = room_row["confirmed_bookings"]
    assert true_count == N, f"expected {N} confirmed bookings in DB, found {true_count}"

    stats = client.get(f"/rooms/{room_id}/stats", headers=headers).json()
    reported_count = stats["total_confirmed_bookings"]

    assert reported_count == true_count, (
        f"BUG: /rooms/{{id}}/stats reports {reported_count} confirmed bookings "
        f"but {true_count} actually exist (rule 14 violated under concurrent creation)"
    )
