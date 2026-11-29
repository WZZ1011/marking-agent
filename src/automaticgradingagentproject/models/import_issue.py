from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.sql import func

from automaticgradingagentproject.core.database import Base


class ImportIssue(Base):
    """批量导入的问题清单；同一老师同一专题同一学生/条目只保留一行。"""

    __tablename__ = "import_issue"

    id = Column(Integer, primary_key=True, autoincrement=True)
    teacher_id = Column(
        Integer, ForeignKey("teacher.id"), nullable=False, index=True
    )
    topic_id = Column(Integer, nullable=False, index=True)
    category = Column(String(1), nullable=False)   # A/B/C/D
    reason = Column(String(32), nullable=False)    # ImportIssueReasonEnum 的值
    student_id = Column(String, nullable=True)
    student_name = Column(String, nullable=True)
    source_name = Column(String, nullable=False)   # 条目原始名
    dedupe_key = Column(String, nullable=False)    # 学号 或 file:原始名
    message = Column(Text, nullable=False)         # 给老师看的具体原因，可多行
    first_seen_at = Column(
        DateTime, nullable=False, server_default=func.now()
    )
    last_seen_at = Column(
        DateTime, nullable=False, server_default=func.now()
    )
    resolved_at = Column(DateTime, nullable=True)  # 仅“忽略”使用

    __table_args__ = (
        Index(
            "uq_issue",
            "teacher_id",
            "topic_id",
            "dedupe_key",
            unique=True,
        ),
    )

    @property
    def reason_code(self) -> str:
        """API 字段名；数据库列仍叫 reason（枚举码）。"""
        return self.reason
