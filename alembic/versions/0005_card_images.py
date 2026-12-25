"""Store private card image references."""
from alembic import op

revision = "0005_card_images"
down_revision = "0004_oauth_access_lifetime"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE cards
          ADD COLUMN image_object_key TEXT,
          ADD COLUMN image_placement TEXT CHECK (image_placement IN ('question', 'answer')),
          ADD COLUMN image_alt TEXT,
          ADD COLUMN image_diagram TEXT
    """)


def downgrade():
    op.execute("""
        ALTER TABLE cards DROP COLUMN image_diagram, DROP COLUMN image_alt,
          DROP COLUMN image_placement, DROP COLUMN image_object_key
    """)
