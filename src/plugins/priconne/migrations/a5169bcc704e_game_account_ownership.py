"""Own game credentials and fence monitor recovery and remote write receipts."""
from alembic import op
import sqlalchemy as sa

revision = "a5169bcc704e"
down_revision = "f3c90d7124be"
branch_labels = depends_on = None


def upgrade(name=""):
    if name:
        return
    op.create_table("pcr_game_credential",
        sa.Column("ref", sa.String(36), primary_key=True),
        sa.Column("owner", sa.String(36), sa.ForeignKey("bot_subject.id"), nullable=False),
        sa.Column("uid", sa.String(128), nullable=False), sa.Column("name", sa.String(128), nullable=False),
        sa.Column("preferred", sa.Boolean(), nullable=False), sa.Column("payload", sa.JSON(), nullable=False),
        sa.UniqueConstraint("owner", "uid", name=op.f("uq_pcr_game_credential_owner")))
    op.create_index("ix_pcr_game_credential_owner", "pcr_game_credential", ["owner"])
    op.create_table("pcr_credential_import", sa.Column("number", sa.String(32), primary_key=True))
    op.create_table("pcr_game_monitor",
        sa.Column("room", sa.String(36), sa.ForeignKey("bot_subject.id"), primary_key=True),
        sa.Column("owner", sa.String(36), sa.ForeignKey("bot_subject.id")),
        sa.Column("credential", sa.String(36), sa.ForeignKey("pcr_game_credential.ref")),
        sa.Column("period", sa.Integer()), sa.Column("wanted", sa.Boolean(), nullable=False),
        sa.Column("token", sa.String(36)), sa.Column("deadline", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False), sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("summary", sa.JSON()), sa.Column("sender", sa.String(64)))
    op.create_table("pcr_login_challenge",
        sa.Column("token", sa.String(32), primary_key=True),
        sa.Column("owner", sa.String(36), sa.ForeignKey("bot_subject.id"), nullable=False),
        sa.Column("scope", sa.String(200), nullable=False), sa.Column("attempt", sa.String(36), nullable=False),
        sa.Column("url", sa.Text(), nullable=False), sa.Column("expires", sa.BigInteger(), nullable=False),
        sa.Column("answer", sa.Text()))
    op.create_index("ix_pcr_login_challenge_owner", "pcr_login_challenge", ["owner"])
    op.create_table("pcr_remote_operation",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("actor", sa.String(36), sa.ForeignKey("bot_subject.id"), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False), sa.Column("remote_path", sa.Text(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False), sa.Column("job", sa.String(160)))
    op.create_index("ix_pcr_remote_operation_actor", "pcr_remote_operation", ["actor"])
    op.create_table("pcr_remote_invocation", sa.Column("event", sa.String(64), primary_key=True),
        sa.Column("operation_id", sa.String(36), sa.ForeignKey("pcr_remote_operation.id"), nullable=False))


def downgrade(name=""):
    if name:
        return
    tables = ("pcr_remote_invocation", "pcr_remote_operation", "pcr_login_challenge", "pcr_game_monitor", "pcr_credential_import", "pcr_game_credential")
    db = op.get_bind()
    if any(db.scalar(sa.select(sa.func.count()).select_from(sa.table(table))) for table in tables):
        raise RuntimeError("存在会战凭据、监控或远端回执，请完成备份与对账后再降级。")
    for table in tables:
        op.drop_table(table)
