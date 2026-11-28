"""Own entertainment settings, bounded counters and message-source intervals by UUID."""
import sqlalchemy as sa
from alembic import op

revision = "be716e02a9dc"
down_revision = "a5169bcc704e"
branch_labels = depends_on = None


def subject(name, *, primary=False, nullable=False):
    return sa.Column(name, sa.String(36), sa.ForeignKey("bot_subject.id"), primary_key=primary, nullable=nullable)


def upgrade(name=""):
    if name:
        return
    op.create_table("bot_meal_quota", subject("owner", primary=True),
                    sa.Column("day", sa.Date(), primary_key=True), sa.Column("hits", sa.Integer(), nullable=False))
    op.create_table("bot_guess_score", subject("room", primary=True), subject("owner", primary=True),
                    sa.Column("day", sa.Date(), primary_key=True), sa.Column("mode", sa.String(32), primary_key=True),
                    sa.Column("hits", sa.Integer(), nullable=False), sa.Column("name", sa.String(128), nullable=False))
    op.create_table("bot_guess_settings", subject("room", primary=True),
                    sa.Column("enabled", sa.JSON(), nullable=False), sa.Column("options", sa.JSON(), nullable=False))
    op.create_table("bot_fortune_theme", subject("room", primary=True), sa.Column("theme", sa.String(64), nullable=False))
    op.create_table("bot_cloud_schedule", subject("room", primary=True),
                    sa.Column("enabled", sa.Boolean(), nullable=False), sa.Column("utc_time", sa.Time()))
    op.create_table("bot_cloud_source", sa.Column("id", sa.Integer(), primary_key=True), subject("room"),
                    sa.Column("since", sa.DateTime(), nullable=False), sa.Column("provider", sa.String(16), nullable=False),
                    sa.Column("bot", sa.String(64), nullable=False), sa.Column("address", sa.String(128), nullable=False))
    op.create_index("ix_bot_cloud_source_room", "bot_cloud_source", ["room"])
    op.create_table("bot_meme_mode", sa.Column("meme_key", sa.String(64), primary_key=True),
                    sa.Column("mode", sa.Integer(), nullable=False))
    op.create_table("bot_meme_scene_rule", subject("subject", primary=True),
                    sa.Column("meme_key", sa.String(64), primary_key=True), sa.Column("mode", sa.Integer(), primary_key=True),
                    sa.Column("allowed", sa.Boolean(), nullable=False))
    op.create_table("bot_meme_use", sa.Column("id", sa.Integer(), primary_key=True), subject("room", nullable=True),
                    subject("owner"), sa.Column("adapter", sa.String(32), nullable=False),
                    sa.Column("bot", sa.String(64), nullable=False), sa.Column("at", sa.DateTime(), nullable=False), sa.Column("meme_key", sa.String(64), nullable=False))
    for column in ("room", "owner", "at"):
        op.create_index(f"ix_bot_meme_use_{column}", "bot_meme_use", [column])


def downgrade(name=""):
    if name:
        return
    tables = ("bot_meme_scene_rule", "bot_meme_mode", "bot_meme_use", "bot_cloud_source", "bot_cloud_schedule", "bot_fortune_theme",
              "bot_guess_settings", "bot_guess_score", "bot_meal_quota")
    if any(op.get_bind().scalar(sa.select(sa.func.count()).select_from(sa.table(t))) for t in tables):
        raise RuntimeError("请先备份并处理娱乐插件数据再降级。")
    for table in tables:
        op.drop_table(table)
