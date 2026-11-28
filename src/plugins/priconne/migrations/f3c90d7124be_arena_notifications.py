"""Persist arena notification candidates and explicit official private delivery choices."""
from alembic import op
import sqlalchemy as sa

revision = "f3c90d7124be"
down_revision = "ed5b731ca602"
branch_labels = depends_on = None


def upgrade(name=""):
    if name:
        return
    op.add_column("pcr_arena_subscriber", sa.Column("private_app", sa.String(64)))
    op.add_column("pcr_arena_entry", sa.Column("since_version", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("pcr_arena_entry", sa.Column("login_baseline", sa.BigInteger()))
    op.create_table("pcr_arena_pending_change",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("event_key", sa.String(100), nullable=False),
        sa.Column("observed_at", sa.BigInteger(), nullable=False), sa.Column("payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint("event_key", name=op.f("uq_pcr_arena_pending_change_event_key")))


def downgrade(name=""):
    if name:
        return
    db = op.get_bind()
    prefs = sa.table("pcr_arena_subscriber", sa.column("choices", sa.JSON()))
    has_official_choices = any(option.get("private_app") for choices in db.scalars(sa.select(prefs.c.choices))
                               for option in choices or [])
    checks = ("SELECT COUNT(*) FROM pcr_arena_pending_change",
              "SELECT COUNT(*) FROM bot_delivery WHERE source = 'arena.change'",
              "SELECT COUNT(*) FROM pcr_arena_subscriber WHERE private_app IS NOT NULL")
    if has_official_choices or any(db.scalar(sa.text(sql)) for sql in checks):
        raise RuntimeError("存在竞技场待发项、投递记录或待核对的私聊设置，请备份核对后再降级。")
    op.drop_table("pcr_arena_pending_change")
    op.drop_column("pcr_arena_entry", "login_baseline")
    op.drop_column("pcr_arena_entry", "since_version")
    op.drop_column("pcr_arena_subscriber", "private_app")
