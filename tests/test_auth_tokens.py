"""Targeted tests for /auth/login, /auth/refresh, /auth/logout against business rule #8 (Auth)."""
from datetime import datetime

import jwt
from fastapi.testclient import TestClient

from app.config import JWT_ALGORITHM, JWT_SECRET
from app.main import app

client = TestClient(app)


def _register_and_login():
    org = f"tokenco-{datetime.now().timestamp()}"
    client.post(
        "/auth/register",
        json={"org_name": org, "username": "eve", "password": "pw12345"},
    )
    login = client.post(
        "/auth/login",
        json={"org_name": org, "username": "eve", "password": "pw12345"},
    )
    assert login.status_code == 200
    return login.json()


def _decode(token: str) -> dict:
    return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])


def test_login_bad_credentials_returns_401():
    org = f"tokenco-{datetime.now().timestamp()}"
    client.post(
        "/auth/register",
        json={"org_name": org, "username": "frank", "password": "pw12345"},
    )
    resp = client.post(
        "/auth/login",
        json={"org_name": org, "username": "frank", "password": "wrong-password"},
    )
    assert resp.status_code == 401
    assert resp.json()["code"] == "INVALID_CREDENTIALS"


def test_access_token_expires_in_exactly_900_seconds():
    tokens = _register_and_login()
    claims = _decode(tokens["access_token"])
    assert claims["type"] == "access"
    assert claims["exp"] - claims["iat"] == 900, (
        f"expected exactly 900s access-token lifetime, got {claims['exp'] - claims['iat']}s"
    )


def test_refresh_token_expires_in_7_days():
    tokens = _register_and_login()
    claims = _decode(tokens["refresh_token"])
    assert claims["type"] == "refresh"
    assert claims["exp"] - claims["iat"] == 7 * 24 * 3600


def test_logout_invalidates_access_token():
    tokens = _register_and_login()
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}

    ok = client.get("/rooms", headers=headers)
    assert ok.status_code == 200

    logout = client.post("/auth/logout", headers=headers)
    assert logout.status_code == 200

    after = client.get("/rooms", headers=headers)
    assert after.status_code == 401, (
        f"expected 401 after logout, got {after.status_code}: {after.text}"
    )


def test_refresh_token_is_single_use():
    tokens = _register_and_login()

    first_refresh = client.post(
        "/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert first_refresh.status_code == 200

    reuse = client.post(
        "/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert reuse.status_code == 401, (
        f"expected 401 on refresh-token reuse, got {reuse.status_code}: {reuse.text}"
    )
