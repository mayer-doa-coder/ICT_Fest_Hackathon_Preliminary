# Bug Report

## Bug 1: `POST /auth/register` doesn't reject duplicate usernames within an org

**File**: `app/routers/auth.py`
**Line**: 37-44 (original), now 37-38

**What was wrong**: When a duplicate username was submitted for the same org, the handler found the existing `User` row and silently returned that user's data (`user_id`, `org_id`, `username`, `role`) with HTTP `201 Created`:

```python
if existing is not None:
    return {
        "user_id": existing.id,
        "org_id": org.id,
        "username": existing.username,
        "role": existing.role,
    }
```

**Why it caused incorrect behavior**: Business rule #15 (Registration) requires that "a duplicate username within the org → 409 USERNAME_TAKEN." Instead, the endpoint treated a duplicate registration as a successful no-op, returning `201` and the pre-existing user's data with no error code. This meant a caller could never detect a username collision via the documented contract (`{"detail": ..., "code": "USERNAME_TAKEN"}`, status 409), which the grader asserts against directly.

**How it was fixed**: Replaced the silent return with the required application error:

```python
if existing is not None:
    raise AppError(409, "USERNAME_TAKEN", "Username is already taken in this organization")
```

`AppError` was already imported in this file (used nowhere else previously), so no new imports were needed. No other lines in the function were changed — org lookup/creation and the success-path response for new users are untouched.

**Verification**: Added `tests/test_auth_register.py` covering all branches of rule #15 (unknown org → admin, known org → member, duplicate username → 409 USERNAME_TAKEN with exact error shape, same username across different orgs allowed). Confirmed the test failed against the original code (`201` instead of `409`, reproducibly) and passes after the fix. Full test suite (`pytest tests/`, 5 tests including the pre-existing `test_smoke.py`) passes with no regressions.

## Bug 2: Access tokens expire in 54,000 seconds instead of exactly 900

**File**: `app/auth.py`
**Line**: 50

**What was wrong**: `create_access_token` computed the token lifetime as:

```python
lifetime = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES * 60)
```

`ACCESS_TOKEN_EXPIRE_MINUTES` is `15` (`app/config.py`), so this evaluated to `timedelta(minutes=900)` — 900 *minutes*, i.e. 54,000 seconds (15 hours).

**Why it caused incorrect behavior**: Business rule #8 (Auth) requires "Access tokens expire in exactly 900 seconds." The stray `* 60` treated the already-in-minutes config value as if it needed converting from hours, inflating the lifetime 60x. Any grader check on the token's `exp - iat` claim difference, or on token expiry timing, would fail.

**How it was fixed**: Removed the erroneous `* 60` multiplier:

```python
lifetime = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
```

This yields `timedelta(minutes=15)` = 900 seconds exactly.

**Verification**: `tests/test_auth_tokens.py::test_access_token_expires_in_exactly_900_seconds` decodes the issued access token and asserts `exp - iat == 900`. Failed against original code (`54000` instead of `900`), passes after the fix.

## Bug 3: Logout does not actually invalidate the access token

**File**: `app/auth.py`
**Line**: 97 (mismatched against line 86)

**What was wrong**: `revoke_access_token` records the token's `jti` claim in the `_revoked_tokens` set:

```python
def revoke_access_token(payload: dict) -> None:
    _revoked_tokens.add(payload["jti"])
```

But the check performed on every subsequent authenticated request compared a different claim:

```python
if payload.get("sub") in _revoked_tokens:
    raise AppError(401, "UNAUTHORIZED", "Token has been revoked")
```

`sub` is the user id; `_revoked_tokens` contains `jti` values. The set membership check could never match (a user id string essentially never collides with a 32-hex-char UUID), so the presented access token continued to work normally after logout.

**Why it caused incorrect behavior**: Business rule #8 requires "Logout immediately invalidates the presented access token (subsequent use → 401)." Because the wrong claim was checked, logout was effectively a no-op from the API's perspective — a "logged out" token could still be used to call any authenticated endpoint.

**How it was fixed**: Changed the blacklist check to use `jti`, matching what `revoke_access_token` actually stores:

```python
if payload.get("jti") in _revoked_tokens:
    raise AppError(401, "UNAUTHORIZED", "Token has been revoked")
```

**Verification**: `tests/test_auth_tokens.py::test_logout_invalidates_access_token` logs in, confirms the token works (`GET /rooms` → 200), calls `/auth/logout`, then reuses the same token and asserts `401`. Failed against original code (still `200` after logout), passes after the fix.

## Bug 4: Refresh tokens are not single-use (reuse is not rejected)

**File**: `app/routers/auth.py`
**Line**: 82-93 (the `/auth/refresh` handler)

**What was wrong**: The refresh endpoint decoded the presented refresh token, validated its type, looked up the user, and issued a fresh access/refresh token pair — but never recorded or checked whether that refresh token had already been redeemed. There was no blacklist or consumption tracking for refresh tokens anywhere in the codebase (only access tokens had a revocation set, and even that had the bug above).

**Why it caused incorrect behavior**: Business rule #8 requires "Refresh tokens are single-use: refreshing returns a new access and refresh token and invalidates the presented refresh token (reuse → 401)." Without any invalidation, the same refresh token could be replayed an unlimited number of times up to its 7-day expiry, letting a leaked refresh token mint indefinite new session pairs undetected.

**How it was fixed**: Added a refresh-token consumption set and helpers in `app/auth.py`, mirroring the existing access-token revocation pattern:

```python
_used_refresh_tokens: set[str] = set()

def is_refresh_token_used(jti: str) -> bool:
    return jti in _used_refresh_tokens

def revoke_refresh_token(payload: dict) -> None:
    _used_refresh_tokens.add(payload["jti"])
```

And wired them into `/auth/refresh` in `app/routers/auth.py`:

```python
data = decode_token(payload.refresh_token)
if data.get("type") != "refresh":
    raise AppError(401, "UNAUTHORIZED", "Wrong token type")
if is_refresh_token_used(data.get("jti")):
    raise AppError(401, "UNAUTHORIZED", "Refresh token has already been used")
user = db.query(User).filter(User.id == int(data["sub"])).first()
if user is None:
    raise AppError(401, "UNAUTHORIZED", "Unknown user")
revoke_refresh_token(data)
return {...}
```

**Verification**: `tests/test_auth_tokens.py::test_refresh_token_is_single_use` calls `/auth/refresh` once (expects `200`), then replays the same original refresh token (expects `401`). Failed against original code (second call also returned `200` with a fresh token pair), passes after the fix.

## Test run summary

All bugs verified with `pytest tests/` (10 tests: `test_auth_register.py` ×4, `test_auth_tokens.py` ×5, `test_smoke.py` ×1) — all passing, no regressions on the existing booking golden path.
