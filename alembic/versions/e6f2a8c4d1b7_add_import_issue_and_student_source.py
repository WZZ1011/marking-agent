"""add import issue table and student source

Revision ID: e6f2a8c4d1b7
Revises: d7c1a4b9e2f3
Create Date: 2026-11-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e6f2a8c4d1b7"
down_revision: Union[str, Sequence[str], None] = "d7c1a4b9e2f3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite 原生支持 ADD COLUMN，常量默认值会回填历史学生档案。
    op.add_column(
        "student",
        sa.Column(
            "source",
            sa.String(length=16),
            nullable=False,
            server_default="manual",
        ),
    )

    op.create_table(
        "import_issue",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("teacher_id", sa.Integer(), nullable=False),
        sa.Column("topic_id", sa.Integer(), nullable=False),
        sa.Column("category", sa.String(length=1), nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("student_id", sa.String(), nullable=True),
        sa.Column("student_name", sa.String(), nullable=True),
        sa.Column("source_name", sa.String(), nullable=False),
        sa.Column("dedupe_key", sa.String(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "first_seen_at",
            sa.DateTime(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["teacher_id"], ["teacher.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_import_issue_teacher_id",
        "import_issue",
        ["teacher_id"],
        unique=False,
    )
    op.create_index(
        "ix_import_issue_topic_id",
        "import_issue",
        ["topic_id"],
        unique=False,
    )
    op.create_index(
        "uq_issue",
        "import_issue",
        ["teacher_id", "topic_id", "dedupe_key"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_issue", table_name="import_issue")
    op.drop_index("ix_import_issue_topic_id", table_name="import_issue")
    op.drop_index("ix_import_issue_teacher_id", table_name="import_issue")
    op.drop_table("import_issue")
    # SQLite 删列必须走 batch 重建；render_as_batch 未在 env.py 配置。
    with op.batch_alter_table("student", schema=None) as batch_op:
        batch_op.drop_column("source")
