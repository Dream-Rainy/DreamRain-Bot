"""Bot-owned UUID subjects and UUID ownership for clan battle reports."""

from uuid import uuid4

from alembic import op
import sqlalchemy as sa

revision = "d7b3e26c2410"
down_revision = "c5e8b2d4a901"
branch_labels = None
depends_on = None


def upgrade(name=""):
    if name:
        return
    op.create_table(
        "bot_subject",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("redirect", sa.String(36), sa.ForeignKey("bot_subject.id")),
    )
    op.create_table(
        "bot_provider_alias",
        sa.Column("kind", sa.String(8), primary_key=True),
        sa.Column("provider", sa.String(48), primary_key=True),
        sa.Column("scope", sa.String(180), primary_key=True),
        sa.Column("external", sa.String(128), primary_key=True),
        sa.Column("subject", sa.String(36), sa.ForeignKey("bot_subject.id"), nullable=False),
        sa.UniqueConstraint("subject", "provider", "scope", name=op.f("uq_bot_provider_alias_subject")),
    )
    op.create_index("ix_bot_provider_alias_subject", "bot_provider_alias", ["subject"])
    op.create_table(
        "priconne_battle_profile",
        sa.Column("owner", sa.String(36), sa.ForeignKey("bot_subject.id"), primary_key=True),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("imported_number", sa.String(32)),
        sa.UniqueConstraint("imported_number", name=op.f("uq_priconne_battle_profile_imported_number")),
    )
    op.create_table(
        "priconne_battle_member",
        sa.Column("group_uuid", sa.String(36), sa.ForeignKey("bot_subject.id"), primary_key=True),
        sa.Column("user_uuid", sa.String(36), sa.ForeignKey("bot_subject.id"), primary_key=True),
        sa.Column("game_uid", sa.String(32), nullable=False),
        sa.UniqueConstraint("group_uuid", "game_uid", name=op.f("uq_priconne_battle_member_group_uuid")),
    )
    with op.batch_alter_table("priconne_record") as batch:
        batch.alter_column(
            "group_id",
            existing_type=sa.BigInteger(),
            type_=sa.String(36),
            existing_nullable=False,
            postgresql_using="group_id::varchar(36)",
        )
    db = op.get_bind()
    groups = db.execute(sa.text("SELECT DISTINCT group_id FROM priconne_record")).scalars().all()
    for number in groups:
        uid = str(uuid4())
        db.execute(sa.text("INSERT INTO bot_subject(id,kind) VALUES (:uid,'group')"), {"uid": uid})
        params = {"group_number": str(number), "uid": uid}
        db.execute(
            sa.text(
                "INSERT INTO bot_provider_alias(kind,provider,scope,external,subject) "
                "VALUES ('group','onebot','',:group_number,:uid)"
            ),
            params,
        )
        db.execute(sa.text("UPDATE priconne_record SET group_id=:uid WHERE group_id=:group_number"), params)


def downgrade(name=""):
    if name:
        return
    db = op.get_bind()
    # A numeric schema cannot represent native subjects, redirects or imported mutable registrations.
    for query in (
        "SELECT 1 FROM bot_subject WHERE kind!='group' OR redirect IS NOT NULL",
        "SELECT 1 FROM bot_provider_alias WHERE provider!='onebot' OR scope!=''",
        "SELECT 1 FROM priconne_battle_profile",
        "SELECT 1 FROM priconne_battle_member",
        "SELECT 1 FROM priconne_record r WHERE NOT EXISTS "
        "(SELECT 1 FROM bot_provider_alias a WHERE a.subject=r.group_id)",
    ):
        if db.execute(sa.text(query + " LIMIT 1")).first():
            raise RuntimeError("已有 UUID 业务数据，降级需要恢复升级前的备份")
    db.execute(
        sa.text(
            "UPDATE priconne_record SET group_id=(SELECT a.external FROM bot_provider_alias a "
            "WHERE a.subject=priconne_record.group_id)"
        )
    )
    with op.batch_alter_table("priconne_record") as batch:
        batch.alter_column(
            "group_id",
            existing_type=sa.String(36),
            type_=sa.BigInteger(),
            existing_nullable=False,
            postgresql_using="group_id::bigint",
        )
    for table in ("priconne_battle_member", "priconne_battle_profile", "bot_provider_alias", "bot_subject"):
        op.drop_table(table)
