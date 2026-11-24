"""add marking score and ai snapshot

Revision ID: b7e4c1a9d2f6
Revises: 8a1f4c2d9e7b
Create Date: 2026-11-24 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7e4c1a9d2f6'
down_revision: Union[str, Sequence[str], None] = '8a1f4c2d9e7b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # SQLite 原生支持 ADD COLUMN，不需要 batch 重建表。
    op.add_column("llm_comment", sa.Column("score", sa.Float(), nullable=True))
    op.add_column("llm_comment", sa.Column("ai_score", sa.Float(), nullable=True))
    op.add_column("llm_comment", sa.Column("ai_comment", sa.Text(), nullable=True))

    # 改动前没有老师编辑，非空评语都是 AI 产出，可直接作为快照。
    # 旧分数只存在于评语文本中，按需求不做解析，保持 NULL 等待重批。
    op.execute(
        "UPDATE llm_comment SET ai_comment = comment WHERE comment <> ''"
    )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("llm_comment", schema=None) as batch_op:
        batch_op.drop_column("ai_comment")
        batch_op.drop_column("ai_score")
        batch_op.drop_column("score")
