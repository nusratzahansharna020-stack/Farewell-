import os
import logging
import tempfile
from dotenv import load_dotenv
load_dotenv()
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.pool import NullPool
from .paths import SERVERLESS

log = logging.getLogger("farewell")


def _default_database_url() -> str:
    """SQLite fallback that is writable on read-only serverless filesystems.

    On Vercel/Lambda the working directory is read-only, so the default file
    lives in the temporary directory instead. That directory is ephemeral and
    not shared between instances: set a PostgreSQL URL for anything beyond a
    smoke test.
    """
    if SERVERLESS:
        return "sqlite:///" + os.path.join(tempfile.gettempdir(), "farewell.db")
    return "sqlite:///./farewell.db"


def _url_from_parts() -> str | None:
    """Build the URL from separate values so the password never needs escaping.

    A database password containing ``@ : / ? # %`` cannot be dropped into a URL
    without percent-encoding, and a mis-encoded DATABASE_URL is one of the most
    common deployment failures. When DATABASE_HOST and DATABASE_PASSWORD are
    present they win over DATABASE_URL (Supabase pooler example:
    DATABASE_HOST=aws-0-eu-west-1.pooler.supabase.com,
    DATABASE_USER=postgres.<project-ref>, DATABASE_PORT=6543, DATABASE_PASSWORD=...).
    """
    host = os.getenv("DATABASE_HOST")
    password = os.getenv("DATABASE_PASSWORD")
    if not host or not password:
        return None
    return URL.create(
        "postgresql+psycopg",
        username=os.getenv("DATABASE_USER") or "postgres",
        password=password,
        host=host,
        port=int(os.getenv("DATABASE_PORT") or 5432),
        database=os.getenv("DATABASE_NAME") or "postgres",
        query={"sslmode": os.getenv("DATABASE_SSLMODE") or "require"},
    ).render_as_string(hide_password=False)


def _database_url() -> str:
    configured = _url_from_parts() or (os.getenv("DATABASE_URL") or "").strip() or _default_database_url()
    if configured.startswith("postgres://"):
        configured = configured.replace("postgres://", "postgresql+psycopg://", 1)
    elif configured.startswith("postgresql://"):
        configured = configured.replace("postgresql://", "postgresql+psycopg://", 1)
    return configured


DATABASE_URL = _database_url()

connect_args = {}
engine_options = {"pool_pre_ping": True}

if DATABASE_URL.startswith("sqlite"):
    connect_args = {"check_same_thread": False}
    if SERVERLESS:
        log.warning("Serverless deployment is using ephemeral SQLite at %s. Data is lost on every cold start; "
                    "set DATABASE_URL (or DATABASE_HOST/DATABASE_PASSWORD) to a PostgreSQL instance.", DATABASE_URL)
else:
    # PostgreSQL (Supabase, Neon, RDS, ...). Supabase/pgbouncer in transaction mode does
    # not support session-level prepared statements, and a serverless function must not
    # hold idle connections between invocations.
    connect_args = {"prepare_threshold": None}
    if SERVERLESS:
        engine_options["poolclass"] = NullPool
    else:
        engine_options.update(pool_size=5, max_overflow=5, pool_recycle=1800)

engine = create_engine(DATABASE_URL, connect_args=connect_args, **engine_options)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

class Base(DeclarativeBase):
    pass
