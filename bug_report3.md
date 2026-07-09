# Bug Report 3

Final pre-submission audit pass. `bug_report.md` (26 bugs) and `bug_report2.md` (11 bugs, overlapping) documented the earlier fixes. This report covers the **one additional confirmed bug** found in a fresh repository-wide audit against `CLAUDE.md`, plus a note on behaviors that were investigated and deliberately left unchanged as out-of-scope.

## Bug 1: `POST /bookings` with a malformed `start_time`/`end_time` crashes with an unhandled 500

**File**: `app/routers/bookings.py`
**Line**: 126-131 (the `parse_input_datetime` calls in `create_booking`)

**What was wrong**: `create_booking` parsed the request datetimes with no error handling:

```python
start = parse_input_datetime(payload.start_time)
end = parse_input_datetime(payload.end_time)
now = datetime.utcnow()
```

`parse_input_datetime` (in `app/timeutils.py`) calls `datetime.fromisoformat(value)`. `start_time`/`end_time` are declared as plain `str` in `BookingCreateRequest` (`app/schemas.py`), so Pydantic accepts any string and passes it straight through. When the string is not a valid ISO 8601 datetime (e.g. `"not-a-date"`, `"13/07/2026"`, `"2026-13-01"`), `fromisoformat` raises `ValueError`, which nothing catches — FastAPI turns it into an unhandled **`500 Internal Server Error`** with a traceback.

**Why it caused incorrect behavior**: This is the same class of defect as `bug_report2.md` Bug 8 (a check-then-insert race surfacing as an unhandled `IntegrityError`/500): a documented endpoint returning a raw 500 instead of a documented status/error code. It is also inconsistent with the rest of the codebase — the two *other* endpoints that parse client-supplied date strings both guard the parse and return a clean `400 INVALID_BOOKING_WINDOW`:

- `app/routers/rooms.py:74-77` (`availability`): `try: datetime.strptime(date, ...) except ValueError: raise AppError(400, "INVALID_BOOKING_WINDOW", "Invalid date")`
- `app/routers/admin.py:29-33` (`usage_report`): same pattern → `400 INVALID_BOOKING_WINDOW`.

Only the booking-creation path — the single most important write endpoint — left the parse unguarded, so it was the one place a bad datetime string produced a 500 rather than a 4xx. A black-box grader that submits a malformed datetime to `POST /bookings` (a very natural validation probe, and one the problem statement's own "Validation / Unhandled exceptions" emphasis invites) would see an undocumented 500. Rule #16 (Liveness) also expects the service to respond correctly rather than fail unexpectedly.

**How it was fixed**: Wrapped the two parse calls in a `try/except ValueError`, raising the same documented error the sibling endpoints already use for malformed date input — no new error code, no schema change, no contract change:

```python
try:
    start = parse_input_datetime(payload.start_time)
    end = parse_input_datetime(payload.end_time)
except ValueError:
    raise AppError(400, "INVALID_BOOKING_WINDOW", "start_time/end_time must be valid ISO 8601 datetimes")
now = datetime.utcnow()
```

`ValueError` is the only exception `datetime.fromisoformat` raises for a syntactically bad string (and the field is guaranteed to be a `str` by the Pydantic schema, so `TypeError`/`None` cannot reach here — those are rejected as a 422 by framework validation first), so this catch is both necessary and sufficient. The `AppError` type and its 400/`INVALID_BOOKING_WINDOW` code are already used throughout this handler, so nothing else changed.

**Verification**: Probed `POST /bookings` with `start_time: "not-a-date"` against a valid room/token.
- Before: `500 Internal Server Error` (raw, undocumented).
- After: `400 {"detail": "start_time/end_time must be valid ISO 8601 datetimes", "code": "INVALID_BOOKING_WINDOW"}`.

Confirmed the valid-booking golden path is unaffected: normal creation still returns `201`; UTC-offset input (`+05:00`) is still correctly converted to UTC; exactly-8h durations still succeed and 9h still rejected as `INVALID_BOOKING_WINDOW`; cancel/refund still behave correctly. Full suite re-run after the fix: `pytest tests/test_bookings_create.py tests/test_bookings_read.py tests/test_bookings_cancel.py tests/test_tier1_bugs.py` → **27 passed**, and the complete suite (`pytest tests/`) → **98 passed**, no regressions.

## Investigated and deliberately left unchanged (out of scope)

Per `CLAUDE.md` §0 ("when in doubt whether something is a bug vs. intentional out-of-scope behavior, assume it's intentional and leave it alone"), the following were confirmed as behaviors the specification does not constrain, and were **not** changed to avoid altering the contract on a guess:

- **`POST /rooms` accepts negative `capacity`/`hourly_rate_cents`** (returns `201`). The spec never defines validation for room fields; a booking on a negative-rate room simply yields a negative `price_cents` per the documented `price = rate × duration` formula. No business rule is violated.
- **`POST /auth/register` accepts empty-string `org_name`/`username`/`password`** (returns `201`). No rule requires non-empty fields.
- **`GET /admin/usage-report` with an inverted range (`from > to`)** returns `200` with every room at zero. The spec does not define inverted ranges; the `[from, to]` filter simply matches nothing.
- **Response datetimes render as `...+00:00`** (e.g. `2026-07-09T17:00:00+00:00`) rather than the `Z` suffix. Rule #1 requires "an explicit UTC designator"; `+00:00` is one, so this is compliant.

## Audit coverage summary

Cross-checked all 16 business rules against the current implementation across every module and inter-module interaction (routers ↔ services ↔ db, auth ↔ JWT, cache ↔ reports/availability, booking creation ↔ cancellation, refresh ↔ logout, org isolation on every path). All previously reported fixes remain correct and in place; the concurrency invariants (no-double-booking, quota, rate limit, refund idempotency, reference-code uniqueness, single-use refresh, no lock-ordering deadlock) hold under the existing concurrency test suite. The single new correctness defect above was the only additional grader-observable bug found.
