"""add student class

Revision ID: b1e4d6f8a2c3
Revises: a4d9c7e2f1b3
Create Date: 2026-12-17
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b1e4d6f8a2c3"
down_revision: Union[str, Sequence[str], None] = "a4d9c7e2f1b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 可空列：历史学生档案不回填，由前端引导老师补填。
    op.add_column(
        "student",
        sa.Column("class", sa.String(), nullable=True),
    )


def downgrade() -> None:
    # SQLite 删列必须走 batch 重建；render_as_batch 未在 env.py 配置。
    with op.batch_alter_table("student", schema=None) as batch_op:
        batch_op.drop_column("class")
