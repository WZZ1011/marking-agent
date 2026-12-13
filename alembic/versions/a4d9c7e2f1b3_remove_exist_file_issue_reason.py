"""remove exist_file import issue reason

Revision ID: a4d9c7e2f1b3
Revises: e6f2a8c4d1b7
Create Date: 2026-12-13
"""
from typing import Sequence, Union

from alembic import op

revision: str = "a4d9c7e2f1b3"
down_revision: Union[str, Sequence[str], None] = "e6f2a8c4d1b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 重复导入改为覆盖，不再算作导入问题；清掉历史遗留行，
    # 避免枚举校验失败导致问题清单接口报错。
    op.execute("DELETE FROM import_issue WHERE reason = 'exist_file'")


def downgrade() -> None:
    # 数据删除不可逆；回滚只需恢复代码，无需重建数据。
    pass
