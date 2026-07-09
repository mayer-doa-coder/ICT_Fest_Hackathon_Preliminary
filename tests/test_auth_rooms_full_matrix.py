"""Broad adversarial/edge-case sweep across auth + rooms endpoints, on top
of the more targeted test files already covering the confirmed bugs.
"""
import threading
from datetime import datetime, timedelta, timezone

import jwt as pyjwt

from fastapi.testclient import TestClient

from app.main import app
from app.config import JWT_SECRET, JWT_ALGORITHM

client = TestClient(app)


def _org(prefix: str) -> str:
    return f"{prefix}-{datetime.now().timestamp()}"


def _register_and_login(org_name: str, username: str, password: str) -> dict:
    client.post(
        "/auth/register",
        json={"org_name": org_name, "username": username, "password": password},
    )
    login = client.post(
        "/auth/login",
        json={"org_name": org_name, "username": username, "password": password},
    )
    return login.json()


# ============================================================================
# /auth/login edge cases
# ============================================================================


def test_login_unknown_org_401():
    resp = client.post(
        "/auth/login",
        json={"org_name": _org("never-registered"), "username": "x", "password": "y"},
    )
    assert resp.status_code == 401
    assert resp.json()["code"] == "INVALID_CREDENTIALS"


def test_login_wrong_username_401():
    org = _org("login-wronguser")
    client.post(
        "/auth/register",
        json={"org_name": org, "username": "alice", "password": "pw12345"},
    )
    resp = client.post(
        "/auth/login",
        json={"org_name": org, "username": "not-alice", "password": "pw12345"},
    )
    assert resp.status_code == 401
    assert resp.json()["code"] == "INVALID_CREDENTIALS"


def test_login_wrong_password_401():
    org = _org("login-wrongpw")
    client.post(
        "/auth/register",
        json={"org_name": org, "username": "alice", "password": "pw12345"},
    )
    resp = client.post(
        "/auth/login",
        json={"org_name": org, "username": "alice", "password": "wrong-password"},
    )
    assert resp.status_code == 401
    assert resp.json()["code"] == "INVALID_CREDENTIALS"


def test_login_response_schema_exact_fields():
    org = _org("login-schema")
    tokens = _register_and_login(org, "alice", "pw12345")
    assert set(tokens.keys()) == {"access_token", "refresh_token", "token_type"}
    assert tokens["token_type"] == "bearer"


# ============================================================================
# JWT claim correctness (rule 8)
# ============================================================================


def test_access_and_refresh_tokens_have_correct_claims():
    org = _org("claims-check")
    tokens = _register_and_login(org, "alice", "pw12345")

    access_payload = pyjwt.decode(tokens["access_token"], JWT_SECRET, algorithms=[JWT_ALGORITHM])
    refresh_payload = pyjwt.decode(tokens["refresh_token"], JWT_SECRET, algorithms=[JWT_ALGORITHM])

    for payload, expected_type in ((access_payload, "access"), (refresh_payload, "refresh")):
        assert isinstance(payload["sub"], str)
        assert "org" in payload
        assert "role" in payload
        assert "jti" in payload
        assert "iat" in payload
        assert "exp" in payload
        assert payload["type"] == expected_type

    assert access_payload["exp"] - access_payload["iat"] == 900
    assert refresh_payload["exp"] - refresh_payload["iat"] == 7 * 24 * 3600


def test_access_and_refresh_tokens_from_same_login_have_different_jti():
    org = _org("jti-uniqueness")
    tokens = _register_and_login(org, "alice", "pw12345")
    access_jti = pyjwt.decode(tokens["access_token"], JWT_SECRET, algorithms=[JWT_ALGORITHM])["jti"]
    refresh_jti = pyjwt.decode(tokens["refresh_token"], JWT_SECRET, algorithms=[JWT_ALGORITHM])["jti"]
    assert access_jti != refresh_jti


def test_two_logins_produce_different_jti_each_time():
    org = _org("jti-per-login")
    client.post(
        "/auth/register",
        json={"org_name": org, "username": "alice", "password": "pw12345"},
    )
    login1 = client.post(
        "/auth/login", json={"org_name": org, "username": "alice", "password": "pw12345"}
    ).json()
    login2 = client.post(
        "/auth/login", json={"org_name": org, "username": "alice", "password": "pw12345"}
    ).json()
    jti1 = pyjwt.decode(login1["access_token"], JWT_SECRET, algorithms=[JWT_ALGORITHM])["jti"]
    jti2 = pyjwt.decode(login2["access_token"], JWT_SECRET, algorithms=[JWT_ALGORITHM])["jti"]
    assert jti1 != jti2


# ============================================================================
# Token type / malformed token handling
# ============================================================================


def test_refresh_token_rejected_when_used_as_bearer_auth():
    org = _org("wrong-type-bearer")
    tokens = _register_and_login(org, "alice", "pw12345")
    resp = client.get(
        "/rooms", headers={"Authorization": f"Bearer {tokens['refresh_token']}"}
    )
    assert resp.status_code == 401


def test_access_token_rejected_when_used_as_refresh():
    org = _org("wrong-type-refresh")
    tokens = _register_and_login(org, "alice", "pw12345")
    resp = client.post("/auth/refresh", json={"refresh_token": tokens["access_token"]})
    assert resp.status_code == 401


def test_malformed_jwt_401():
    resp = client.get(
        "/rooms", headers={"Authorization": "Bearer not-a-real-jwt-at-all"}
    )
    assert resp.status_code == 401


def test_missing_bearer_prefix_401():
    org = _org("no-bearer-prefix")
    tokens = _register_and_login(org, "alice", "pw12345")
    resp = client.get("/rooms", headers={"Authorization": tokens["access_token"]})
    assert resp.status_code == 401


def test_token_signed_with_wrong_secret_rejected():
    org = _org("wrong-secret")
    tokens = _register_and_login(org, "alice", "pw12345")
    payload = pyjwt.decode(
        tokens["access_token"], JWT_SECRET, algorithms=[JWT_ALGORITHM]
    )
    forged = pyjwt.encode(payload, "a-different-secret-entirely", algorithm=JWT_ALGORITHM)
    resp = client.get("/rooms", headers={"Authorization": f"Bearer {forged}"})
    assert resp.status_code == 401


# ============================================================================
# Logout / refresh interaction
# ============================================================================


def test_logout_does_not_affect_refresh_token_from_same_login():
    """Logging out should only blacklist the presented access token, not the
    sibling refresh token issued in the same login response."""
    org = _org("logout-refresh-independent")
    tokens = _register_and_login(org, "alice", "pw12345")

    logout_resp = client.post(
        "/auth/logout", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert logout_resp.status_code == 200

    refresh_resp = client.post(
        "/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert refresh_resp.status_code == 200, (
        "logout should not invalidate the refresh token issued in the same login"
    )


def test_new_access_token_from_refresh_works_after_old_one_is_logged_out():
    org = _org("refresh-then-use-new")
    tokens = _register_and_login(org, "alice", "pw12345")

    client.post(
        "/auth/logout", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )

    refreshed = client.post(
        "/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    ).json()

    resp = client.get(
        "/rooms", headers={"Authorization": f"Bearer {refreshed['access_token']}"}
    )
    assert resp.status_code == 200


# ============================================================================
# Rooms: concurrent creation consistency
# ============================================================================


def test_concurrent_room_creation_all_persisted_and_listed():
    org = _org("concurrent-room-create")
    tokens = _register_and_login(org, "alice", "pw12345")
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}

    N = 10
    results = [None] * N

    def _create(i: int) -> None:
        resp = client.post(
            "/rooms",
            json={"name": f"Room {i}", "capacity": 1, "hourly_rate_cents": 100},
            headers=headers,
        )
        results[i] = resp

    threads = [threading.Thread(target=_create, args=(i,)) for i in range(N)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    status_codes = [r.status_code for r in results]
    assert all(c == 201 for c in status_codes), f"not all concurrent room creations succeeded: {status_codes}"

    created_ids = {r.json()["id"] for r in results}
    assert len(created_ids) == N, "concurrent room creations produced duplicate/colliding ids"

    listed = client.get("/rooms", headers=headers).json()
    listed_ids = {r["id"] for r in listed}
    assert created_ids <= listed_ids, "not all concurrently created rooms appear in GET /rooms"


# ============================================================================
# Availability: missing/invalid query param
# ============================================================================


def test_availability_missing_date_param_422():
    org = _org("avail-missing-date")
    tokens = _register_and_login(org, "alice", "pw12345")
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    room = client.post(
        "/rooms",
        json={"name": "Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers=headers,
    ).json()
    resp = client.get(f"/rooms/{room['id']}/availability", headers=headers)
    assert resp.status_code == 422
