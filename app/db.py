import os
import logging
import tempfile
from dotenv import load_dotenv
load_dotenv()
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from .paths import SERVERLESS

log = logging.getLogger("farewell")


def _default_database_url() -> str:
    """SQLite fallback that is writable on read-only serverless filesystems.

    On Vercel/Lambda the working directory is read-only, so the default file
    lives in the temporary directory instead. That directory is ephemeral and
    not shared between instances: set DATABASE_URL to PostgreSQL for anything
    beyond a smoke test.
    """
    if SERVERLESS:
        return "sqlite:///" + os.path.join(tempfile.gettempdir(), "farewell.db")
    return "sqlite:///./farewell.db"


DATABASE_URL = os.getenv("DATABASE_URL") or _default_database_url()
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
if SERVERLESS and DATABASE_URL.startswith("sqlite"):
    log.warning("Serverless deployment is using ephemeral SQLite at %s. Data is lost on every cold start; "
                "set DATABASE_URL to a PostgreSQL instance for real use.", DATABASE_URL)
connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

class Base(DeclarativeBase):
    pass
