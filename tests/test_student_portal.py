"""Registration-number entry, the pending state and the gated invitation card.

Students identify themselves with a registration number only (no password, OTP
or e-mail verification). The card must stay locked until the committee approves.
"""

import pytest
from fastapi.testclient import TestClient

from app.main import RATE, app


@pytest.fixture
def client():
    # The public endpoints are rate limited per IP for real traffic; each test
    # must start from a clean slate rather than inheriting another test's hits.
    RATE.clear()
    with TestClient(app) as test_client:
        yield test_client
    RATE.clear()


def login(client):
    response = client.post("/api/admin/login", json={"username": "testadmin", "password": "test-password-strong-1"})
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf"]}


def department_id(client, headers, name="Portal Test Department"):
    created = client.post("/api/admin/departments", json={"name": name}, headers=headers)
    assert created.status_code in (200, 409)
    for row in client.get("/api/admin/departments").json():
        if row["name"] == name:
            return row["id"]
    raise AssertionError("department was not created")


def submit(client, regno, dept_id, txn="PORTAL-TXN-1", student_id="PORTAL-ID-1"):
    return client.post("/api/register", json={
        "student_name": "Portal Student",
        "registration_number": regno,
        "student_id": student_id,
        "session": "2022-2023",
        "department_id": dept_id,
        "transaction_id": txn,
        "email": "portal@example.com",
        "mobile": "01712345678",
        "consent": True,
    })


def test_entering_a_registration_number_opens_a_profile_without_any_credential(client):
    response = client.post("/api/student/entry", json={"registration_number": "  9001/22 "})
    assert response.status_code == 200
    state = response.json()
    # Whitespace and case are normalised so the same student always lands on the
    # same profile.
    assert state["registration_number"] == "9001/22"
    assert state["status"] == "Draft"
    assert state["form_available"] is True
    assert state["card_available"] is False
    assert state["registration"] is None


def test_returning_to_the_portal_reuses_the_same_profile(client):
    first = client.post("/api/student/entry", json={"registration_number": "9002/22"}).json()
    second = client.post("/api/student/entry", json={"registration_number": "9002/22"}).json()
    assert first["entry_count"] == 1
    assert second["entry_count"] == 2
    assert second["registration_number"] == first["registration_number"]


def test_an_invalid_registration_number_is_rejected(client):
    for bad in ("!!", "  ", "a b c d!", "x"):
        assert client.post("/api/student/entry", json={"registration_number": bad}).status_code == 422


def test_submission_becomes_pending_and_the_card_stays_locked(client):
    headers = login(client)
    dept = department_id(client, headers)
    assert client.post("/api/student/entry", json={"registration_number": "9003/22"}).status_code == 200

    created = submit(client, "9003/22", dept, txn="PORTAL-TXN-3", student_id="PORTAL-ID-3")
    assert created.status_code == 200
    assert created.json()["registration_status"] == "Pending"

    state = client.post("/api/student/entry", json={"registration_number": "9003/22"}).json()
    assert state["status"] == "Pending"
    assert state["card_available"] is False
    assert state["registration"]["student_name"] == "Portal Student"

    card = client.get("/api/student/card/9003/22")
    assert card.status_code == 403
    assert "approve" in card.json()["detail"].lower()


def test_committee_sees_the_profile_and_one_click_approval_unlocks_the_card(client):
    headers = login(client)
    dept = department_id(client, headers)
    client.post("/api/student/entry", json={"registration_number": "9004/22"})
    assert submit(client, "9004/22", dept, txn="PORTAL-TXN-4", student_id="PORTAL-ID-4").status_code == 200

    listing = client.get("/api/admin/profiles", params={"search": "9004/22"}).json()
    assert listing["total"] == 1
    row = listing["items"][0]
    assert row["status"] == "Pending"
    assert row["transaction_id"] == "PORTAL-TXN-4"
    assert row["student_name"] == "Portal Student"

    approved = client.post(f"/api/admin/profiles/{row['id']}/approve", json={}, headers=headers)
    assert approved.status_code == 200
    body = approved.json()
    assert body["status"] == "Approved"
    assert body["payment_status"] == "Approved"
    assert body["seat_number"]

    state = client.post("/api/student/entry", json={"registration_number": "9004/22"}).json()
    assert state["status"] == "Approved"
    assert state["card_available"] is True

    card = client.get("/api/student/card/9004/22")
    assert card.status_code == 200
    card_body = card.json()
    assert card_body["student"]["registration_number"] == "9004/22"
    assert card_body["student"]["student_id"] == "PORTAL-ID-4"
    assert card_body["student"]["department"] == "Portal Test Department"
    assert card_body["student"]["seat_number"] == body["seat_number"]


def test_rejection_requires_a_reason_and_keeps_the_card_locked(client):
    headers = login(client)
    dept = department_id(client, headers)
    client.post("/api/student/entry", json={"registration_number": "9005/22"})
    assert submit(client, "9005/22", dept, txn="PORTAL-TXN-5", student_id="PORTAL-ID-5").status_code == 200
    row = client.get("/api/admin/profiles", params={"search": "9005/22"}).json()["items"][0]

    assert client.post(f"/api/admin/profiles/{row['id']}/reject", json={}, headers=headers).status_code == 422
    rejected = client.post(f"/api/admin/profiles/{row['id']}/reject", json={"reason": "Transaction not found on statement"}, headers=headers)
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "Rejected"

    state = client.post("/api/student/entry", json={"registration_number": "9005/22"}).json()
    assert state["status"] == "Rejected"
    assert state["card_available"] is False
    assert state["registration"]["rejection_reason"] == "Transaction not found on statement"
    assert client.get("/api/student/card/9005/22").status_code == 403


def test_approving_before_the_form_is_submitted_is_refused(client):
    headers = login(client)
    client.post("/api/student/entry", json={"registration_number": "9006/22"})
    row = client.get("/api/admin/profiles", params={"search": "9006/22"}).json()["items"][0]
    assert row["status"] == "Draft"
    refused = client.post(f"/api/admin/profiles/{row['id']}/approve", json={}, headers=headers)
    assert refused.status_code == 409


def test_profile_endpoints_require_an_admin_session(client):
    assert client.get("/api/admin/profiles").status_code in (401, 403)
    client.post("/api/student/entry", json={"registration_number": "9007/22"})
    row_id = client.get("/api/admin/profiles").status_code  # still unauthenticated
    assert row_id in (401, 403)


def test_public_page_opens_with_the_registration_number_gate(client):
    body = client.get("/").text
    assert 'id="entry-card"' in body
    assert 'id="entry-form"' in body
    assert 'id="status-card"' in body
    # The long form only appears after a registration number opens a profile.
    assert 'class="card hidden" id="register-card"' in body
    # ...and the number itself is locked to what the student entered.
    assert 'readonly placeholder="University registration no."' in body
    # The committee panel ships the profile approval view.
    assert 'data-view="profiles"' in body
    assert 'id="download-card"' in body or 'downloadInvitation' in body


def test_registration_window_errors_name_the_boundary_date(client):
    """A closed window must say when it opens/closes instead of a bare refusal."""
    from datetime import date, timedelta

    from app.db import SessionLocal
    from app.models import Setting

    future = (date.today() + timedelta(days=30)).isoformat()
    with SessionLocal() as db:
        row = db.get(Setting, "registration_start")
        if row:
            row.value = future
        else:
            db.add(Setting(key="registration_start", value=future))
        db.commit()
    try:
        headers = login(client)
        dept = department_id(client, headers)
        refused = submit(client, "9010/22", dept, txn="PORTAL-TXN-10", student_id="PORTAL-ID-10")
        assert refused.status_code == 403
        assert future in refused.json()["detail"]
        assert "opens on" in refused.json()["detail"].lower()
    finally:
        with SessionLocal() as db:
            row = db.get(Setting, "registration_start")
            if row:
                row.value = ""
                db.commit()


@pytest.fixture
def postgres_statements():
    """Compile every ORM statement the app emits for the PostgreSQL dialect.

    PostgreSQL rejects ``FOR UPDATE`` on the nullable side of an outer join
    (SQLSTATE 0A000). SQLite silently accepts it, so ``joinedload(...)
    .with_for_update()`` passes locally and returns 500 in production — exactly
    how the Student Profile "Approve" button broke while the suite stayed green.
    """
    from sqlalchemy import event
    from sqlalchemy.dialects import postgresql

    from app.db import SessionLocal

    collected = []

    def spy(state):
        try:
            collected.append(str(state.statement.compile(dialect=postgresql.dialect())))
        except Exception as exc:  # a compile failure is itself a finding
            collected.append("COMPILE-FAIL " + str(exc))

    event.listen(SessionLocal, "do_orm_execute", spy)
    try:
        yield collected
    finally:
        event.remove(SessionLocal, "do_orm_execute", spy)


def test_profile_approval_statements_are_valid_on_postgresql(client, postgres_statements):
    headers = login(client)
    dept = department_id(client, headers)
    client.post("/api/student/entry", json={"registration_number": "9020/22"})
    assert submit(client, "9020/22", dept, txn="PORTAL-TXN-20", student_id="PORTAL-ID-20").status_code == 200
    row = client.get("/api/admin/profiles", params={"search": "9020/22"}).json()["items"][0]

    postgres_statements.clear()
    approved = client.post(f"/api/admin/profiles/{row['id']}/approve", json={}, headers=headers)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "Approved"

    offenders = [sql for sql in postgres_statements if "FOR UPDATE" in sql and "OUTER JOIN" in sql]
    assert not offenders, "PostgreSQL would reject this statement (0A000): " + (offenders[0] if offenders else "")

    # The approval must survive a re-fetch, and unlock the student's card.
    assert client.get("/api/admin/profiles", params={"search": "9020/22"}).json()["items"][0]["status"] == "Approved"
    state = client.post("/api/student/entry", json={"registration_number": "9020/22"}).json()
    assert state["status"] == "Approved" and state["card_available"] is True
    assert client.get("/api/student/card/9020/22").status_code == 200


def test_registration_decision_statements_are_valid_on_postgresql(client, postgres_statements):
    headers = login(client)
    dept = department_id(client, headers)
    assert submit(client, "9021/22", dept, txn="PORTAL-TXN-21", student_id="PORTAL-ID-21").status_code == 200
    row = client.get("/api/admin/registrations", params={"search": "9021/22"}).json()["items"][0]
    assert client.post(f"/api/admin/registrations/{row['id']}/payment", json={"status": "Approved"}, headers=headers).status_code == 200

    postgres_statements.clear()
    decided = client.post(f"/api/admin/registrations/{row['id']}/decision", json={"status": "Approved"}, headers=headers)
    assert decided.status_code == 200, decided.text
    assert decided.json()["registration_status"] == "Approved"

    offenders = [sql for sql in postgres_statements if "FOR UPDATE" in sql and "OUTER JOIN" in sql]
    assert not offenders, "PostgreSQL would reject this statement (0A000): " + (offenders[0] if offenders else "")


def test_profile_reject_statements_are_valid_on_postgresql(client, postgres_statements):
    headers = login(client)
    dept = department_id(client, headers)
    client.post("/api/student/entry", json={"registration_number": "9022/22"})
    assert submit(client, "9022/22", dept, txn="PORTAL-TXN-22", student_id="PORTAL-ID-22").status_code == 200
    row = client.get("/api/admin/profiles", params={"search": "9022/22"}).json()["items"][0]

    postgres_statements.clear()
    rejected = client.post(f"/api/admin/profiles/{row['id']}/reject", json={"reason": "Transaction not found"}, headers=headers)
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "Rejected"
    offenders = [sql for sql in postgres_statements if "FOR UPDATE" in sql and "OUTER JOIN" in sql]
    assert not offenders, "PostgreSQL would reject this statement (0A000): " + (offenders[0] if offenders else "")


def test_serial_numbers_are_generated_automatically_and_stay_stable(client):
    """Approving assigns the next serial; it never has to be typed by an admin."""
    headers = login(client)
    dept = department_id(client, headers)
    seats = []
    for index, regno in enumerate(["9030/22", "9031/22"], start=1):
        client.post("/api/student/entry", json={"registration_number": regno})
        assert submit(client, regno, dept, txn=f"PORTAL-TXN-4{index}", student_id=f"PORTAL-ID-4{index}").status_code == 200
        row = client.get("/api/admin/profiles", params={"search": regno}).json()["items"][0]
        approved = client.post(f"/api/admin/profiles/{row['id']}/approve", json={}, headers=headers)
        assert approved.status_code == 200, approved.text
        seats.append(approved.json()["seat_number"])

    assert len(set(seats)) == 2, seats
    assert all(seat.isdigit() for seat in seats), seats          # default format is a plain serial
    assert all(len(seat) >= 2 for seat in seats), seats          # zero padded: 01, 02 …
    assert int(seats[1]) == int(seats[0]) + 1, seats             # strictly sequential, no gaps

    # The serial is stored permanently: every later read returns the same value.
    first = client.post("/api/student/entry", json={"registration_number": "9030/22"}).json()
    second = client.post("/api/student/entry", json={"registration_number": "9031/22"}).json()
    assert first["registration"]["seat_number"] == seats[0]
    assert second["registration"]["seat_number"] == seats[1]
    card = client.get("/api/student/card/9030/22").json()
    assert card["seat_number"] == seats[0]


def test_prefix_seat_format_is_configurable(client):
    from app.db import SessionLocal
    from app.models import Setting

    from app.db import SessionLocal as _Session
    headers = login(client)
    dept = department_id(client, headers)

    with _Session() as db:
        row = db.get(Setting, "seat_format")
        if row:
            row.value = "prefix"
        else:
            db.add(Setting(key="seat_format", value="prefix"))
        db.commit()
    try:
        client.post("/api/student/entry", json={"registration_number": "9032/22"})
        assert submit(client, "9032/22", dept, txn="PORTAL-TXN-50", student_id="PORTAL-ID-50").status_code == 200
        profile = client.get("/api/admin/profiles", params={"search": "9032/22"}).json()["items"][0]
        approved = client.post(f"/api/admin/profiles/{profile['id']}/approve", json={}, headers=headers)
        assert approved.status_code == 200, approved.text
        import re as _re
        assert _re.fullmatch(r"[A-Z0-9]+-\d{2,}", approved.json()["seat_number"]), approved.json()["seat_number"]
    finally:
        with _Session() as db:
            row = db.get(Setting, "seat_format")
            if row:
                row.value = "serial"
                db.commit()


def test_invitation_card_carries_the_seat_and_a_qr_code(client):
    headers = login(client)
    dept = department_id(client, headers)
    client.post("/api/student/entry", json={"registration_number": "9033/22"})
    assert submit(client, "9033/22", dept, txn="PORTAL-TXN-60", student_id="PORTAL-ID-60").status_code == 200
    profile = client.get("/api/admin/profiles", params={"search": "9033/22"}).json()["items"][0]
    client.post(f"/api/admin/profiles/{profile['id']}/approve", json={}, headers=headers)

    card = client.get("/api/student/card/9033/22").json()
    assert card["seat_number"]
    assert card["qr"].startswith("data:image/png;base64,")
    import base64
    png = base64.b64decode(card["qr"].split(",", 1)[1])
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(png) > 100


def test_public_pages_no_longer_advertise_the_committee_sign_in(client):
    markup = client.get("/").text.split("<script>")[0]
    assert "Committee sign in" not in markup
    assert 'id="admin-toggle"' not in markup
    assert "<header class=\"topbar\">" in markup


def test_committee_panel_is_reachable_at_admin_and_committee(client):
    for path in ("/admin", "/committee"):
        response = client.get(path)
        assert response.status_code == 200
        body = response.text
        assert "showAdmin()" in body
        assert "endsWith('/admin')" in body and "endsWith('/committee')" in body


def _set_setting(key, value):
    from app.db import SessionLocal
    from app.models import Setting

    with SessionLocal() as db:
        row = db.get(Setting, key)
        if row:
            row.value = value
        else:
            db.add(Setting(key=key, value=value))
        db.commit()


def _approved_card(client, regno, headers, dept, txn, student_id):
    client.post("/api/student/entry", json={"registration_number": regno})
    assert submit(client, regno, dept, txn=txn, student_id=student_id).status_code == 200
    profile = client.get("/api/admin/profiles", params={"search": regno}).json()["items"][0]
    approved = client.post(f"/api/admin/profiles/{profile['id']}/approve", json={}, headers=headers)
    assert approved.status_code == 200, approved.text
    return client.get(f"/api/student/card/{regno}").json()


def test_the_card_seal_falls_back_to_the_600_taka_default(client):
    """No fee configured and no ledger amount recorded: the seal prints ৳600."""
    _set_setting("registration_fee", "")
    headers = login(client)
    dept = department_id(client, headers)
    card = _approved_card(client, "9040/22", headers, dept, "PORTAL-TXN-70", "PORTAL-ID-70")
    payment = card["payment"]
    assert payment["paid"] is True
    assert payment["amount"] == 600
    assert payment["currency"] == "BDT"
    assert payment["symbol"] == "৳"
    assert payment["status"] == "Approved"


def test_the_card_seal_prints_the_amount_recorded_for_the_student(client):
    """The configured fee is captured on the registration and drives the seal."""
    _set_setting("registration_fee", "750")
    try:
        headers = login(client)
        dept = department_id(client, headers)
        card = _approved_card(client, "9041/22", headers, dept, "PORTAL-TXN-71", "PORTAL-ID-71")
        assert card["payment"]["amount"] == 750
        assert card["payment"]["paid"] is True
    finally:
        _set_setting("registration_fee", "")


def test_a_refunded_registration_is_not_stamped_as_fully_paid(client):
    from app.db import SessionLocal
    from app.models import Registration

    _set_setting("registration_fee", "")
    headers = login(client)
    dept = department_id(client, headers)
    card = _approved_card(client, "9042/22", headers, dept, "PORTAL-TXN-72", "PORTAL-ID-72")
    assert card["payment"]["amount"] == 600, "the recorded amount must not be rewritten by a refund"

    with SessionLocal() as db:
        reg = db.query(Registration).filter_by(registration_number="9042/22").one()
        reg.refunded_amount = 200
        db.commit()
    partial = client.get("/api/student/card/9042/22").json()["payment"]
    assert partial["amount"] == 400 and partial["paid"] is True

    with SessionLocal() as db:
        reg = db.query(Registration).filter_by(registration_number="9042/22").one()
        reg.refunded_amount = 600
        db.commit()
    refunded = client.get("/api/student/card/9042/22").json()["payment"]
    assert refunded["paid"] is False, "a fully refunded registration must not show a PAID seal"


def test_the_card_renderer_draws_the_boarding_pass(client):
    """The invitation card is the vintage botanical boarding pass, drawn on canvas."""
    page = client.get("/").text
    # Ticket geometry: scalloped edges, tear-off notches and the perforated divider.
    for helper in ("function cardTicketPath(", "function cardSprig(", "function drawPostalStamp(",
                   "function spacedCenter(", "function arcTextBottom(", "function fitFont(",
                   "function bdtAmount(", "function cardFileName("):
        assert helper in page, helper
    # Main pass fields.
    for token in ("'Date'", "'Destination / Venue'", "'Passenger'", "'Check-in Time'",
                  "'Boarding / Program Start'", "'Dress Code'", "'Registration ID'"):
        assert token in page, token
    # Stub: seat/serial, RSVP block, QR and barcode.
    for token in ("Seat / Serial No.", "'RSVP · Contacts'", "SCAN AT ENTRANCE", "barcode"):
        assert token in page, token
    # The postal stamp carries the approval wordmark and the paid amount.
    assert "'APPROVED'" in page
    assert "'PAID'" in page and "'৳'" in page
    # Both download paths exist and stay wired to the card builder.
    assert "async function downloadInvitation(" in page
    assert "async function printInvitation(" in page


def test_the_card_carries_every_boarding_pass_setting(client):
    """Ticket header, times, venue room, dress code and footer all come from settings."""
    values = {
        "ticket_header": "BOARDING PASS",
        "ticket_subtitle": "FAREWELL CEREMONY • FIRST CLASS TICKET",
        "event_title_en": "Farewell Ceremony",
        "event_day": "SATURDAY",
        "checkin_time": "09:30",
        "boarding_time": "10:45",
        "venue_room": "Room 407",
        "dress_code": "Formal Saree / Panjabi",
        "card_footer_note": "Gates close 15 minutes before the programme.",
        "rsvp_contacts": "Nusrat Jahan | 01712345678\nOmar Faruk - 01898765432",
    }
    for key, value in values.items():
        _set_setting(key, value)
    try:
        headers = login(client)
        dept = department_id(client, headers)
        card = _approved_card(client, "9050/22", headers, dept, "PORTAL-TXN-80", "PORTAL-ID-80")
        event = card["event"]
        for key, value in values.items():
            if key == "rsvp_contacts":
                continue
            assert event[key] == value, key
        assert event["boarding_time"] == "10:45"
        assert event["rsvp"] == [
            {"name": "Nusrat Jahan", "phone": "01712345678"},
            {"name": "Omar Faruk", "phone": "01898765432"},
        ]
    finally:
        for key, value in values.items():
            _set_setting(key, "")


def test_a_changed_setting_reaches_an_already_approved_card(client):
    """Saving new values must update existing passes on the next view or download."""
    headers = login(client)
    dept = department_id(client, headers)
    _approved_card(client, "9051/22", headers, dept, "PORTAL-TXN-81", "PORTAL-ID-81")
    before = client.get("/api/student/card/9051/22").json()["event"]["ticket_subtitle"]
    _set_setting("ticket_subtitle", "FAREWELL 2022-2023 • ADMIT ONE")
    try:
        after = client.get("/api/student/card/9051/22").json()["event"]["ticket_subtitle"]
        assert after == "FAREWELL 2022-2023 • ADMIT ONE"
        assert after != before
    finally:
        _set_setting("ticket_subtitle", "")


def test_rsvp_lines_are_parsed_and_capped_at_four():
    from app.main import parse_rsvp

    assert parse_rsvp("") == []
    assert parse_rsvp(None) == []
    assert parse_rsvp("Nusrat Jahan | 01712345678") == [{"name": "Nusrat Jahan", "phone": "01712345678"}]
    assert parse_rsvp("Omar Faruk - 01898765432") == [{"name": "Omar Faruk", "phone": "01898765432"}]
    assert parse_rsvp("Only A Name") == [{"name": "Only A Name", "phone": ""}]
    parsed = parse_rsvp("\n".join(f"Person {i} | 0170000000{i}" for i in range(6)))
    assert len(parsed) == 4, "the stub only has room for four contacts"
    assert parsed[0]["name"] == "Person 0"


def test_an_admin_amount_overrides_the_ledger_amount(client):
    """A figure typed into the boarding-pass settings wins over the recorded payment."""
    _set_setting("registration_fee", "")
    headers = login(client)
    dept = department_id(client, headers)
    _approved_card(client, "9052/22", headers, dept, "PORTAL-TXN-82", "PORTAL-ID-82")
    _set_setting("card_paid_amount", "1,250")
    try:
        payment = client.get("/api/student/card/9052/22").json()["payment"]
        assert payment["amount"] == 1250
        assert payment["source"] == "admin"
        assert payment["paid"] is True
    finally:
        _set_setting("card_paid_amount", "")


def test_an_admin_amount_is_not_reduced_by_a_refund(client):
    """The typed amount replaces the ledger, so a refund does not silently rewrite it."""
    from app.db import SessionLocal
    from app.models import Registration

    _set_setting("registration_fee", "")
    headers = login(client)
    dept = department_id(client, headers)
    _approved_card(client, "9053/22", headers, dept, "PORTAL-TXN-83", "PORTAL-ID-83")
    with SessionLocal() as db:
        reg = db.query(Registration).filter_by(registration_number="9053/22").one()
        reg.refunded_amount = 600
        db.commit()
    _set_setting("card_paid_amount", "1200")
    try:
        payment = client.get("/api/student/card/9053/22").json()["payment"]
        assert payment["amount"] == 1200
        assert payment["refunded"] == 0
        assert payment["source"] == "admin"
    finally:
        _set_setting("card_paid_amount", "")


def test_a_bad_admin_amount_falls_back_to_the_ledger(client):
    _set_setting("registration_fee", "")
    headers = login(client)
    dept = department_id(client, headers)
    _approved_card(client, "9054/22", headers, dept, "PORTAL-TXN-84", "PORTAL-ID-84")
    _set_setting("card_paid_amount", "not-a-number")
    try:
        payment = client.get("/api/student/card/9054/22").json()["payment"]
        assert payment["amount"] == 600
        assert payment["source"] == "ledger"
    finally:
        _set_setting("card_paid_amount", "")
