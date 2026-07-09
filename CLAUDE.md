# CLAUDE.md — CoWork (IUT 12th ICT Fest Bdapps Agentic AI Hackathon, Preliminary Round)

This file gives Claude Code the standing context and rules for working in this repository. The full problem statement is transcribed in [PROBLEM_STATEMENT.md](PROBLEM_STATEMENT.md) (converted from `ICT_Fest_Hackathon_Preliminary.pdf`); this file distills it into an actionable, ordered guide plus explicit dos/don'ts.

## 0. The one rule that overrides everything else

**This is a bug-fix-only challenge.** Find bugs, fix them, change nothing else.
- Do NOT add features, refactor, rewrite, or restructure code that isn't broken.
- Do NOT change the API contract: paths, status codes, error codes, or JSON field names must stay exactly as documented below and in Section 5.
- Grading is automatic and **black-box** — a grader builds this repo and talks to it only through the API, asserting against Sections 3–4 of the problem statement. A "fix" that alters the contract will fail grading even if it's arguably more correct.
- When in doubt about whether something is a bug vs. intentional out-of-scope behavior (no real payment gateway, no real email delivery), assume it's intentional and leave it alone.

## 1. Overview

CoWork is a broken-on-purpose FastAPI codebase. Bugs are hidden across the project, ranging from easy one-liners to subtle concurrency and logic issues. The task is entirely: find the bugs, understand why they're wrong, fix them.

## 2. The Project

- **Stack**: Python 3.11, FastAPI, SQLAlchemy, SQLite (single file, no external DB service), JWT access/refresh auth (HS256).
- **Out of scope (don't try to "fix" these)**: there is no real payment gateway (refunds are calculated and logged, not processed); there is no real email delivery (a "send confirmation email" step only logs a line).
- **File structure**:
  ```
  app/
  |-- main.py          # FastAPI app entrypoint
  |-- config.py         # Environment/config loading
  |-- database.py        # Database engine and session setup
  |-- models.py         # SQLAlchemy database models
  |-- schemas.py         # Pydantic request/response schemas
  |-- serializers.py     # Model -> response object conversion
  |-- auth.py           # JWT creation, password hashing, auth dependency
  |-- cache.py          # In-memory caching for reports/availability
  |-- errors.py         # Application error types and handler
  |-- timeutils.py       # Datetime parsing/normalization helpers
  |-- routers/          # API route handlers (auth, rooms, bookings, admin, health)
  `-- services/          # Business logic (refunds, stats, rate limiting,
                         #  reference codes, export, notifications)
  ```

## 3. Data Model

- **Organization**: id, name (unique)
- **User**: id, org_id, username (unique within org), hashed_password, role (admin|member), created_at
- **Room**: id, org_id, name, capacity, hourly_rate_cents
- **Booking**: id, room_id, user_id, start_time, end_time, status (confirmed|cancelled), reference_code, price_cents, created_at
- **RefundLog**: id, booking_id, amount_cents, status (processed|failed), processed_at

## 4. Business Rules (ground truth for "correct behavior")

1. **Datetimes**: ISO 8601. Offset-carrying input → convert to UTC before storage/comparison; naive input treated as UTC. All response datetimes are UTC with explicit UTC designator.
2. **Booking price**: `price_cents = hourly_rate_cents × duration_hours`. Duration whole hours, min 1, max 8. `end_time` strictly after `start_time`. `start_time` strictly future at request time — no grace window.
3. **No double-booking**: two confirmed bookings for the same room overlap iff `existing.start < new.end AND new.start < existing.end`. Back-to-back allowed. Conflict → `409 ROOM_CONFLICT`. **Must hold under concurrent requests.**
4. **Booking quota**: a member may hold at most 3 confirmed bookings with `start_time` in `(now, now+24h]`, across all rooms in their org. Violation → `409 QUOTA_EXCEEDED`. **Must hold under concurrent requests.**
5. **Rate limit**: `POST /bookings` limited to 20 requests per rolling 60 seconds per user (all requests count). Excess → `429 RATE_LIMITED`. **Must hold under concurrent requests.**
6. **Cancellation refund policy**: only the booking's owner or an admin of the same org may cancel. Notice = start_time − cancellation_time: ≥48h → 100% refund, 24h–<48h → 50%, <24h → 0%. Refund rounds to nearest cent, half-cents round up. Cancelling an already-cancelled booking → `409 ALREADY_CANCELLED`. A cancelled booking has exactly one RefundLog entry, and the amount in the cancel response must equal the amount stored in the RefundLog. **Must hold under concurrent cancel requests for the same booking.**
7. **Reference codes**: every booking's reference_code is unique, **including under concurrent creation**.
8. **Auth**: JWTs (HS256) with claims `sub` (user id, string), `org` (org id), `role`, `jti` (unique per token), `iat`, `exp`, `type` (access|refresh). Access tokens expire in exactly 900 seconds. Refresh tokens expire in 7 days. Logout immediately invalidates the presented access token (subsequent use → 401). Refresh tokens are single-use: refreshing returns a new access and refresh token and invalidates the presented refresh token (reuse → 401).
9. **Multi-tenancy**: a user (including admins) may only ever read or act on data belonging to their own organization, on every code path. Cross-org resource IDs behave as non-existent (→ 404).
10. **Booking visibility**: members may read and cancel only their own bookings (another member's booking id → `404 BOOKING_NOT_FOUND`). Admins may read and cancel any booking in their org.
11. **Pagination & ordering**: `GET /bookings` takes `page` (default 1) and `limit` (default 10, max 100). Items are the caller's own bookings sorted ascending by `start_time` (ties by ascending `id`). Sequential pages never skip or repeat items. Response includes `total`.
12. **Usage report**: `GET /admin/usage-report?from=...&to=...` returns, per room in the caller's org (including rooms with zero bookings), the count and summed `price_cents` of confirmed bookings starting in `[from, to]` (UTC, inclusive). Must reflect the current state immediately.
13. **Availability**: `GET /rooms/{id}/availability?date=...` returns the room's confirmed bookings starting on that UTC date as busy intervals, sorted ascending, reflecting the current state immediately.
14. **Room stats**: `GET /rooms/{id}/stats` returns the room's current count of confirmed bookings and their summed `price_cents`, always consistent with the bookings themselves, including after bursts of concurrent activity.
15. **Registration**: `POST /auth/register` with an unknown org name creates the org and the user as admin; with a known org name it joins the caller as member. A duplicate username within the org → `409 USERNAME_TAKEN`.
16. **Liveness**: the service must respond to all endpoints at all times; no combination of concurrent valid requests may hang the service.

## 5. API Contract (must be preserved exactly)

### Endpoints

| Method | Path | Auth | Description |
|---|---|---|---|
| POST | `/auth/register` | No | Register org admin or join org as member |
| POST | `/auth/login` | No | Returns access + refresh token |
| POST | `/auth/refresh` | No (token in body) | Rotates tokens |
| POST | `/auth/logout` | Yes | Invalidates presented access token |
| GET | `/rooms` | Yes | List rooms in caller's org |
| POST | `/rooms` | Yes (admin) | Create a room |
| GET | `/rooms/{id}/availability` | Yes | Busy intervals for a date |
| GET | `/rooms/{id}/stats` | Yes | Live confirmed-booking count & revenue |
| POST | `/bookings` | Yes | Create a booking |
| GET | `/bookings` | Yes | Caller's bookings, paginated |
| GET | `/bookings/{id}` | Yes | Single booking incl. refunds |
| POST | `/bookings/{id}/cancel` | Yes | Cancel + refund calculation |
| GET | `/admin/usage-report` | Yes (admin) | Per-room usage/revenue for range |
| GET | `/admin/export` | Yes (admin) | Bookings CSV; `room_id`, `include_all` |
| GET | `/health` | No | `{"status": "ok"}` |

Authenticated requests: `Authorization: Bearer <token>`.

### Request/response schemas (exact field names — do not rename)

- `POST /auth/register` body `{org_name, username, password}` → `{user_id, org_id, username, role}`
- `POST /auth/login` body `{org_name, username, password}` → `{access_token, refresh_token, token_type: "bearer"}`; bad credentials → `401 INVALID_CREDENTIALS`
- `POST /auth/refresh` body `{refresh_token}` → same shape as login
- Room: `{id, org_id, name, capacity, hourly_rate_cents}`; `POST /rooms` body `{name, capacity, hourly_rate_cents}`
- Availability: `{room_id, date, busy: [{start_time, end_time}, ...]}`
- Stats: `{room_id, total_confirmed_bookings, total_revenue_cents}`
- `POST /bookings` body `{room_id, start_time, end_time}` → Booking: `{id, reference_code, room_id, user_id, start_time, end_time, status, price_cents, created_at}`
- `GET /bookings` → `{items: [Booking, ...], page, limit, total}`
- `GET /bookings/{id}` → Booking plus `refunds: [{amount_cents, status, processed_at}, ...]`
- `POST /bookings/{id}/cancel` → `{id, status: "cancelled", refund_percent, refund_amount_cents}`
- Usage report → `{from, to, rooms: [{room_id, room_name, confirmed_bookings, revenue_cents}, ...]}`
- Export CSV header (exact): `id,reference_code,room_id,user_id,start_time,end_time,status,price_cents`

### Errors

JSON shape: `{"detail": <string>, "code": <CODE>}`.

| Code | Status |
|---|---|
| `USERNAME_TAKEN` | 409 |
| `INVALID_CREDENTIALS` | 401 |
| `ROOM_CONFLICT` | 409 |
| `QUOTA_EXCEEDED` | 409 |
| `RATE_LIMITED` | 429 |
| `ALREADY_CANCELLED` | 409 |
| `BOOKING_NOT_FOUND` | 404 |
| `ROOM_NOT_FOUND` | 404 |
| `FORBIDDEN` | 403 |
| `INVALID_BOOKING_WINDOW` | 400 (past start, non-whole/out-of-range duration, or end_time ≤ start_time) |

Missing/invalid/expired/blacklisted tokens → 401. FastAPI's default 422 shape is acceptable for framework validation errors.

## 6. Running the Project

```bash
docker compose up --build
```

or without Docker (Python 3.11):

```bash
python -m venv .venv
.venv\Scripts\activate        # Windows
source .venv/bin/activate     # macOS/Linux
pip install -r requirements.txt
uvicorn app.main:app --reload
```

App runs at `http://localhost:8000`; interactive docs at `http://localhost:8000/docs`.

## 7. How to Test

Use Swagger UI (`/docs`), curl, Postman, or `pytest` (`tests/test_smoke.py` exists as a starting point — extend it, don't rely on it being complete). Example:

```bash
curl -X POST http://localhost:8000/auth/register \
  -H "Content-Type: application/json" \
  -d '{"org_name": "acme", "username": "alice", "password": "pass123"}'
```

When verifying a fix for a concurrency rule (double-booking, quota, rate limit, refund idempotency, reference-code uniqueness), test it under actual concurrent requests (e.g. parallel `curl`/async client calls), not just sequentially — sequential tests will not catch a race condition.

## 8. The Challenge — what counts as a valid fix

- Produces the correct behavior described in Sections 4–5 above.
- Only changes code that is actually broken — no refactors of unrelated code.
- Keeps the API contract (paths, status codes, error codes, JSON field names) exactly as specified.

### Where to look first

The problem statement calls out "subtle concurrency and logic issues" as a distinct difficulty tier. The business rules with an explicit "must hold under concurrent requests" or "reflect current state immediately" clause are the highest-value places to scrutinize first: no-double-booking (#3), booking quota (#4), rate limiting (#5), cancellation/refund idempotency (#6), reference-code uniqueness (#7), single-use refresh tokens + logout invalidation (#8), usage report/availability/stats freshness (#12–14, watch `cache.py` for stale reads). Also check `timeutils.py` carefully — a datetime-normalization bug there would quietly break rules 1, 2, 3, 4, 12, and 13 simultaneously.

## 9. Submission (for reference — do this outside of Claude Code sessions, per your own judgment on timing)

1. Fork `https://github.com/AlchemistReturns/ICT_Fest_Hackathon_Preliminary`.
2. **Before editing**, leave the fork's network (GitHub → repo Settings → Danger Zone → Leave fork network).
3. Fix bugs.
4. Repo may stay private during the competition.
5. Must go public within 1 hour of competition end, or it won't be evaluated.
6. Submit the repo URL via the provided Google Form.

## 10. Scoring & Tie-Breaking

Points per bug: Easy = 3, Medium = 5, Hard = 10. Ties broken by (1) difficulty of bugs solved, then (2) an optional `bug_report.md` in the repo root, manually evaluated. If asked to help write `bug_report.md`, format each entry as: file(s)/line(s), what the bug was and why it caused incorrect behavior, how it was fixed — one entry per bug fixed this session.
