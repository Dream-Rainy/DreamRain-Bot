"""Keep verified B-server login credentials across arena worker restarts."""
import sqlalchemy as sa
from alembic import op

revision = "fa6be72a384f"
down_revision = "5ace984ba627"
branch_labels = depends_on = None


def upgrade(name=""):
    if name:
        return
    op.add_column("pcr_arena_query_account", sa.Column("login_credentials_encrypted", sa.Text(), nullable=True))


def downgrade(name=""):
    if name:
        return
    op.drop_column("pcr_arena_query_account", "login_credentials_encrypted")
