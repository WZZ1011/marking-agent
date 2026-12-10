"""backfill ai_score from historical ai_comment

Revision ID: c3f5d8e1a7b2
Revises: b7e4c1a9d2f6
Create Date: 2026-11-24 12:00:00.000000

"""
from typing import Sequence, Union

import re
import unicodedata

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c3f5d8e1a7b2'
down_revision: Union[str, Sequence[str], None] = 'b7e4c1a9d2f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_FINAL_SCORE_PATTERNS = (
    re.compile(r"最终得分\s*(?:为|是)?\s*[:：]?\s*(\d+(?:\.\d+)?)"),
    re.compile(r"总得分\s*(?:为|是)?\s*[:：]?\s*(\d+(?:\.\d+)?)"),
    re.compile(r"(?:^|[\s，,。；;])得分\s*(?:为|是)?\s*[:：]?\s*(\d+(?:\.\d+)?)"),
)


def _parse_final_score(text: str | None) -> float | None:
    """迁移脚本自带解析，避免依赖会被后续修改的应用代码。"""
    if not text:
        return None

    normalized = unicodedata.normalize("NFKC", text).replace(" ", " ")
    for pattern in _FINAL_SCORE_PATTERNS:
        matched = pattern.search(normalized)
        if matched is None:
            continue
        try:
            return float(matched.group(1))
        except ValueError:
            continue
    return None


def upgrade() -> None:
    """Upgrade schema."""
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, ai_comment FROM llm_comment "
            "WHERE ai_score IS NULL AND ai_comment IS NOT NULL AND ai_comment <> ''"
        )
    ).mappings().all()

    for row in rows:
        score = _parse_final_score(row["ai_comment"])
        if score is None:
            continue
        bind.execute(
            sa.text(
                "UPDATE llm_comment SET ai_score = :score "
                "WHERE id = :id AND ai_score IS NULL"
            ),
            {"score": score, "id": row["id"]},
        )


def downgrade() -> None:
    """Downgrade schema."""
    # 数据回填无法区分迁移写入与真实 AI 快照，回退时保留现状。
    pass
