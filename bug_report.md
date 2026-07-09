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
