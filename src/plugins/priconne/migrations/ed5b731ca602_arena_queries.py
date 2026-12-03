"""Hand off authorized profile reads between processes."""
from alembic import op
import sqlalchemy as sa

revision = "ed5b731ca602"
down_revision = "d84e19bd405a"
branch_labels = depends_on = None


def upgrade(name=""):
    if name:
        return
    op.create_table("pcr_arena_request", sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("uid", sa.BigInteger(), nullable=False), sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False), sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("finished_at", sa.BigInteger()), sa.Column("interval", sa.Float()), sa.Column("result", sa.JSON()))
    op.create_index("ix_pcr_arena_request_uid", "pcr_arena_request", ["uid"])
    op.create_index("ix_pcr_arena_request_work", "pcr_arena_request", ["state", "priority", "id"])
    op.create_table("pcr_arena_query_account", sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("worker", sa.String(36), nullable=False), sa.Column("session_key", sa.String(32), nullable=False),
        sa.Column("expires", sa.BigInteger(), nullable=False),
        sa.Column("request_id", sa.Integer(), sa.ForeignKey("pcr_arena_request.id")),
        sa.Column("token", sa.String(32)), sa.Column("pause_reason", sa.String(16)),
        sa.Column("challenge_code", sa.String(32)), sa.Column("challenge_data", sa.JSON()), sa.Column("solution", sa.Text()),
        sa.UniqueConstraint("challenge_code", name=op.f("uq_pcr_arena_query_account_challenge_code")))


def downgrade(name=""):
    if name:
        return
    db = op.get_bind()
    if db.scalar(sa.text("SELECT COUNT(*) FROM pcr_arena_request WHERE state IN ('queued','running','waiting')")):
        raise RuntimeError("仍有待处理的竞技场查询或验证，请停止接单并核对后再降级。")
    op.drop_table("pcr_arena_query_account")
    op.drop_table("pcr_arena_request")
