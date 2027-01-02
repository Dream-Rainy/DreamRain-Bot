"""Store passively observed Official QQ group members for API-restricted bots."""
from alembic import op
import sqlalchemy as sa

revision = "9c4f2a81e7b0"
down_revision = "e3618cfda97b"
branch_labels = None
depends_on = None


def upgrade(name=""):
    if name:
        return
    op.create_table(
        "bot_qq_observed_member",
        sa.Column("app_id", sa.String(64), primary_key=True),
        sa.Column("group_openid", sa.String(128), primary_key=True),
        sa.Column("member_openid", sa.String(128), primary_key=True),
        sa.Column("present", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("nickname", sa.String(128), nullable=True),
        sa.Column("last_seen_at", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
    )
    op.create_index(
        "ix_bot_qq_observed_member_group_present",
        "bot_qq_observed_member",
        ["app_id", "group_openid", "present"],
    )


def downgrade(name=""):
    if name:
        return
    op.drop_index(
        "ix_bot_qq_observed_member_group_present",
        table_name="bot_qq_observed_member",
    )
    op.drop_table("bot_qq_observed_member")
