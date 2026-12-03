"""Calendar subscriptions and durable notification receipts on the subject database."""
from alembic import op
import sqlalchemy as sa

revision = "c7e24d9a610b"
down_revision = "b3d01ac9f842"
branch_labels = None
depends_on = None


def upgrade(name=""):
    if name:
        return
    op.create_table("pcr_calendar_subscription",
        sa.Column("group_uuid", sa.String(36), sa.ForeignKey("bot_subject.id"), primary_key=True),
        sa.Column("servers", sa.JSON(), nullable=False),
        sa.Column("hour", sa.Integer(), nullable=False),
        sa.Column("minute", sa.Integer(), nullable=False),
        sa.Column("expire_remind", sa.Boolean(), nullable=False),
        sa.Column("legacy_key", sa.String(64)))
    op.create_table("bot_delivery",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("event_key", sa.String(180), nullable=False),
        sa.Column("target_kind", sa.String(8), nullable=False),
        sa.Column("target_uuid", sa.String(36), sa.ForeignKey("bot_subject.id"), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.BigInteger(), nullable=False),
        sa.Column("ready_at", sa.BigInteger()),
        sa.UniqueConstraint("source", "event_key", "target_kind", "target_uuid", name=op.f("uq_bot_delivery_source")))
    op.create_index("ix_bot_delivery_target_uuid", "bot_delivery", ["target_uuid"])
    op.create_index("ix_bot_delivery_due", "bot_delivery", ["source", "ready_at", "expires_at"])
    op.create_table("bot_delivery_attempt",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("delivery_id", sa.Integer(), sa.ForeignKey("bot_delivery.id"), nullable=False),
        sa.Column("attempted_at", sa.BigInteger(), nullable=False),
        sa.Column("sender", sa.String(100), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("message_id", sa.Text()))
    op.create_index("ix_bot_delivery_attempt_delivery_id", "bot_delivery_attempt", ["delivery_id"])


def downgrade(name=""):
    if name:
        return
    db = op.get_bind()
    if db.scalar(sa.text("SELECT COUNT(*) FROM pcr_calendar_subscription WHERE legacy_key IS NULL")):
        raise RuntimeError("存在升级后编辑的日程配置，请导出并核对后再降级。")
    if db.scalar(sa.text("SELECT COUNT(*) FROM bot_delivery")):
        raise RuntimeError("存在日程待发记录或回执，请备份并核对后再降级。")
    op.drop_table("bot_delivery_attempt")
    op.drop_table("bot_delivery")
    op.drop_table("pcr_calendar_subscription")
