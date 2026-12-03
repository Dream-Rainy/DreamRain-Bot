"""Persist arena subscriptions and B-server observations by subject and game UID."""
from alembic import op
import sqlalchemy as sa

revision = "d84e19bd405a"
down_revision = "c7e24d9a610b"
branch_labels = depends_on = None


def upgrade(name=""):
    if name:
        return
    op.create_table("pcr_arena_subscriber",
        sa.Column("user_uuid", sa.String(36), sa.ForeignKey("bot_subject.id"), primary_key=True),
        sa.Column("group_uuid", sa.String(36), sa.ForeignKey("bot_subject.id")),
        sa.Column("private", sa.Boolean(), nullable=False), sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("choices", sa.JSON()))
    op.create_index("ix_pcr_arena_subscriber_group_uuid", "pcr_arena_subscriber", ["group_uuid"])
    op.create_table("pcr_arena_entry",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner", sa.String(36), sa.ForeignKey("pcr_arena_subscriber.user_uuid"), nullable=False),
        sa.Column("uid", sa.BigInteger(), nullable=False), sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False), sa.Column("notice", sa.Integer(), nullable=False),
        sa.Column("choices", sa.JSON()), sa.UniqueConstraint("owner", "uid", name=op.f("uq_pcr_arena_entry_owner")))
    for key in ("owner", "uid"):
        op.create_index(f"ix_pcr_arena_entry_{key}", "pcr_arena_entry", [key])
    op.create_table("pcr_arena_import", sa.Column("number", sa.String(32), primary_key=True))
    op.create_table("pcr_arena_control", sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reset_day", sa.String(10)), sa.Column("average_seconds", sa.Float()))
    op.execute(sa.text("INSERT INTO pcr_arena_control(id) VALUES (1)"))
    op.create_table("pcr_arena_cn_player",
        sa.Column("uid", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("profile", sa.JSON(), nullable=False), sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("game_day", sa.String(10), nullable=False), sa.Column("rises", sa.JSON(), nullable=False),
        sa.Column("observed_at", sa.BigInteger(), nullable=False))
    op.create_table("pcr_arena_cn_history",
        sa.Column("uid", sa.BigInteger(), sa.ForeignKey("pcr_arena_cn_player.uid"), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True), sa.Column("kind", sa.Integer(), primary_key=True),
        sa.Column("observed_at", sa.BigInteger(), nullable=False), sa.Column("old", sa.BigInteger(), nullable=False),
        sa.Column("new", sa.BigInteger(), nullable=False))


def downgrade(name=""):
    if name:
        return
    db = op.get_bind()
    if any(db.scalar(sa.text(f"SELECT COUNT(*) FROM {t}")) for t in (
        "pcr_arena_subscriber", "pcr_arena_import", "pcr_arena_cn_player")):
        raise RuntimeError("存在竞技场订阅、导入标记或观测历史，请核对并恢复备份。")
    for table in ("pcr_arena_cn_history", "pcr_arena_cn_player", "pcr_arena_control", "pcr_arena_import",
                  "pcr_arena_entry", "pcr_arena_subscriber"):
        op.drop_table(table)
