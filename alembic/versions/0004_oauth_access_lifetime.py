"""Persist the selected OAuth access token lifetime on each grant."""
from alembic import op

revision = "0004_oauth_access_lifetime"
down_revision = "0003_mcp_oauth"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    ALTER TABLE oauth_grants
    ADD COLUMN IF NOT EXISTS access_lifetime_days INTEGER NOT NULL DEFAULT 7
    """)


def downgrade():
    op.execute("ALTER TABLE oauth_grants DROP COLUMN IF EXISTS access_lifetime_days")
