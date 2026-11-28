"""Move active battle registrations from OneBot numbers to bot subjects."""
from uuid import uuid4

from alembic import op
import sqlalchemy as sa

revision = "a64c9f20e7d1"
down_revision = "f2a7c840bd13"
branch_labels = None
depends_on = None

# These identifiers are the schema at the preceding revision.
FIELDS = {"priconne_sl": (), "priconne_subscribe": ("boss", "lap", "text"),
          "priconne_tree": ("boss", "time", "text"), "priconne_apply": ("boss", "time", "text")}
OWNERS = (("group", "group_id", "group_uuid"), ("user", "uid", "user_uuid"))


def _prepare_aliases(db, kind, legacy):
    numbers = db.execute(sa.text(" UNION ".join(f"SELECT {legacy} FROM {table}" for table in FIELDS))).scalars()
    for number in list(numbers):
        if not isinstance(number, int) or number <= 0:
            raise ValueError(f"现场登记的旧 {kind} 号码无效：{number}")
        key = {"kind": kind, "external": str(number)}
        clause = "kind=:kind AND provider='onebot' AND scope='' AND external=:external"
        owner = db.scalar(sa.text(f"SELECT subject FROM bot_provider_alias WHERE {clause}"), key)
        if owner is None:
            key["owner"] = str(uuid4())
            db.execute(sa.text("INSERT INTO bot_subject(id,kind) VALUES (:owner,:kind)"), key)
            db.execute(sa.text("INSERT INTO bot_provider_alias(kind,provider,scope,external,subject) "
                               "VALUES (:kind,'onebot','',:external,:owner)"), key)
            continue
        visited = set()
        current = owner
        while current not in visited:
            visited.add(current)
            row = db.execute(sa.text("SELECT kind,redirect FROM bot_subject WHERE id=:id"), {"id": current}).first()
            if row is None or row.kind != kind:
                raise ValueError(f"旧 {kind} 号码 {number} 的主体不存在或类型不符")
            if row.redirect is None:
                break
            current = row.redirect
        else:
            raise ValueError(f"旧 {kind} 号码 {number} 的主体重定向有环")
        if current != owner:
            db.execute(sa.text(f"UPDATE bot_provider_alias SET subject=:owner WHERE {clause}"), {**key, "owner": current})


def _fold_duplicates(db, table, fields):
    if not fields:
        duplicates = db.execute(sa.text(f"SELECT MIN(id),MAX(last_sl) FROM {table} "
                                        "GROUP BY group_uuid,user_uuid HAVING COUNT(*)>1")).all()
        for keep, day in duplicates:
            db.execute(sa.text(f"UPDATE {table} SET last_sl=:day WHERE id=:id"), {"day": day, "id": keep})
    keys = ", ".join(("group_uuid", "user_uuid", *fields))
    db.execute(sa.text(f"DELETE FROM {table} WHERE id NOT IN (SELECT MIN(id) FROM {table} GROUP BY {keys})"))


def upgrade(name=""):
    if name:
        return
    db = op.get_bind()
    # Start a real SQLite write transaction before issuing DDL, even for empty legacy tables.
    db.execute(sa.text("UPDATE bot_subject SET redirect=NULL WHERE 1=0"))
    for kind, legacy, _ in OWNERS:
        _prepare_aliases(db, kind, legacy)
    for table, fields in FIELDS.items():
        for kind, legacy, owner in OWNERS:
            op.add_column(table, sa.Column(owner, sa.String(36)))
            db.execute(sa.text(f"UPDATE {table} SET {owner}=(SELECT subject FROM bot_provider_alias "
                               f"WHERE kind=:kind AND provider='onebot' AND scope='' AND external=CAST({table}.{legacy} AS VARCHAR))"),
                       {"kind": kind})
        if db.dialect.name == "postgresql":
            # Restored rows can have explicit IDs above the sequence, including duplicates about to be folded.
            db.execute(sa.text(f"SELECT setval(seq, highest) FROM (SELECT MAX(id) AS highest, "
                               f"pg_get_serial_sequence(:table, 'id')::regclass AS seq FROM {table}) ids "
                               "WHERE highest > COALESCE(pg_sequence_last_value(seq), 0)"), {"table": table})
        _fold_duplicates(db, table, fields)
        with op.batch_alter_table(table) as batch:
            batch.drop_index(f"ix_{table}_group_id")
            for _, legacy, owner in OWNERS:
                batch.alter_column(owner, existing_type=sa.String(36), nullable=False)
                batch.create_foreign_key(f"fk_{table}_{owner}_bot_subject", "bot_subject", [owner], ["id"])
                batch.create_index(f"ix_{table}_{owner}", [owner])
                batch.drop_column(legacy)
            if table == "priconne_sl":
                batch.create_unique_constraint("uq_priconne_sl_group_uuid", ["group_uuid", "user_uuid"])


def downgrade(name=""):
    if name:
        return
    db = op.get_bind()
    db.execute(sa.text("UPDATE bot_subject SET redirect=NULL WHERE 1=0"))
    for table in FIELDS:
        for kind, _, owner in OWNERS:
            numbers = db.execute(sa.text(f"SELECT DISTINCT a.external FROM {table} q LEFT JOIN bot_provider_alias a "
                                         f"ON a.subject=q.{owner} AND a.kind=:kind AND a.provider='onebot' AND a.scope=''"),
                                 {"kind": kind}).scalars()
            for value in numbers:
                if value is None or not value.isascii() or not value.isdecimal() or not 0 < int(value) < 2**63 or str(int(value)) != value:
                    raise RuntimeError("现场登记缺少可还原的 OneBot 号码，降级请恢复备份")
    for table in FIELDS:
        for kind, legacy, owner in OWNERS:
            op.add_column(table, sa.Column(legacy, sa.BigInteger()))
            db.execute(sa.text(f"UPDATE {table} SET {legacy}=(SELECT CAST(external AS BIGINT) FROM bot_provider_alias "
                               f"WHERE kind=:kind AND provider='onebot' AND scope='' AND subject={table}.{owner})"),
                       {"kind": kind})
        with op.batch_alter_table(table) as batch:
            if table == "priconne_sl":
                batch.drop_constraint("uq_priconne_sl_group_uuid", type_="unique")
            for _, legacy, owner in OWNERS:
                batch.drop_constraint(f"fk_{table}_{owner}_bot_subject", type_="foreignkey")
                batch.drop_index(f"ix_{table}_{owner}")
                batch.drop_column(owner)
                batch.alter_column(legacy, existing_type=sa.BigInteger(), nullable=False)
            batch.create_index(f"ix_{table}_group_id", ["group_id"])
