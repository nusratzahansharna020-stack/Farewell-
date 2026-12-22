# University Annual Farewell Registration & Management System

A responsive FastAPI + SQLAlchemy app with a public student form and an authenticated committee dashboard. SQLite is used for local development; set `DATABASE_URL` to PostgreSQL for a multi-user production deployment. The app deliberately does **not** auto-verify bKash payments.

## Live deployment

- Student portal: <https://farewell-delta-ten.vercel.app>
- Committee sign-in: <https://farewell-delta-ten.vercel.app/admin> (`/committee` opens the same panel; nothing on the public page links to it)

## Stack and current scope

- Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic
- Vanilla responsive frontend (served same-origin by FastAPI)
- SQLite local; PostgreSQL supported through `DATABASE_URL`
- Passwords stored using PBKDF2-HMAC-SHA256; signed HttpOnly session cookie and CSRF token for admin write operations
- Registration and Transaction ID uniqueness enforced in application and relational database
- Audited admin edits and decisions, manual payment review, seat uniqueness, CSV/XLSX exports
- SMTP email and official WhatsApp Cloud API adapters; provider credentials are server-side environment variables. Unconfigured channels remain pending, failures are recorded, and retries are available.

## Local setup

```bash
python -m venv .venv
source .venv/bin/activate             # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
cp .env.example .env
# Edit SESSION_SECRET and ADMIN_PASSWORD (use a long, unique password).
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000`. `.env` is loaded automatically. The committee dashboard is reachable at **`/admin`** or **`/committee`** — bookmarkable deep links that open the sign-in panel. The public pages deliberately carry **no link** to it. Committee sign-in uses `ADMIN_USERNAME` and `ADMIN_PASSWORD` from `.env` on first startup. Existing admin credentials are never changed by startup. If no admin password is configured on an empty database, a one-time random bootstrap password is written to the server log; set a proper password in `.env` before first startup instead.

### Docker deployment

`Dockerfile` and `docker-compose.yml` provide an app + PostgreSQL deployment. Copy `.env.example` to `.env`, set a strong URL-safe `POSTGRES_PASSWORD`, a unique 32+ character `SESSION_SECRET`, `COOKIE_SECURE=true`, `APP_ENV=production`, and a strong initial `ADMIN_PASSWORD`, then run `docker compose up --build -d`. Put a TLS reverse proxy in front of port 8000; do not expose the database port publicly. Take a PostgreSQL backup before upgrades.

### Serverless deployment (Vercel, AWS Lambda, Cloud Run)

Serverless platforms mount the code bundle **read-only** and give the process only an ephemeral temporary directory. The app therefore:

- resolves the static files and the upload directory relative to the package, not the working directory, so it imports from any cwd;
- uses `/tmp` (via `UPLOAD_DIR` default) when a serverless runtime is detected, and never raises at import time if a directory cannot be created — a warning is logged and only banner uploads are disabled;
- places a SQLite fallback database under `/tmp` instead of the read-only working directory;
- logs database initialisation failures instead of crashing the request handler for every page.

A serverless deployment is only suitable as a smoke test as-is: **SQLite under `/tmp` and uploaded files are lost on every cold start and are not shared between instances.** For real registrations set `DATABASE_URL` to PostgreSQL and point `UPLOAD_DIR`/banner storage to persistent object storage, or deploy with the Docker/PostgreSQL setup above. Set `SESSION_SECRET` (32+ characters), `ADMIN_PASSWORD`, and `COOKIE_SECURE=true` as platform environment variables — without a fixed `SESSION_SECRET` every instance would generate its own, invalidating admin sessions. Never commit `.env` or a database file; both are covered by `.gitignore`.

### Configuration

- `DATABASE_URL=sqlite:///./farewell.db` for local use. Example PostgreSQL URL: `postgresql+psycopg://farewell_user:...@db-host/farewell`.
- Configure event dates, fee, bKash instructions, departments, seat prefixes, benefits and templates in the dashboard.
- Email delivery requires SMTP host/from and (if applicable) SMTP credentials.
- WhatsApp uses the official WhatsApp Business Cloud API, a phone-number ID, access token, and an approved message template. The sample adapter expects a business template with a body parameter. Adjust the provider payload to the exact approved template placeholders before production use.
- Never add `.env`, database files, tokens, student exports, or backups to source control.

## PostgreSQL / Supabase deployment

- Run `scripts/supabase_schema.sql` once in the Supabase SQL Editor (idempotent, no `DROP`/`DELETE`), or run `alembic upgrade head`.
- Set `DATABASE_URL` to the Supabase connection string (`postgresql://...?sslmode=require`), or — preferred on hosted platforms — set `DATABASE_HOST`, `DATABASE_USER`, `DATABASE_PORT`, `DATABASE_PASSWORD`, `DATABASE_NAME` and `DATABASE_SSLMODE`. The separate values take precedence and are assembled safely, so a password containing `@ # : / ? %` needs no percent-encoding.
  Supabase pooler example: `DATABASE_HOST=aws-0-<region>.pooler.supabase.com`, `DATABASE_USER=postgres.<project-ref>`, `DATABASE_PORT=6543`, `DATABASE_SSLMODE=require`.
- On serverless hosts use the **transaction pooler** (port 6543): `app/db.py` uses `NullPool` plus `prepare_threshold=None` so pgbouncer-safe connections do not leak or collide.
- Migration `0002_payments_roles` is guarded (it inspects existing tables/columns first), so applying it to a database already prepared by the SQL script is a no-op.
- RLS is enabled on every table with no policies: the app connects as the table owner and works normally, while the public `anon` key cannot read student data through PostgREST.

## Admin roles and payments

Five roles are enforced by the backend (`app/permissions.py`), not by hiding buttons:
`super_admin` (all), `admin` (all except managing administrators), `payment_manager` (payments and reports), `registration_manager` (registrations, seats, departments), `viewer` (read-only).

- **Payment method ≠ verification.** The channel a student used (`payment_method_id`) is stored separately from who verified the payment and when (`payment_verified_by`, `payment_verified_at`). Submitting a Transaction ID never verifies a payment.
- **Append-only ledger.** `payments` records every submission, verification, rejection and refund. Verification updates the status/verifier of the submitted row; a refund is a new negative row; the original amount and transaction reference are never rewritten.
- Payment channels are managed from the dashboard (`/api/admin/payment-methods`); the six default channels are seeded once and never overwritten.

## Database migrations and backup

The initial Alembic revision is additive and uses `checkfirst`; its downgrade intentionally does not drop tables. The application startup also uses SQLAlchemy `create_all` (creates missing objects only) for convenient local setup. For controlled production releases:

```bash
# Back up PostgreSQL first (example)
pg_dump "$DATABASE_URL" --format=custom --file="farewell-$(date +%F-%H%M).dump"
# Then apply tracked migration
alembic upgrade head
```

For SQLite, stop the app and copy `farewell.db` to a protected backup location before schema changes. Restore using a tested database-specific recovery procedure. Never treat an untested backup as recoverable.

## Security/deployment checklist

1. Use PostgreSQL, TLS at the reverse proxy, `COOKIE_SECURE=true`, a unique 32+ character `SESSION_SECRET`, and a strong admin password.
2. Restrict dashboard access at the network layer if required; provision SMTP/Meta credentials via a secrets manager.
3. Use HTTPS and configure trusted proxy headers/rate limiting at the ingress. The built-in registration/login rate limits are process-local and reset on restart; use a shared limiter such as Redis before horizontal scaling.
4. Limit database and exported-file access; student email/mobile and transaction identifiers are sensitive personal data. Define retention, access, and backup policies with the university.
5. Configure official provider templates/consent wording and test to committee-owned recipients. Provider acceptance is shown as `sent`; actual delivery/read receipts are not currently consumed.
6. Reconcile bKash transactions manually in the official merchant or transaction portal. No payment API credentials are assumed.

## Student portal (registration number only)

The public page opens with a single field: the student's registration number. No password, OTP or e-mail verification is involved — entering the number creates or reopens the profile tied to it (`POST /api/student/entry`).

1. **New number** — the profile is created and the registration form is revealed with the registration number pre-filled and read-only.
2. **Submitted** — the registration is saved as `Pending` and the portal shows *"Your registration has been submitted and is pending committee verification. Please check back using your Registration Number to download your invitation card once approved."*
3. **Committee review** — the admin panel has a **Student profiles** view listing every registration number with name, Transaction ID, status and one-click **Approve** / **Reject** (with a reason).
4. **Approved** — reopening the registration number shows the *Approved* badge and unlocks **Download invitation card**, a printable PNG (Tongi Govt. College — বার্ষিক বিদায় সংবর্ধনা অনুষ্ঠান ২০২২–২০২৩, name, registration number, student ID, department, session, seat and an APPROVED seal).
5. **Pending / Rejected** — the card endpoint answers `403` and no download button is rendered, so an unapproved card cannot be produced by calling the API directly.
6. **Seat / serial number** — assigned automatically when the committee approves (never typed by hand), stored on `registrations.seat_number` and returned unchanged on every later read, so a re-downloaded pass always shows the same number. The `seat_format` setting picks the style: `serial` (default — `01`, `02`, `03`) or `prefix` (`A-01`, `SL-001`, using `seat_prefixes`, `seat_start`, `seats_per_prefix`). Numbers already taken are skipped, and a unique constraint on `registrations.seat_number` makes a duplicate impossible even under concurrent approvals. Existing seats are never renumbered.
7. **The pass itself** — a vintage botanical **boarding pass**, 2400×1500: warm ivory textured ticket with scalloped perforations down the left and right edges, half-circle cut-out notches on the tear line, a dashed perforation splitting the main pass (≈70%) from the tear-off stub (≈30%), and dark sage leaf-and-vine line art in the corners. Type pairs Cormorant Garamond (serif), Jost (sans), Great Vibes (the script title) and Noto Serif Bengali — all bundled in `app/static/fonts`, so the card renders identically offline and inside the preview iframe. The main pass holds the `BOARDING PASS` header and subtitle, a dotted flight path into the script title, and a two-column grid — Date, Destination/Venue (+ room), Passenger, Department, Session, Reg. No., Student ID on the left; Check-in, Boarding/Program start, Dress code on the right — with a circular postal stamp (`APPROVED`, the approval date, `PAID • ৳600`) cancelled across the perforation. The stub repeats the event date in a dotted box (month / big day / year / weekday / boarding time), the seat or serial in large type, the registration id, the RSVP contacts, a **QR code** (generated on our own server with `segno`, encoding `registration_id | registration_number`) and a Code-128-style barcode. Every figure is fitted to its slot, so long names, venues or amounts shrink instead of spilling. Downloadable as PNG or opened for print/PDF.
The card data is served by `GET /api/student/card/{registration_number}` only while `registration_status == "Approved"`; the PNG itself is drawn in the browser so no extra server dependency is needed. Status always comes from the registration row, so a profile can never claim approval the committee did not grant.

The stamp's amount comes from the same endpoint in a `payment` block. An amount typed into the admin panel's **Boarding pass** settings (`card_paid_amount`) wins — the committee may charge a fee the ledger does not show — and it also replaces the ledger for refund netting, so a refund never silently rewrites a hand-set figure. Otherwise the order is: the verified `payments` ledger row → `registrations.payment_amount` (the fee captured at submission) → the configured `registration_fee` → a `৳600` default. Partial refunds are netted out; a fully refunded registration prints `PAYMENT PENDING` instead of a paid stamp.

## Boarding pass settings (committee only)

Admin → **Boarding pass** (`/admin`, sidebar item *🎟 Boarding pass*) edits everything printed on the ticket. Values live in `system_settings` and are read on every card request, so a save changes every already-approved student's pass on the next view or download — no code change, no re-approval.

| Field | Setting key | Printed as |
| --- | --- | --- |
| Ticket header | `ticket_header` | Top-right `BOARDING PASS` |
| Ticket subtitle | `ticket_subtitle` | Under the header |
| Event title (EN) | `event_title_en` | Script title (falls back to `event_name`) |
| Event title (BN) | `event_title_bn` | Bengali line under the script title |
| Event date | `event_date` | `DATE` on the pass and the stub's date box |
| Event day | `event_day` | Weekday line (`SATURDAY`; blank derives it from the date) |
| Check-in time | `checkin_time` | `CHECK-IN TIME` |
| Boarding / start | `boarding_time` | `BOARDING / PROGRAM START` and the stub's boarding line (falls back to `event_time`) |
| Destination / venue | `event_venue` | `DESTINATION / VENUE` |
| Room number | `venue_room` | Second line under the venue |
| Dress code | `dress_code` | `DRESS CODE` |
| Paid amount | `card_paid_amount` | `PAID • ৳…` on the postal stamp (blank = ledger, default `৳600`) |
| RSVP contacts | `rsvp_contacts` | Stub `RSVP · CONTACTS` block |
| Footer / notice | `card_footer_note` | Notice line above the ticket microline |

RSVP contacts are one per line as `Name | 01712345678` (a dash, en dash or `·` also works, and a bare name is kept), four at most. Empty optional fields fall back to sensible defaults (`Formal / Traditional` dress code, the standard entrance notice, the event's own start time) rather than printing blanks.

## Workflow

1. Student submits valid required fields, fixed session `2022-2023`, active department, Bangladeshi mobile, and consent. Response provides a unique `FAR-…` ID. Payment and registration start pending.
2. Admin reviews the submitted transaction in bKash and explicitly sets payment `Approved` (or rejected/verification required with a reason).
3. Registration approval is blocked until payment is approved. Approval generates a unique seat if absent, records admin/time, and creates idempotent notification attempts for consented email/WhatsApp.
4. Missing integrations produce `pending`; errors produce `failed`; admin can retry. Provider acceptance is tracked and duplicate automatic attempts are prevented.

## Tests

Install the app dependencies plus `pytest` and `httpx`, then run `python -m pytest -q`. The workflow test exercises public registration, fixed-session and duplicate guards, pending-by-default payment, approval blocking before verification, manual payment approval, seat allocation, approval notifications remaining pending without providers, exports, repeated approval idempotency, and seat collision rejection. This test uses a separate disposable SQLite database.

## API outline

- Public: `GET /api/public-config`, `POST /api/register`, `POST /api/student/entry`, `GET /api/student/status`, `GET /api/student/card/{registration_number}` (card JSON: seat, QR data URI and the `payment` block behind the PAID seal)
- Committee entry points: `GET /admin`, `GET /committee` (both serve the app and open the sign-in panel; nothing on the public pages links to them)
- Admin: `POST /api/admin/login`, `/logout`, `/me`, `/summary`, `/registrations`, `/registrations/{id}`, payment/decision/seat routes, `/profiles` plus `/profiles/{id}/approve` and `/profiles/{id}/reject`, settings, departments, notifications/retry, audit, exports, and `/health`.
- Admin endpoints require the signed session. Admin mutation endpoints require `X-CSRF-Token` from login/me.

## Known production hardening items

- This implementation provides one initial administrator role; fine-grained multi-role permissions, password reset/MFA, shared rate limiting, provider delivery webhooks, upload validation for an event poster, and a formal institutional retention/consent policy are deployment follow-ups.
- Email/WhatsApp integrations need real provider sandbox credentials, approved templates and end-to-end testing; no credentials are included.
- Database-level migrations for future revisions should be reviewed and additive. Never use the no-op downgrade as a rollback strategy.
