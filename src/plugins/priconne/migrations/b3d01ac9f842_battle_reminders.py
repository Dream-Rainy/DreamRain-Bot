"""Persist battle reminder receipts and the version time of each live registration."""
import time

from alembic import op
import sqlalchemy as sa

revision = "b3d01ac9f842"
down_revision = "a64c9f20e7d1"
branch_labels = None
depends_on = None

QUEUE_TABLES = ("priconne_subscribe", "priconne_tree", "priconne_apply")
TABLE = "priconne_battle_reminder"


def upgrade(name=""):
    if name:
        return
    db = op.get_bind()
    db.execute(sa.text("UPDATE bot_subject SET redirect=NULL WHERE 1=0"))
    op.add_column("priconne_battle_profile", sa.Column("last_boss_poll_us", sa.BigInteger(), nullable=False, server_default="0"))
    for table in QUEUE_TABLES:
        op.add_column(table, sa.Column("changed_at_us", sa.BigInteger(), nullable=False, server_default="0"))
    # Reservations had no creation time. A new snapshot can act on them after cutover.
    db.execute(sa.text("UPDATE priconne_subscribe SET changed_at_us=:cutover"), {"cutover": time.time_ns() // 1000})
    for table in ("priconne_tree", "priconne_apply"):
        db.execute(sa.text(f"UPDATE {table} SET changed_at_us=CAST(time AS BIGINT)*1000000"))
    op.create_table(TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("group_uuid", sa.String(36), sa.ForeignKey("bot_subject.id"), nullable=False),
        sa.Column("user_uuid", sa.String(36), sa.ForeignKey("bot_subject.id"), nullable=False),
        sa.Column("period_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("boss", sa.Integer(), nullable=False),
        sa.Column("lap", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("source_updated_us", sa.BigInteger(), nullable=False),
        sa.Column("triggered_us", sa.BigInteger(), nullable=False),
        sa.Column("expires_at", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("retry_at", sa.BigInteger(), nullable=False),
        sa.Column("sender", sa.String(96)),
        sa.Column("attempted_at", sa.BigInteger()),
        sa.Column("message_id", sa.Text()))
    for key in ("group_uuid", "user_uuid"):
        op.create_index(f"ix_{TABLE}_{key}", TABLE, [key])
    op.create_index(f"ix_{TABLE}_due", TABLE, ["state", "retry_at"])


def downgrade(name=""):
    if name:
        return
    if op.get_bind().scalar(sa.text(f"SELECT COUNT(*) FROM {TABLE} WHERE state IN ('pending','uncertain')")):
        raise RuntimeError("仍有待发或需核对回执的会战提醒，请核对后再降级。")
    op.drop_table(TABLE)
    with op.batch_alter_table("priconne_battle_profile") as batch:
        batch.drop_column("last_boss_poll_us")
    for table in QUEUE_TABLES:
        with op.batch_alter_table(table) as batch:
            batch.drop_column("changed_at_us")
