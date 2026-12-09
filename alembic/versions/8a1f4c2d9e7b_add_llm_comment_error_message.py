"""add llm_comment error_message

Revision ID: 8a1f4c2d9e7b
Revises: ed6755b0c5b4
Create Date: 2026-11-22 16:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8a1f4c2d9e7b'
down_revision: Union[str, Sequence[str], None] = 'ed6755b0c5b4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 失败原因独立成列；comment 仍用空字符串表示待批，保证可重试。
    op.add_column("llm_comment", sa.Column("error_message", sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("llm_comment", schema=None) as batch_op:
        batch_op.drop_column("error_message")
