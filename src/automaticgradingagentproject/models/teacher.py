from sqlalchemy import Column, DateTime, Integer, String
from sqlalchemy.sql import func

from automaticgradingagentproject.core.database import Base


class Teacher(Base):
    """注册登录账号；只表示老师。"""

    __tablename__ = "teacher"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, unique=True, nullable=False)
    password_hash = Column(String, nullable=False)
    created_at = Column(DateTime, server_default=func.now())
