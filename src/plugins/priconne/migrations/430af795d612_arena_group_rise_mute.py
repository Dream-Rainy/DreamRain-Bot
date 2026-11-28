"""Keep group arena rise notification rules on the canonical group UUID."""
import sqlalchemy as sa
from alembic import op

revision = "430af795d612"
down_revision = "be716e02a9dc"
branch_labels = depends_on = None


def upgrade(name=""):
    if not name:
        op.create_table(
            "pcr_arena_group_rise_mute",
            sa.Column("group_uuid", sa.String(36), sa.ForeignKey("bot_subject.id"), primary_key=True),
        )


def downgrade(name=""):
    if not name:
        op.drop_table("pcr_arena_group_rise_mute")
