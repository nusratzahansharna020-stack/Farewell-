import os, shutil, io
os.environ["UPLOAD_DIR"] = "./test_uploads"
os.environ["DATABASE_URL"] = "sqlite:///./test_farewell.db"
os.environ["ADMIN_USERNAME"] = "testadmin"
os.environ["ADMIN_PASSWORD"] = "test-password-strong-1"
os.environ["SESSION_SECRET"] = "testing-secret-with-more-than-32-chars"

from fastapi.testclient import TestClient
from app.main import app


def test_full_registration_review_and_seat_flow():
    with TestClient(app) as client:
        login = client.post("/api/admin/login", json={"username": "testadmin", "password": "test-password-strong-1"})
        assert login.status_code == 200
        csrf = login.json()["csrf"]
        headers = {"X-CSRF-Token": csrf}
        dept = client.post("/api/admin/departments", json={"name": "Computer Science"}, headers=headers)
        assert dept.status_code == 200
        payload = {
            "student_name": "Amina Rahman", "registration_number": "REG-1001", "session": "2022-2023",
            "student_id": "ID-1001", "department_id": dept.json()["id"], "transaction_id": "TXN-ABC123",
            "email": "amina@example.com", "mobile": "+8801712345678", "consent": True
        }
        created = client.post("/api/register", json=payload)
        assert created.status_code == 200
        regid = created.json()["registration_id"]
        assert created.json()["payment_status"] == "Pending Verification"
        assert client.post("/api/register", json=payload).status_code == 409
        duplicate_tx = {**payload, "registration_number": "REG-DUP", "student_id": "ID-DUP", "transaction_id": "txn-abc123"}
        assert client.post("/api/register", json=duplicate_tx).status_code == 409
        invalid = {**payload, "registration_number": "REG-1002", "student_id": "ID-1002", "transaction_id": "TXN-ABC124", "session": "2023-2024"}
        assert client.post("/api/register", json=invalid).status_code == 422
        verified_before = client.get("/api/admin/summary").json()["verified_payments"]
        # Scope the lookup to this test's student: other test modules share the
        # disposable database and may have registered students of their own.
        listing = client.get("/api/admin/registrations?search=REG-1001")
        assert listing.json()["total"] == 1
        record_id = listing.json()["items"][0]["id"]
        rejected_approval = client.post(f"/api/admin/registrations/{record_id}/decision", json={"status": "Approved"}, headers=headers)
        assert rejected_approval.status_code == 409
        payment = client.post(f"/api/admin/registrations/{record_id}/payment", json={"status": "Approved"}, headers=headers)
        assert payment.status_code == 200
        approved = client.post(f"/api/admin/registrations/{record_id}/decision", json={"status": "Approved"}, headers=headers)
        assert approved.status_code == 200
        assert approved.json()["registration_status"] == "Approved"
        assert approved.json()["seat_number"]
        repeated = client.post(f"/api/admin/registrations/{record_id}/decision", json={"status": "Approved"}, headers=headers)
        assert repeated.json()["registration_status"] == "Approved"
        detail = client.get(f"/api/admin/registrations/{record_id}").json()
        assert len(detail["notifications"]) == 2
        assert all(n["status"] == "pending" for n in detail["notifications"])
        assert client.get("/api/admin/summary").json()["verified_payments"] == verified_before + 1
        assert client.get("/api/admin/export?format=csv").status_code == 200
        # The seat uniqueness constraint and preflight check prevent a second student taking A-01.
        second = {**payload, "student_name": "Rafi Ahmed", "registration_number": "REG-2002", "student_id": "ID-2002", "transaction_id": "TXN-SECOND"}
        created2 = client.post("/api/register", json=second)
        assert created2.status_code == 200
        listing = client.get("/api/admin/registrations?search=Rafi")
        second_id = listing.json()["items"][0]["id"]
        collision = client.post(f"/api/admin/registrations/{second_id}/seat", json={"seat_number": approved.json()["seat_number"]}, headers=headers)
        assert collision.status_code == 409
        correction = client.post(f"/api/admin/registrations/{second_id}/payment", json={"status": "Verification Required", "reason": "Transaction amount did not match"}, headers=headers)
        assert correction.status_code == 200
        correction_detail = client.get(f"/api/admin/registrations/{second_id}").json()
        assert len(correction_detail["notifications"]) == 2
        assert all(n["status"] == "pending" for n in correction_detail["notifications"])
        from PIL import Image
        image = io.BytesIO()
        Image.new("RGB", (2, 2), "#17695c").save(image, format="PNG")
        upload = client.post("/api/admin/upload-banner", files={"file": ("banner.png", image.getvalue(), "image/png")}, headers=headers)
        assert upload.status_code == 200
        assert upload.json()["url"].startswith("/uploads/")
    shutil.rmtree("test_uploads", ignore_errors=True)
