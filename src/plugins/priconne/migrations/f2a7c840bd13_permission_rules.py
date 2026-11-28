"""UUID-owned permission rules and the revision for editable snapshots."""
from alembic import op
import sqlalchemy as sa

revision = "f2a7c840bd13"
down_revision = "d7b3e26c2410"
branch_labels = None
depends_on = None


def upgrade(name=""):
    if name:
        return
    op.create_table(
        "bot_permission_rule",
        sa.Column("subject", sa.String(36), sa.ForeignKey("bot_subject.id"), primary_key=True),
        sa.Column("rule", sa.String(16), primary_key=True),
        sa.Column("plugin", sa.String(255), primary_key=True),
    )
    op.create_table(
        "bot_permission_level",
        sa.Column("plugin", sa.String(255), primary_key=True),
        sa.Column("handler", sa.String(255), primary_key=True),
        sa.Column("level", sa.Integer(), nullable=False),
    )
    state = op.create_table(
        "bot_permission_state",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("source_digest", sa.String(64)),
    )
    op.bulk_insert(state, [{"id": 1, "revision": 0}])


def downgrade(name=""):
    if name:
        return
    revision = op.get_bind().scalar(sa.text("SELECT revision FROM bot_permission_state WHERE id=1"))
    if revision != 0:
        raise RuntimeError("已有 UUID 权限数据，降级需要恢复升级前的备份")
    for table in ("bot_permission_rule", "bot_permission_level", "bot_permission_state"):
        op.drop_table(table)
