"""Concurrency tests for auth endpoints that involve a check-then-act
sequence: refresh-token single-use, and register's duplicate-username /
duplicate-org-name checks.
"""
import threading
from datetime import datetime

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _org(prefix: str) -> str:
    return f"{prefix}-{datetime.now().timestamp()}"


def test_refresh_token_single_use_under_concurrent_replay():
    """Rule 8: refresh tokens are single-use. Fire two concurrent /auth/refresh
    calls with the SAME original refresh token and confirm only one succeeds.
    """
    org = _org("refresh-race")
    client.post(
        "/auth/register",
        json={"org_name": org, "username": "alice", "password": "pw12345"},
    )
    login = client.post(
        "/auth/login",
        json={"org_name": org, "username": "alice", "password": "pw12345"},
    )
    refresh_token = login.json()["refresh_token"]

    results = [None, None]

    def _refresh(i: int) -> None:
        resp = client.post("/auth/refresh", json={"refresh_token": refresh_token})
        results[i] = resp.status_code

    threads = [threading.Thread(target=_refresh, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    success_count = sum(1 for code in results if code == 200)
    assert success_count == 1, (
        f"BUG: refresh token was accepted {success_count} times concurrently "
        f"(expected exactly 1 success, 1 rejection with 401), statuses: {results}"
    )


def test_register_duplicate_username_under_concurrent_registration():
    """Rule 15: duplicate username within an org -> 409 USERNAME_TAKEN.
    Fire two concurrent registrations for the SAME org+username and confirm
    exactly one succeeds (201) and the other gets a clean 409 -- not an
    unhandled 500 from a database UNIQUE constraint violation.
    """
    org = _org("register-race")
    # Pre-create the org with a first user so both racing requests hit the
    # "known org" / "existing username" path deterministically.
    client.post(
        "/auth/register",
        json={"org_name": org, "username": "bootstrap", "password": "pw12345"},
    )

    results = [None, None]

    def _register(i: int) -> None:
        resp = client.post(
            "/auth/register",
            json={"org_name": org, "username": "racer", "password": f"pw{i}"},
        )
        results[i] = resp

    threads = [threading.Thread(target=_register, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    status_codes = [r.status_code for r in results]
    success_count = sum(1 for c in status_codes if c == 201)
    conflict_count = sum(1 for c in status_codes if c == 409)

    assert success_count == 1 and conflict_count == 1, (
        f"BUG: expected exactly one 201 and one clean 409 USERNAME_TAKEN, "
        f"got statuses {status_codes} bodies {[r.json() for r in results]}"
    )


def test_register_duplicate_new_org_under_concurrent_registration():
    """Two concurrent registrations for the SAME brand-new org_name (first
    user in that org). Both requests see org=None and race to create the
    Organization row (unique constraint on organizations.name) and become
    admin. Confirm this doesn't produce an unhandled 500.
    """
    org = _org("neworg-race")

    results = [None, None]

    def _register(i: int) -> None:
        resp = client.post(
            "/auth/register",
            json={"org_name": org, "username": f"admin{i}", "password": "pw12345"},
        )
        results[i] = resp

    threads = [threading.Thread(target=_register, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    status_codes = [r.status_code for r in results]
    for code, r in zip(status_codes, results):
        assert code in (201, 409), (
            f"BUG: concurrent new-org registration produced an unexpected status "
            f"{code} (likely an unhandled 500 from a UNIQUE constraint violation "
            f"on organizations.name): {r.text}"
        )
