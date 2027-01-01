from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.sql import func

from automaticgradingagentproject.core.database import Base
from automaticgradingagentproject.core.score.rule_types import SYSTEM_RULE_NAMES

# 数据库只允许系统定义的规则名：顶层评分类型 + AstRuleEnum 的名称/值。
# AST 模块仍通过 Rule.name 读取规则，因此 AST 行必须继续允许写入。
_RULE_NAME_CHECK_SQL = "name IN ({})".format(
    ", ".join(f"'{name}'" for name in sorted(SYSTEM_RULE_NAMES))
)


class Document(Base):
    __tablename__ = 'document'        

    id = Column(Integer, primary_key=True, autoincrement=True)
    word_doc = Column(Text,nullable=False)
    file_name = Column(String(255), nullable=True)  # 上传时的原始文件名；历史行为 NULL
    content_hash = Column(String(64), unique=True, nullable=False)  # 去重靠 hash
    student_id = Column(String, index=True,nullable=False)
    topic_id = Column(Integer,index=True,nullable=False)
    created_at = Column(DateTime, server_default=func.now())
    __table_args__ = (
        Index('idx_document_student_topic', 'student_id', 'topic_id'),
    )

class Code(Base):
    __tablename__ = 'source_code'        

    id = Column(Integer, primary_key=True, autoincrement=True)
    source_code = Column(Text,nullable=False)
    file_name = Column(String(255), nullable=True)  # 上传时的原始文件名；历史行为 NULL
    content_hash = Column(String(64), unique=True, nullable=False)  # 去重靠 hash
    student_id = Column(String, index=True, nullable=False)
    topic_id =Column(Integer,index=True,nullable=False)
    # 占位源码行：批量导入时学生未交 .c/.cpp，系统生成空文件占位。
    # True 表示该生未提交真实源码，批阅时按"未提交源码"处理。
    is_placeholder = Column(
        Boolean, nullable=False, server_default="0", default=False
    )
    created_at = Column(DateTime, server_default=func.now())
    __table_args__ = (
        Index('idx_code_student_topic', 'student_id', 'topic_id'),
    )

class Topic(Base):
    __tablename__ = 'topic'        

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, unique=True,nullable=False) 
    description = Column(Text, nullable=True)
    total_score = Column(Integer,nullable=False,default=0, server_default='0')
    created_at = Column(DateTime, server_default=func.now())

class Rule(Base):
    __tablename__ = 'rule'

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String,nullable=False)
    description = Column(Text, nullable=True)
    weight = Column(Integer,nullable=False)
    topic_id = Column(Integer,index=True,nullable=False)
    created_at = Column(DateTime, server_default=func.now())
    __table_args__ = (
        UniqueConstraint("topic_id", "name", name="uq_rule_topic_name"),
        CheckConstraint(
            "weight >= 0 AND weight <= 100",
            name="ck_rule_weight_range",
        ),
        CheckConstraint(_RULE_NAME_CHECK_SQL, name="ck_rule_name_allowed"),
    )


class LLMComment(Base):
    __tablename__= 'llm_comment'

    id=Column(Integer,primary_key=True,autoincrement=True)
    student_name=Column(String,nullable=False)
    student_id=Column(String,nullable=False)
    document_id=Column(Integer,nullable=False)
    code_id=Column(Integer,nullable=False)
    topic_id=Column(Integer,nullable=False)
    comment=Column(String,nullable=False)
    # 最近一次一键批阅的失败原因；comment 保持空以便下次重试。
    error_message=Column(Text,nullable=True)
    # 当前生效分数（AI 或老师修改后）；NULL 表示历史数据/尚未批阅。
    score=Column(Float,nullable=True)
    # 最后一次成功 AI 批阅的快照，供老师改完后回退。
    ai_score=Column(Float,nullable=True)
    ai_comment=Column(Text,nullable=True)

    @property
    def llm_comment(self) -> str:
        """API 响应字段名；数据库列仍为 comment。"""
        return self.comment


