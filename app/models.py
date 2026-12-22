from datetime import datetime, timezone
from sqlalchemy import String, Integer, Boolean, DateTime, ForeignKey, Text, UniqueConstraint, Index, Numeric
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .db import Base

def now(): return datetime.now(timezone.utc)

# Channels the committee accepts money through. Seeded on first startup only;
# after that the dashboard owns these rows and nothing overwrites them.
DEFAULT_PAYMENT_METHODS = [
    ("bkash", "bKash", "Personal", 1),
    ("nagad", "Nagad", "Personal", 2),
    ("rocket", "Rocket", "Personal", 3),
    ("upay", "Upay", "Personal", 4),
    ("bank", "Bank Transfer", "Bank", 5),
    ("other", "Other", "Other", 6),
]

class Admin(Base):
    __tablename__ = "admins"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(30), default="admin")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    display_name: Mapped[str] = mapped_column(String(120), default="")
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

class Department(Base):
    __tablename__ = "departments"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    code: Mapped[str] = mapped_column(String(20), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    display_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)

class PaymentMethod(Base):
    """A payment channel (bKash, Nagad, ...) the committee accepts money through."""
    __tablename__ = "payment_methods"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(80))
    account_number: Mapped[str] = mapped_column(String(60), default="")
    account_name: Mapped[str] = mapped_column(String(120), default="")
    account_type: Mapped[str] = mapped_column(String(30), default="Personal")
    instructions: Mapped[str] = mapped_column(Text, default="")
    logo_url: Mapped[str] = mapped_column(String(300), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    display_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

class Registration(Base):
    __tablename__ = "registrations"
    __table_args__ = (UniqueConstraint("registration_number", name="uq_reg_number"), UniqueConstraint("student_id", name="uq_student_id"), Index("ix_reg_status", "registration_status", "payment_status"))
    id: Mapped[int] = mapped_column(primary_key=True)
    registration_id: Mapped[str] = mapped_column(String(24), unique=True, index=True)
    student_name: Mapped[str] = mapped_column(String(180))
    registration_number: Mapped[str] = mapped_column(String(80))
    session: Mapped[str] = mapped_column(String(20), default="2022-2023")
    student_id: Mapped[str] = mapped_column(String(80))
    department_id: Mapped[int] = mapped_column(ForeignKey("departments.id"))
    transaction_id: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    payment_amount: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    # Which channel the student says they paid through. Kept separate from the
    # verification fields below: submitting a transaction ID never verifies a payment.
    payment_method_id: Mapped[int | None] = mapped_column(ForeignKey("payment_methods.id"), nullable=True)
    payment_verified_by: Mapped[int | None] = mapped_column(ForeignKey("admins.id"), nullable=True)
    payment_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    refunded_amount: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    email: Mapped[str] = mapped_column(String(254))
    mobile: Mapped[str] = mapped_column(String(30))
    consent: Mapped[bool] = mapped_column(Boolean, default=False)
    registration_status: Mapped[str] = mapped_column(String(30), default="Pending")
    payment_status: Mapped[str] = mapped_column(String(30), default="Pending Verification")
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    payment_rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    seat_number: Mapped[str | None] = mapped_column(String(30), unique=True, nullable=True)
    benefits: Mapped[str] = mapped_column(Text, default="[]")
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("admins.id"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)
    department: Mapped[Department] = relationship()
    payment_method: Mapped["PaymentMethod | None"] = relationship(foreign_keys=[payment_method_id])

class Setting(Base):
    __tablename__ = "system_settings"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)

class Payment(Base):
    """Append-only money ledger: one row per submitted payment or refund.

    Verification, rejection and refund are recorded as new rows (or by updating
    the verification fields of the submitted row) so the original payment record
    is never overwritten.
    """
    __tablename__ = "payments"
    __table_args__ = (Index("ix_payments_status", "status", "created_at"),
                      Index("ix_payments_method", "payment_method_id", "status"))
    id: Mapped[int] = mapped_column(primary_key=True)
    registration_id: Mapped[int] = mapped_column(ForeignKey("registrations.id"), index=True)
    payment_method_id: Mapped[int | None] = mapped_column(ForeignKey("payment_methods.id"), nullable=True)
    transaction_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    amount: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    status: Mapped[str] = mapped_column(String(30), default="Pending Verification")
    kind: Mapped[str] = mapped_column(String(20), default="payment")  # payment | refund
    verified_by: Mapped[int | None] = mapped_column(ForeignKey("admins.id"), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)

class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    admin_id: Mapped[int | None] = mapped_column(ForeignKey("admins.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(80))
    entity_type: Mapped[str] = mapped_column(String(50))
    entity_id: Mapped[str] = mapped_column(String(80))
    details: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

class NotificationLog(Base):
    __tablename__ = "notification_logs"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_notification_idempotency"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    registration_id: Mapped[int] = mapped_column(ForeignKey("registrations.id"), index=True)
    channel: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(40), default="approval")
    status: Mapped[str] = mapped_column(String(20), default="pending")
    idempotency_key: Mapped[str] = mapped_column(String(180))
    recipient: Mapped[str] = mapped_column(String(254))
    message: Mapped[str] = mapped_column(Text, default="")
    provider_reference: Mapped[str] = mapped_column(String(180), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class StudentProfile(Base):
    """The student portal's registration-number identity.

    Students open their record with a registration number only: no password,
    OTP or e-mail verification. This row is created the first time a number is
    entered and is linked to the registration row once the form is submitted.

    Approval state is deliberately *not* duplicated here: it always comes from
    ``Registration.registration_status`` so a profile can never show "Approved"
    while the registration says otherwise. A profile without a registration is
    simply a draft that has not submitted the form yet.
    """

    __tablename__ = "student_profiles"
    id: Mapped[int] = mapped_column(primary_key=True)
    registration_number: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    registration_id: Mapped[int | None] = mapped_column(ForeignKey("registrations.id"), nullable=True, index=True)
    entry_count: Mapped[int] = mapped_column(Integer, default=0)
    last_entry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)
    registration: Mapped["Registration | None"] = relationship()
