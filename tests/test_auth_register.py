"""Targeted tests for POST /auth/register against business rule #15 (Registration)."""
from datetime import datetime

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _org(prefix: str) -> str:
    return f"{prefix}-{datetime.now().timestamp()}"


def test_unknown_org_creates_org_and_admin():
    org = _org("newco")
    resp = client.post(
        "/auth/register",
        json={"org_name": org, "username": "alice", "password": "pw12345"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["role"] == "admin"
    assert body["username"] == "alice"
    assert set(body.keys()) == {"user_id", "org_id", "username", "role"}


def test_known_org_joins_as_member():
    org = _org("acme")
    client.post(
        "/auth/register",
        json={"org_name": org, "username": "alice", "password": "pw12345"},
    )
    resp = client.post(
        "/auth/register",
        json={"org_name": org, "username": "bob", "password": "pw12345"},
    )
    assert resp.status_code == 201
    assert resp.json()["role"] == "member"


def test_duplicate_username_within_org_returns_409():
    org = _org("dupco")
    first = client.post(
        "/auth/register",
        json={"org_name": org, "username": "carol", "password": "pw12345"},
    )
    assert first.status_code == 201
    first_user_id = first.json()["user_id"]

    second = client.post(
        "/auth/register",
        json={"org_name": org, "username": "carol", "password": "different-pw"},
    )
    assert second.status_code == 409, (
        f"expected 409 USERNAME_TAKEN, got {second.status_code}: {second.json()}"
    )
    assert second.json() == {
        "detail": "Username is already taken in this organization",
        "code": "USERNAME_TAKEN",
    }

    # Ensure the original user id is untouched (no accidental mutation/duplicate row).
    assert first_user_id == first.json()["user_id"]


def test_same_username_different_orgs_is_allowed():
    org_a = _org("orga")
    org_b = _org("orgb")
    resp_a = client.post(
        "/auth/register",
        json={"org_name": org_a, "username": "dave", "password": "pw12345"},
    )
    resp_b = client.post(
        "/auth/register",
        json={"org_name": org_b, "username": "dave", "password": "pw12345"},
    )
    assert resp_a.status_code == 201
    assert resp_b.status_code == 201
    assert resp_a.json()["org_id"] != resp_b.json()["org_id"]
