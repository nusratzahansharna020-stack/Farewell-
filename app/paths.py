"""Runtime filesystem locations.

The app must import cleanly on read-only serverless platforms (Vercel, AWS
Lambda, Cloud Run) where the code bundle is mounted read-only and only the
temporary directory is writable. Every path used at runtime is resolved here,
and directory creation never raises at import time.
"""

import os
import tempfile

APP_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(APP_DIR)
STATIC_DIR = os.path.join(APP_DIR, "static")
INDEX_HTML = os.path.join(STATIC_DIR, "index.html")

# Markers set by serverless platforms. They mean: cwd/bundle is read-only,
# tempfile.gettempdir() is the only writable location and it is ephemeral.
_SERVERLESS_MARKERS = (
    "VERCEL",                    # Vercel (all Python runtimes)
    "AWS_LAMBDA_FUNCTION_NAME",  # AWS Lambda / SAM
    "AWS_EXECUTION_ENV",
    "LAMBDA_TASK_ROOT",
    "K_SERVICE",                 # Google Cloud Run
    "WEBSITE_INSTANCE_ID",       # Azure App Service
)


def is_serverless() -> bool:
    return any(os.getenv(marker) for marker in _SERVERLESS_MARKERS)


SERVERLESS = is_serverless()


def _resolve_upload_dir() -> str:
    configured = os.getenv("UPLOAD_DIR")
    if configured:
        return os.path.abspath(configured)
    if SERVERLESS:
        return os.path.join(tempfile.gettempdir(), "farewell-uploads")
    return os.path.join(PROJECT_DIR, "uploads")


UPLOAD_DIR = _resolve_upload_dir()


def ensure_dir(path: str) -> bool:
    """Create ``path`` if needed. Returns False instead of raising.

    A read-only filesystem must never abort application import: the app still
    serves the public form, and only features that need that directory fail.
    """
    try:
        os.makedirs(path, exist_ok=True)
        return True
    except OSError:
        return False
