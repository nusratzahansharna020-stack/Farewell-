import os

os.environ.setdefault("UPLOAD_DIR", "./test_uploads")
os.environ.setdefault("DATABASE_URL", "sqlite:///./test_farewell.db")
os.environ.setdefault("ADMIN_USERNAME", "testadmin")
os.environ.setdefault("ADMIN_PASSWORD", "test-password-strong-1")
os.environ.setdefault("SESSION_SECRET", "testing-secret-with-more-than-32-chars")

from fastapi.testclient import TestClient
from app.main import app
from app.db import Base, SessionLocal, engine
from app.models import Admin, Department, NotificationLog, Payment, PaymentMethod, Registration
from app.security import hash_password

BASE = "/api/admin"


def _login(client, username, password):
    response = client.post(f"{BASE}/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": response.json()["csrf"]}


def _cleanup():
    """Remove only the rows this module created so later tests keep a pristine database."""
    Base.metadata.create_all(bind=engine)  # first run: the app has not started yet
    with SessionLocal() as db:
        ids = [r.id for r in db.query(Registration).filter(Registration.registration_number.like("PAYTEST%"))]
        if ids:
            db.query(Payment).filter(Payment.registration_id.in_(ids)).delete(synchronize_session=False)
            db.query(NotificationLog).filter(NotificationLog.registration_id.in_(ids)).delete(synchronize_session=False)
            db.query(Registration).filter(Registration.id.in_(ids)).delete(synchronize_session=False)
        db.query(Admin).filter(Admin.username.like("paytest_%")).delete(synchronize_session=False)
        db.query(PaymentMethod).filter(PaymentMethod.code.like("paytest_%")).delete(synchronize_session=False)
        db.query(Department).filter(Department.name.like("PAYTEST%")).delete(synchronize_session=False)
        db.commit()


def test_payment_methods_verification_refunds_and_roles():
    _cleanup()
    try:
        with TestClient(app) as client:
            headers = _login(client, "testadmin", "test-password-strong-1")

            # --- payment channels are configured from the dashboard, seeded ones exist
            methods = client.get("/api/payment-methods").json()
            assert {m["code"] for m in methods} >= {"bkash", "nagad", "rocket", "upay", "bank", "other"}

            created = client.post(f"{BASE}/payment-methods",
                                  json={"code": "paytest_wallet", "display_name": "PayTest Wallet", "account_number": "01700000000"},
                                  headers=headers)
            assert created.status_code == 200, created.text
            assert created.json()["active"] is True
            duplicate = client.post(f"{BASE}/payment-methods", json={"code": "paytest_wallet", "display_name": "Again"}, headers=headers)
            assert duplicate.status_code == 409
            patched = client.patch(f"{BASE}/payment-methods/{created.json()['id']}",
                                   json={"instructions": "Send money, then submit the transaction ID."}, headers=headers)
            assert patched.status_code == 200 and "Send money" in patched.json()["instructions"]

            # --- fee and department
            assert client.patch(f"{BASE}/settings", json={"registration_fee": "500"}, headers=headers).status_code == 200
            dept = client.post(f"{BASE}/departments", json={"name": "PAYTEST Computer Science"}, headers=headers)
            assert dept.status_code == 200, dept.text

            registration = {
                "student_name": "Payment Test Student", "registration_number": "PAYTEST-1", "session": "2022-2023",
                "student_id": "PAYTEST-ID-1", "department_id": dept.json()["id"], "transaction_id": "PAYTEST-TXN-1",
                "email": "paytest@example.com", "mobile": "+8801712345678", "consent": True,
                "payment_method": "paytest_wallet",
            }
            submitted = client.post("/api/register", json=registration)
            assert submitted.status_code == 200, submitted.text
            assert submitted.json()["payment_method"] == "paytest_wallet"
            # Submitting a transaction ID must never verify a payment.
            assert submitted.json()["payment_status"] == "Pending Verification"

            listing = client.get(f"{BASE}/registrations?search=Payment Test Student").json()
            record = listing["items"][0]
            rid = record["id"]
            assert record["payment_method"] == "PayTest Wallet"
            assert record["payment_verified_at"] == ""
            assert record["refunded_amount"] == 0

            ledger = client.get(f"{BASE}/payments?status=Pending Verification").json()
            assert ledger["total"] == 1
            entry = ledger["items"][0]
            assert entry["kind"] == "payment" and entry["method"] == "paytest_wallet"
            assert entry["amount"] == 500.0 and entry["verified_by"] == ""

            # --- verification records who approved it, when, and through which channel
            verified = client.post(f"{BASE}/registrations/{rid}/payment", json={"status": "Approved"}, headers=headers)
            assert verified.status_code == 200
            detail = client.get(f"{BASE}/registrations/{rid}").json()
            assert detail["payment_status"] == "Approved" and detail["payment_verified_at"] != ""
            with SessionLocal() as db:
                row = db.query(Payment).filter_by(registration_id=rid, kind="payment").one()
                assert row.status == "Approved" and row.verified_by is not None and row.amount == 500

            # --- refunds are appended, never overwriting the original payment
            refund = client.post(f"{BASE}/registrations/{rid}/refund", json={"amount": "200", "reason": "Student withdrew"}, headers=headers)
            assert refund.status_code == 200, refund.text
            assert refund.json()["refunded_amount"] == 200.0
            over = client.post(f"{BASE}/registrations/{rid}/refund", json={"amount": "400", "reason": "Too much"}, headers=headers)
            assert over.status_code == 422
            with SessionLocal() as db:
                original = db.query(Payment).filter_by(registration_id=rid, kind="payment").one()
                refunds = db.query(Payment).filter_by(registration_id=rid, kind="refund").all()
                assert original.amount == 500 and original.status == "Approved"
                assert len(refunds) == 1 and refunds[0].amount == -200

            # --- role enforcement lives on the backend
            with SessionLocal() as db:
                for username, role, active in [("paytest_viewer", "viewer", True),
                                               ("paytest_root", "super_admin", True),
                                               ("paytest_off", "admin", False)]:
                    db.add(Admin(username=username, password_hash=hash_password("test-password-strong-1"), role=role, active=active))
                db.commit()

            viewer = TestClient(app)
            viewer_headers = _login(viewer, "paytest_viewer", "test-password-strong-1")
            assert viewer.get(f"{BASE}/registrations").status_code == 200
            assert viewer.post(f"{BASE}/registrations/{rid}/payment", json={"status": "Approved"}, headers=viewer_headers).status_code == 403
            assert viewer.post(f"{BASE}/registrations/{rid}/refund", json={"amount": "1", "reason": "x"}, headers=viewer_headers).status_code == 403
            assert viewer.get(f"{BASE}/roles").status_code == 403

            root = TestClient(app)
            root_headers = _login(root, "paytest_root", "test-password-strong-1")
            roles = root.get(f"{BASE}/roles")
            assert roles.status_code == 200
            assert set(roles.json()["roles"]) == {"super_admin", "admin", "payment_manager", "registration_manager", "viewer"}

            disabled = TestClient(app)
            blocked = disabled.post(f"{BASE}/login", json={"username": "paytest_off", "password": "test-password-strong-1"})
            assert blocked.status_code == 403
            assert root.post(f"{BASE}/registrations/{rid}/payment", json={"status": "Rejected", "reason": "Not verifiable"},
                             headers=root_headers).status_code == 200
    finally:
        _cleanup()
