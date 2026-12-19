"""자동 실행(`doe_auto_runs`)과 스터디의 출처(`doe_studies.source_meta`)(ADR 0016 의 5 · 6 · 10).

자동 실행은 엔진의 `auto_submit` 하나와 그것이 만든 스터디 하나다 — 스터디와 같은 트랜잭션에
들어가고, 워커의 살림살이가 내보내기 상태(`waiting` → `exported` · `failed` · `cancelled`)를
옮긴다. `source_meta` 는 사람이 만든 스터디에서 비어 있다.

Revision ID: 0043_auto_runs
Revises: 0042_auto_profiles
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0043_auto_runs"
down_revision: Union[str, Sequence[str], None] = "0042_auto_profiles"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "doe_auto_runs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("study_id", sa.UUID(), nullable=False),
        sa.Column("service_id", sa.UUID(), nullable=True),
        sa.Column("idem_key", sa.String(length=64), nullable=False),
        sa.Column("subject", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("profile_id", sa.UUID(), nullable=True),
        sa.Column("profile_slug", sa.String(length=64), nullable=False),
        sa.Column("profile_version", sa.Integer(), nullable=False),
        sa.Column("work_id", sa.UUID(), nullable=True),
        sa.Column("work_version", sa.Integer(), nullable=False),
        sa.Column(
            "inputs",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
        sa.Column(
            "export_state", sa.String(length=20), server_default="waiting", nullable=False
        ),
        sa.Column("export_error", sa.Text(), server_default="", nullable=False),
        sa.Column("export_tries", sa.Integer(), server_default="0", nullable=False),
        sa.Column("export_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exported_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["auto_profiles.id"],
            name=op.f("fk_doe_auto_runs_profile_id_auto_profiles"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["service_id"],
            ["users.id"],
            name=op.f("fk_doe_auto_runs_service_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["study_id"],
            ["doe_studies.id"],
            name=op.f("fk_doe_auto_runs_study_id_doe_studies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["work_id"],
            ["works.id"],
            name=op.f("fk_doe_auto_runs_work_id_works"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_doe_auto_runs")),
        sa.UniqueConstraint("study_id", name=op.f("uq_doe_auto_runs_study_id")),
    )
    op.create_index(
        "ix_doe_auto_runs_waiting",
        "doe_auto_runs",
        ["created_at"],
        unique=False,
        postgresql_where=sa.text("export_state = 'waiting'"),
    )
    op.add_column(
        "doe_studies",
        sa.Column(
            "source_meta",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("doe_studies", "source_meta")
    op.drop_index(
        "ix_doe_auto_runs_waiting",
        table_name="doe_auto_runs",
        postgresql_where=sa.text("export_state = 'waiting'"),
    )
    op.drop_table("doe_auto_runs")
