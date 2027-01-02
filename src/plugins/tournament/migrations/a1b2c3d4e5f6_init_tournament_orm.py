"""init tournament orm

迁移 ID: a1b2c3d4e5f6
父迁移:
创建时间: 2026-12-21 16:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "a1b2c3d4e5f6"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BIND = {"bind_key": "tournament"}


def upgrade(name: str = "") -> None:
    if name:
        return
    op.create_table(
        "tournament_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("visibility_mode", sa.String(length=16), nullable=False),
        sa.Column("allowed_group_ids", sa.JSON(), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("rule_spec", sa.JSON(), nullable=False),
        sa.Column("rule_version", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tournament_events")),
        info=_BIND,
    )
    with op.batch_alter_table("tournament_events", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_tournament_events_slug"), ["slug"], unique=True
        )

    op.create_table(
        "tournament_members",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tournament_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("role_preset", sa.String(length=24), nullable=False),
        sa.Column("permissions", sa.JSON(), nullable=False),
        sa.Column("granted_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tournament_id"],
            ["tournament_events.id"],
            name=op.f("fk_tournament_members_tournament_id_tournament_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tournament_members")),
        sa.UniqueConstraint(
            "tournament_id",
            "user_id",
            name="uq_tournament_members_tournament_user",
        ),
        info=_BIND,
    )
    with op.batch_alter_table("tournament_members", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_tournament_members_tournament_id"),
            ["tournament_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_tournament_members_user_id"), ["user_id"], unique=False
        )

    op.create_table(
        "tournament_teams",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tournament_id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("captain_user_id", sa.String(length=64), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tournament_id"],
            ["tournament_events.id"],
            name=op.f("fk_tournament_teams_tournament_id_tournament_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tournament_teams")),
        sa.UniqueConstraint(
            "tournament_id",
            "code",
            name="uq_tournament_teams_tournament_code",
        ),
        info=_BIND,
    )
    with op.batch_alter_table("tournament_teams", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_tournament_teams_tournament_id"),
            ["tournament_id"],
            unique=False,
        )

    op.create_table(
        "tournament_participants",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tournament_id", sa.Integer(), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=True),
        sa.Column("external_code", sa.String(length=64), nullable=True),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("team_id", sa.Integer(), nullable=True),
        sa.Column("default_track_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["tournament_teams.id"],
            name=op.f("fk_tournament_participants_team_id_tournament_teams"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["tournament_id"],
            ["tournament_events.id"],
            name=op.f("fk_tournament_participants_tournament_id_tournament_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tournament_participants")),
        sa.UniqueConstraint(
            "tournament_id",
            "platform",
            "user_id",
            name="uq_tournament_participants_platform_user",
        ),
        sa.UniqueConstraint(
            "tournament_id",
            "external_code",
            name="uq_tournament_participants_external_code",
        ),
        info=_BIND,
    )
    with op.batch_alter_table("tournament_participants", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_tournament_participants_tournament_id"),
            ["tournament_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_tournament_participants_user_id"),
            ["user_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_tournament_participants_team_id"),
            ["team_id"],
            unique=False,
        )

    op.create_table(
        "tournament_stage_entries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tournament_id", sa.Integer(), nullable=False),
        sa.Column("stage_id", sa.String(length=64), nullable=False),
        sa.Column("participant_id", sa.Integer(), nullable=False),
        sa.Column("track_id", sa.String(length=64), nullable=False),
        sa.Column("selected_games", sa.JSON(), nullable=False),
        sa.Column("selection_locked", sa.Boolean(), nullable=False),
        sa.Column("advancement_status", sa.String(length=24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["participant_id"],
            ["tournament_participants.id"],
            name=op.f("fk_tournament_stage_entries_participant_id_tournament_participants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tournament_id"],
            ["tournament_events.id"],
            name=op.f("fk_tournament_stage_entries_tournament_id_tournament_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tournament_stage_entries")),
        sa.UniqueConstraint(
            "tournament_id",
            "stage_id",
            "participant_id",
            name="uq_tournament_stage_entries_stage_participant",
        ),
        info=_BIND,
    )
    with op.batch_alter_table("tournament_stage_entries", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_tournament_stage_entries_tournament_id"),
            ["tournament_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_tournament_stage_entries_participant_id"),
            ["participant_id"],
            unique=False,
        )

    op.create_table(
        "tournament_score_records",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tournament_id", sa.Integer(), nullable=False),
        sa.Column("stage_id", sa.String(length=64), nullable=False),
        sa.Column("participant_id", sa.Integer(), nullable=False),
        sa.Column("game_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("raw_payload", sa.JSON(), nullable=False),
        sa.Column("computed_components", sa.JSON(), nullable=False),
        sa.Column("total_points", sa.Float(), nullable=False),
        sa.Column("tie_metrics", sa.JSON(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("external_record_id", sa.String(length=128), nullable=True),
        sa.Column("locked_by_override", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("achieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["participant_id"],
            ["tournament_participants.id"],
            name=op.f("fk_tournament_score_records_participant_id_tournament_participants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tournament_id"],
            ["tournament_events.id"],
            name=op.f("fk_tournament_score_records_tournament_id_tournament_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tournament_score_records")),
        sa.UniqueConstraint(
            "tournament_id",
            "stage_id",
            "participant_id",
            "game_id",
            "task_id",
            name="uq_tournament_score_records_task",
        ),
        info=_BIND,
    )
    with op.batch_alter_table("tournament_score_records", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_tournament_score_records_tournament_id"),
            ["tournament_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_tournament_score_records_participant_id"),
            ["participant_id"],
            unique=False,
        )

    op.create_table(
        "tournament_score_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tournament_id", sa.Integer(), nullable=False),
        sa.Column("stage_id", sa.String(length=64), nullable=False),
        sa.Column("participant_id", sa.Integer(), nullable=False),
        sa.Column("game_id", sa.String(length=64), nullable=False),
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=24), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("external_record_id", sa.String(length=128), nullable=True),
        sa.Column("counts_toward_quota", sa.Boolean(), nullable=False),
        sa.Column("before_payload", sa.JSON(), nullable=True),
        sa.Column("after_payload", sa.JSON(), nullable=True),
        sa.Column("computed_snapshot", sa.JSON(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("operator_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["participant_id"],
            ["tournament_participants.id"],
            name=op.f("fk_tournament_score_logs_participant_id_tournament_participants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tournament_id"],
            ["tournament_events.id"],
            name=op.f("fk_tournament_score_logs_tournament_id_tournament_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tournament_score_logs")),
        info=_BIND,
    )
    with op.batch_alter_table("tournament_score_logs", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_tournament_score_logs_tournament_id"),
            ["tournament_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_tournament_score_logs_participant_id"),
            ["participant_id"],
            unique=False,
        )


def downgrade(name: str = "") -> None:
    if name:
        return
    with op.batch_alter_table("tournament_score_logs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tournament_score_logs_participant_id"))
        batch_op.drop_index(batch_op.f("ix_tournament_score_logs_tournament_id"))
    op.drop_table("tournament_score_logs")

    with op.batch_alter_table("tournament_score_records", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tournament_score_records_participant_id"))
        batch_op.drop_index(batch_op.f("ix_tournament_score_records_tournament_id"))
    op.drop_table("tournament_score_records")

    with op.batch_alter_table("tournament_stage_entries", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tournament_stage_entries_participant_id"))
        batch_op.drop_index(batch_op.f("ix_tournament_stage_entries_tournament_id"))
    op.drop_table("tournament_stage_entries")

    with op.batch_alter_table("tournament_participants", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tournament_participants_team_id"))
        batch_op.drop_index(batch_op.f("ix_tournament_participants_user_id"))
        batch_op.drop_index(batch_op.f("ix_tournament_participants_tournament_id"))
    op.drop_table("tournament_participants")

    with op.batch_alter_table("tournament_teams", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tournament_teams_tournament_id"))
    op.drop_table("tournament_teams")

    with op.batch_alter_table("tournament_members", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tournament_members_user_id"))
        batch_op.drop_index(batch_op.f("ix_tournament_members_tournament_id"))
    op.drop_table("tournament_members")

    with op.batch_alter_table("tournament_events", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tournament_events_slug"))
    op.drop_table("tournament_events")
