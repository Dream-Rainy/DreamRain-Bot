"""Store the temporary level-one login reminder window."""
import sqlalchemy as sa
from alembic import op

revision = "e3618cfda97b"
down_revision = "fa6be72a384f"
branch_labels = depends_on = None


def upgrade(name=""):
    if name:
        return
    op.add_column("pcr_arena_control", sa.Column("login_window_override", sa.JSON(none_as_null=True)))


def downgrade(name=""):
    if name:
        return
    op.drop_column("pcr_arena_control", "login_window_override")
