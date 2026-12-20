"""Test bootstrap: keep the local test database and upload directory disposable.

The workflow test asserts on a freshly seeded database, so leftovers from a
previous run (an existing department, registrations) must be removed before the
app module is imported.
"""

import pathlib
import shutil

ROOT = pathlib.Path(__file__).resolve().parent

for database in ROOT.glob("test_farewell.db*"):
    database.unlink(missing_ok=True)
shutil.rmtree(ROOT / "test_uploads", ignore_errors=True)
