"""add is_placeholder to source_code

Revision ID: f1a2b3c4d5e6
Revises: b1e4d6f8a2c3
Create Date: 2027-01-01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, Sequence[str], None] = "b1e4d6f8a2c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite 原生支持 ADD COLUMN，server_default=0 会回填历史行为 False。
    op.add_column(
        "source_code",
        sa.Column(
            "is_placeholder",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )

    # 回填历史占位行：关联过 missing_source 导入问题的 code 行标记为 True。
    # 0 字节文件不作为判据——学生真交空文件应判正常，只有系统当时记录为
    # missing_source 的行才是"系统生成的占位"。
    op.execute(
        """
        UPDATE source_code
        SET is_placeholder = 1
        WHERE id IN (
            SELECT DISTINCT llm_comment.code_id
            FROM llm_comment
            JOIN import_issue
              ON import_issue.student_id = llm_comment.student_id
             AND import_issue.topic_id = llm_comment.topic_id
            WHERE import_issue.reason = 'missing_source'
        )
        """
    )


def downgrade() -> None:
    # SQLite 删列必须走 batch 重建；render_as_batch 未在 env.py 配置。
    with op.batch_alter_table("source_code", schema=None) as batch_op:
        batch_op.drop_column("is_placeholder")
