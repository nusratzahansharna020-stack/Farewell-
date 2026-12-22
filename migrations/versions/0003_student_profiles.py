"""Student portal profiles keyed by registration number.

Additive only: one new table, its indexes and a nullable foreign key to
``registrations``. Nothing existing is dropped, renamed or rewritten, no row is
deleted, and the step is guarded so it is safe to run on a database where the
table already exists.

PostgreSQL equivalent (what the Supabase SQL editor receives):

    CREATE TABLE IF NOT EXISTS student_profiles (
        id                  SERIAL PRIMARY KEY,
        registration_number VARCHAR(80)  NOT NULL UNIQUE,
        registration_id     INTEGER      REFERENCES registrations(id),
        entry_count         INTEGER      NOT NULL DEFAULT 0,
        last_entry_at       TIMESTAMPTZ,
        created_at          TIMESTAMPTZ  NOT NULL DEFAULT now(),
        updated_at          TIMESTAMPTZ  NOT NULL DEFAULT now()
    );
    CREATE UNIQUE INDEX IF NOT EXISTS ix_student_profiles_registration_number
        ON student_profiles (registration_number);
    CREATE INDEX IF NOT EXISTS ix_student_profiles_registration_id
        ON student_profiles (registration_id);
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_student_profiles"
down_revision = "0002_payments_roles"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("student_profiles"):
        op.create_table(
            "student_profiles",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("registration_number", sa.String(80), nullable=False, unique=True),
            sa.Column("registration_id", sa.Integer, sa.ForeignKey("registrations.id"), nullable=True),
            sa.Column("entry_count", sa.Integer, nullable=False, server_default="0"),
            sa.Column("last_entry_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_student_profiles_registration_number", "student_profiles", ["registration_number"], unique=True)
        op.create_index("ix_student_profiles_registration_id", "student_profiles", ["registration_id"])
        return

    # Table exists (for example created by scripts/supabase_schema.sql): only add
    # whatever is missing, never recreate or drop anything.
    columns = {c["name"] for c in inspector.get_columns("student_profiles")}
    with op.batch_alter_table("student_profiles") as batch:
        if "entry_count" not in columns:
            batch.add_column(sa.Column("entry_count", sa.Integer, nullable=False, server_default="0"))
        if "last_entry_at" not in columns:
            batch.add_column(sa.Column("last_entry_at", sa.DateTime(timezone=True), nullable=True))
        if "created_at" not in columns:
            batch.add_column(sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
        if "updated_at" not in columns:
            batch.add_column(sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))


def downgrade():
    # Deleting a student profile row would destroy an identifier a student uses to
    # reopen their record, so the downgrade is intentionally a no-op.
    pass
