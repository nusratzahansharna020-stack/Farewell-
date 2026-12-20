"""Test bootstrap: keep the local test database and upload directory disposable.

The workflow test asserts on a freshly seeded database, so leftovers from a
previous run (an existing department, registrations) must be removed before the
app module is imported.

The environment is configured here rather than inside each test module because
``conftest.py`` is imported before any test module: whichever module imports
``app.db`` first decides which database the engine binds to. Setting the values
here keeps every test on the disposable ``test_farewell.db`` instead of the
developer's ``farewell.db``.
"""

import os
import pathlib
import shutil

ROOT = pathlib.Path(__file__).resolve().parent

for database in ROOT.glob("test_farewell.db*"):
    database.unlink(missing_ok=True)
shutil.rmtree(ROOT / "test_uploads", ignore_errors=True)

os.environ["DATABASE_URL"] = "sqlite:///./test_farewell.db"
os.environ["UPLOAD_DIR"] = "./test_uploads"
os.environ["ADMIN_USERNAME"] = "testadmin"
os.environ["ADMIN_PASSWORD"] = "test-password-strong-1"
os.environ["SESSION_SECRET"] = "testing-secret-with-more-than-32-chars"
