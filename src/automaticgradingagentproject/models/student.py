from sqlalchemy import Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.sql import func

from automaticgradingagentproject.core.database import Base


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
    created_at = Column(DateTime, server_default=func.now())
