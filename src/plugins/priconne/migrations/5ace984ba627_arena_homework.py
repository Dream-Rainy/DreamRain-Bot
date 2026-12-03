"""Store arena battle lineups uploaded by a group."""
import sqlalchemy as sa
from alembic import op

revision = "5ace984ba627"
down_revision = "430af795d612"
branch_labels = depends_on = None


def upgrade(name=""):
    if name:
        return
    op.create_table(
        "pcr_arena_homework",
        sa.Column("group_uuid", sa.String(36), sa.ForeignKey("bot_subject.id"), primary_key=True),
        sa.Column("region", sa.Integer(), primary_key=True),
        sa.Column("defense", sa.String(20), primary_key=True),
        sa.Column("attack", sa.String(20), primary_key=True),
        sa.Column("result", sa.String(7), primary_key=True),
        sa.Column("recorded_at", sa.BigInteger(), nullable=False),
    )


def downgrade(name=""):
    if name:
        return
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM pcr_arena_homework)")):
        raise RuntimeError("竞技场作业表仍有记录，请导出记录后再降级。")
    op.drop_table("pcr_arena_homework")
