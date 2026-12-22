-- ============================================================
-- University Annual Farewell Registration — Supabase / PostgreSQL schema
-- Idempotent (safe to re-run). No DROP, no data loss.
-- Base schema = Alembic 0001_initial | Additions = Alembic 0002_payments_roles
--
-- Run this in the Supabase SQL Editor once, then set DATABASE_URL on the host.
-- The application connects directly as the table owner; RLS is enabled with no
-- policies so the public anon key cannot read student data through PostgREST.
-- ============================================================
BEGIN;

-- ---------- 1. BASE TABLES (existing schema) ----------
CREATE TABLE IF NOT EXISTS admins (
    id SERIAL PRIMARY KEY,
    username VARCHAR(80) NOT NULL,
    password_hash VARCHAR(256) NOT NULL,
    role VARCHAR(30) NOT NULL DEFAULT 'admin',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_admins_username ON admins (username);

CREATE TABLE IF NOT EXISTS departments (
    id SERIAL PRIMARY KEY,
    name VARCHAR(120) NOT NULL,
    active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_departments_name ON departments (name);

CREATE TABLE IF NOT EXISTS registrations (
    id SERIAL PRIMARY KEY,
    registration_id VARCHAR(24) NOT NULL,
    student_name VARCHAR(180) NOT NULL,
    registration_number VARCHAR(80) NOT NULL,
    session VARCHAR(20) NOT NULL DEFAULT '2022-2023',
    student_id VARCHAR(80) NOT NULL,
    department_id INTEGER NOT NULL REFERENCES departments (id),
    transaction_id VARCHAR(100) NOT NULL,
    payment_amount NUMERIC(10,2) NOT NULL DEFAULT 0,
    email VARCHAR(254) NOT NULL,
    mobile VARCHAR(30) NOT NULL,
    consent BOOLEAN NOT NULL DEFAULT false,
    registration_status VARCHAR(30) NOT NULL DEFAULT 'Pending',
    payment_status VARCHAR(30) NOT NULL DEFAULT 'Pending Verification',
    rejection_reason TEXT,
    payment_rejection_reason TEXT,
    seat_number VARCHAR(30),
    benefits TEXT NOT NULL DEFAULT '[]',
    approved_by INTEGER REFERENCES admins (id),
    approved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_reg_number UNIQUE (registration_number),
    CONSTRAINT uq_student_id UNIQUE (student_id),
    CONSTRAINT uq_registrations_seat UNIQUE (seat_number)
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_registrations_registration_id ON registrations (registration_id);
CREATE UNIQUE INDEX IF NOT EXISTS ix_registrations_transaction_id ON registrations (transaction_id);
CREATE INDEX          IF NOT EXISTS ix_reg_status ON registrations (registration_status, payment_status);

CREATE TABLE IF NOT EXISTS system_settings (
    key VARCHAR(100) PRIMARY KEY,
    value TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id SERIAL PRIMARY KEY,
    admin_id INTEGER REFERENCES admins (id),
    action VARCHAR(80) NOT NULL,
    entity_type VARCHAR(50) NOT NULL,
    entity_id VARCHAR(80) NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS notification_logs (
    id SERIAL PRIMARY KEY,
    registration_id INTEGER NOT NULL REFERENCES registrations (id),
    channel VARCHAR(20) NOT NULL,
    kind VARCHAR(40) NOT NULL DEFAULT 'approval',
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    idempotency_key VARCHAR(180) NOT NULL,
    recipient VARCHAR(254) NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    provider_reference VARCHAR(180) NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_notification_idempotency UNIQUE (idempotency_key)
);
CREATE INDEX IF NOT EXISTS ix_notification_logs_registration_id ON notification_logs (registration_id);

-- ---------- 2. NEW: payment providers ----------
CREATE TABLE IF NOT EXISTS payment_methods (
    id SERIAL PRIMARY KEY,
    code VARCHAR(30) NOT NULL UNIQUE,          -- bkash | nagad | rocket | upay | bank | other
    display_name VARCHAR(80) NOT NULL,
    account_number VARCHAR(60) NOT NULL DEFAULT '',
    account_name VARCHAR(120) NOT NULL DEFAULT '',
    account_type VARCHAR(30) NOT NULL DEFAULT 'Personal',
    instructions TEXT NOT NULL DEFAULT '',
    logo_url VARCHAR(300) NOT NULL DEFAULT '',
    active BOOLEAN NOT NULL DEFAULT true,
    display_order INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------- 3. NEW: append-only payment ledger (verification + refund history) ----------
CREATE TABLE IF NOT EXISTS payments (
    id SERIAL PRIMARY KEY,
    registration_id INTEGER NOT NULL REFERENCES registrations (id),
    payment_method_id INTEGER REFERENCES payment_methods (id),
    transaction_id VARCHAR(100),
    amount NUMERIC(10,2) NOT NULL DEFAULT 0,
    status VARCHAR(30) NOT NULL DEFAULT 'Pending Verification',
    kind VARCHAR(20) NOT NULL DEFAULT 'payment',   -- payment | refund
    verified_by INTEGER REFERENCES admins (id),
    verified_at TIMESTAMPTZ,
    note TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_payments_reg    ON payments (registration_id);
CREATE INDEX IF NOT EXISTS ix_payments_status ON payments (status, created_at);
CREATE INDEX IF NOT EXISTS ix_payments_method ON payments (payment_method_id, status);

-- ---------- 3b. NEW: student portal profiles (registration-number entry) ----------
-- Purely additive. Approval state is not duplicated here: it always comes from
-- registrations.registration_status, so a profile can never claim approval the
-- committee did not grant. No row in an existing table is touched.
CREATE TABLE IF NOT EXISTS student_profiles (
    id SERIAL PRIMARY KEY,
    registration_number VARCHAR(80) NOT NULL UNIQUE,
    registration_id INTEGER REFERENCES registrations (id),
    entry_count INTEGER NOT NULL DEFAULT 0,
    last_entry_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_student_profiles_registration_number ON student_profiles (registration_number);
CREATE INDEX IF NOT EXISTS ix_student_profiles_registration_id ON student_profiles (registration_id);

-- ---------- 4. NEW COLUMNS (payment method kept SEPARATE from verification) ----------
ALTER TABLE registrations ADD COLUMN IF NOT EXISTS payment_method_id   INTEGER REFERENCES payment_methods (id);
ALTER TABLE registrations ADD COLUMN IF NOT EXISTS payment_verified_by INTEGER REFERENCES admins (id);
ALTER TABLE registrations ADD COLUMN IF NOT EXISTS payment_verified_at TIMESTAMPTZ;
ALTER TABLE registrations ADD COLUMN IF NOT EXISTS refunded_amount     NUMERIC(10,2) NOT NULL DEFAULT 0;

ALTER TABLE departments ADD COLUMN IF NOT EXISTS code VARCHAR(20) NOT NULL DEFAULT '';
ALTER TABLE departments ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '';
ALTER TABLE departments ADD COLUMN IF NOT EXISTS display_order INTEGER NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX IF NOT EXISTS uq_departments_code ON departments (code) WHERE code <> '';

ALTER TABLE admins ADD COLUMN IF NOT EXISTS active BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE admins ADD COLUMN IF NOT EXISTS display_name VARCHAR(120) NOT NULL DEFAULT '';
ALTER TABLE admins ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMPTZ;

-- Role values restricted to the five documented roles
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_admins_role') THEN
    ALTER TABLE admins ADD CONSTRAINT ck_admins_role
      CHECK (role IN ('super_admin','admin','payment_manager','registration_manager','viewer'));
  END IF;
END $$;

-- Existing administrators keep full access (no credential change)
UPDATE admins SET role = 'super_admin' WHERE role = 'admin';

-- ---------- 5. SEED payment providers (edit later from the dashboard) ----------
INSERT INTO payment_methods (code, display_name, account_type, display_order) VALUES
  ('bkash',  'bKash',         'Personal', 1),
  ('nagad',  'Nagad',         'Personal', 2),
  ('rocket', 'Rocket',        'Personal', 3),
  ('upay',   'Upay',          'Personal', 4),
  ('bank',   'Bank Transfer', 'Bank',     5),
  ('other',  'Other',         'Other',    6)
ON CONFLICT (code) DO NOTHING;

-- ---------- 6. SECURITY: block Supabase REST (anon key) access to these tables ----------
ALTER TABLE admins            ENABLE ROW LEVEL SECURITY;
ALTER TABLE departments       ENABLE ROW LEVEL SECURITY;
ALTER TABLE registrations     ENABLE ROW LEVEL SECURITY;
ALTER TABLE system_settings   ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_logs        ENABLE ROW LEVEL SECURITY;
ALTER TABLE notification_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE payment_methods   ENABLE ROW LEVEL SECURITY;
ALTER TABLE payments          ENABLE ROW LEVEL SECURITY;
ALTER TABLE student_profiles  ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
    REVOKE ALL ON admins, departments, registrations, system_settings,
                  audit_logs, notification_logs, payment_methods, payments,
                  student_profiles FROM anon;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
    REVOKE ALL ON admins, departments, registrations, system_settings,
                  audit_logs, notification_logs, payment_methods, payments,
                  student_profiles FROM authenticated;
  END IF;
END $$;

COMMIT;

-- ---------- 7. Verification ----------
-- SELECT table_name FROM information_schema.tables WHERE table_schema='public' ORDER BY table_name;
-- SELECT code, display_name, active FROM payment_methods ORDER BY display_order;
