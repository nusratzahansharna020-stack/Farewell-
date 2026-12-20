"""Additive initial farewell registration schema.

This migration only creates missing tables/indexes. Downgrade intentionally does not
remove data or tables; production rollback must be planned explicitly with a backup.
"""
from alembic import op
from app.db import Base
from app import models
revision="0001_initial"
down_revision=None
branch_labels=None
depends_on=None

def upgrade():
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=True)

def downgrade():
    pass
