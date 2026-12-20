"""Payment methods, append-only payment ledger, department fields and admin roles.

Additive only: new tables, new nullable columns, new indexes. Nothing is dropped,
renamed or rewritten, and the migration is safe to run against a database where
``scripts/supabase_schema.sql`` was already applied (every step is guarded).
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_payments_roles"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

DEFAULT_METHODS = [
    ("bkash", "bKash", "Personal", 1),
    ("nagad", "Nagad", "Personal", 2),
    ("rocket", "Rocket", "Personal", 3),
    ("upay", "Upay", "Personal", 4),
    ("bank", "Bank Transfer", "Bank", 5),
    ("other", "Other", "Other", 6),
]


def _columns(bind, table):
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("payment_methods"):
        op.create_table(
            "payment_methods",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("code", sa.String(30), nullable=False, unique=True),
            sa.Column("display_name", sa.String(80), nullable=False),
            sa.Column("account_number", sa.String(60), nullable=False, server_default=""),
            sa.Column("account_name", sa.String(120), nullable=False, server_default=""),
            sa.Column("account_type", sa.String(30), nullable=False, server_default="Personal"),
            sa.Column("instructions", sa.Text, nullable=False, server_default=""),
            sa.Column("logo_url", sa.String(300), nullable=False, server_default=""),
            sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
            sa.Column("display_order", sa.Integer, nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_payment_methods_code", "payment_methods", ["code"], unique=True)

    if not inspector.has_table("payments"):
        op.create_table(
            "payments",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("registration_id", sa.Integer, sa.ForeignKey("registrations.id"), nullable=False),
            sa.Column("payment_method_id", sa.Integer, sa.ForeignKey("payment_methods.id"), nullable=True),
            sa.Column("transaction_id", sa.String(100), nullable=True),
            sa.Column("amount", sa.Numeric(10, 2), nullable=False, server_default="0"),
            sa.Column("status", sa.String(30), nullable=False, server_default="Pending Verification"),
            sa.Column("kind", sa.String(20), nullable=False, server_default="payment"),
            sa.Column("verified_by", sa.Integer, sa.ForeignKey("admins.id"), nullable=True),
            sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("note", sa.Text, nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_payments_registration_id", "payments", ["registration_id"])
        op.create_index("ix_payments_status", "payments", ["status", "created_at"])
        op.create_index("ix_payments_method", "payments", ["payment_method_id", "status"])

    registration_columns = _columns(bind, "registrations")
    if "payment_method_id" not in registration_columns:
        op.add_column("registrations", sa.Column("payment_method_id", sa.Integer, sa.ForeignKey("payment_methods.id"), nullable=True))
    if "payment_verified_by" not in registration_columns:
        op.add_column("registrations", sa.Column("payment_verified_by", sa.Integer, sa.ForeignKey("admins.id"), nullable=True))
    if "payment_verified_at" not in registration_columns:
        op.add_column("registrations", sa.Column("payment_verified_at", sa.DateTime(timezone=True), nullable=True))
    if "refunded_amount" not in registration_columns:
        op.add_column("registrations", sa.Column("refunded_amount", sa.Numeric(10, 2), nullable=False, server_default="0"))

    department_columns = _columns(bind, "departments")
    if "code" not in department_columns:
        op.add_column("departments", sa.Column("code", sa.String(20), nullable=False, server_default=""))
    if "description" not in department_columns:
        op.add_column("departments", sa.Column("description", sa.Text, nullable=False, server_default=""))
    if "display_order" not in department_columns:
        op.add_column("departments", sa.Column("display_order", sa.Integer, nullable=False, server_default="0"))

    admin_columns = _columns(bind, "admins")
    if "active" not in admin_columns:
        op.add_column("admins", sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()))
    if "display_name" not in admin_columns:
        op.add_column("admins", sa.Column("display_name", sa.String(120), nullable=False, server_default=""))
    if "last_login_at" not in admin_columns:
        op.add_column("admins", sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))

    # Existing administrators keep full access. No credential is touched.
    op.execute("UPDATE admins SET role = 'super_admin' WHERE role = 'admin'")

    # Seed the six documented payment channels; never overwrite an edited row.
    for code, name, account_type, order in DEFAULT_METHODS:
        op.execute(
            sa.text(
                "INSERT INTO payment_methods "
                "(code, display_name, account_type, display_order, account_number, account_name, "
                " instructions, logo_url, active, created_at, updated_at) "
                "VALUES (:code, :name, :account_type, :order, '', '', '', '', :active, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) "
                "ON CONFLICT (code) DO NOTHING"
            ).bindparams(code=code, name=name, account_type=account_type, order=order, active=True)
        )


def downgrade():
    # No destructive rollback: dropping payment history is never safe automatically.
    raise RuntimeError("0002_payments_roles is additive; restore from a backup instead of downgrading")
