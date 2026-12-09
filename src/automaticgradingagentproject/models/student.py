from sqlalchemy import Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.sql import func

from automaticgradingagentproject.core.database import Base
from automaticgradingagentproject.core.enums.student_source_enum import (
    StudentSourceEnum,
)


class Student(Base):
    """学生档案；不登录，由老师在上传或批量导入时建立。"""

    __tablename__ = "student"

    id = Column(Integer, primary_key=True, autoincrement=True)
    student_id = Column(String, unique=True, nullable=False)  # 学号，全局唯一
    name = Column(String, nullable=False)
    # 迁移安全允许 NULL；service 新建学生时一律写入当前老师。
    teacher_id = Column(
        Integer, ForeignKey("teacher.id"), index=True, nullable=True
    )
    # batch：批量导入按包名建档（系统权威）；manual：老师单独上传手填。
    source = Column(
        String(16),
        nullable=False,
        default=StudentSourceEnum.MANUAL.value,
        server_default=StudentSourceEnum.MANUAL.value,
    )
    created_at = Column(DateTime, server_default=func.now())
