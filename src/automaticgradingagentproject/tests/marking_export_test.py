from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from automaticgradingagentproject.core.database import Base
from automaticgradingagentproject.core.exception import TopicNotFound
from automaticgradingagentproject.core.xlsx import HEADERS
from automaticgradingagentproject.models.marking import Code, Document, LLMComment
from automaticgradingagentproject.services import marking_service


def _engine():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine


def _add_submission(db: Session, topic_id: int, idx: int, *,
                    student_id: str | None = None,
                    student_name: str | None = None,
                    **comment_fields) -> None:
    sid = student_id or f"s{idx}"
    db.add(Document(
        id=idx, word_doc=f"doc{idx}.docx", content_hash=f"doc-hash-{idx}",
        student_id=sid, topic_id=topic_id,
    ))
    db.add(Code(
        id=idx, source_code=f"code{idx}.cpp", content_hash=f"code-hash-{idx}",
        student_id=sid, topic_id=topic_id,
    ))
    db.add(LLMComment(
        id=idx, student_name=student_name or f"学生{idx}", student_id=sid,
        document_id=idx, code_id=idx, topic_id=topic_id,
        **{"comment": "", **comment_fields},
    ))


def _sheet(content: bytes):
    return load_workbook(BytesIO(content)).active


def test_export_rows_and_status():
    engine = _engine()
    with Session(engine) as db:
        topic = marking_service.insert_topic(db, "topic1", "d", 100)
        _add_submission(
            db, topic.id, 1, student_id="s001", student_name="张三",
            comment="评语A", score=88.5,
        )
        _add_submission(
            db, topic.id, 2, student_id="s002", student_name="李四"
        )
        _add_submission(
            db, topic.id, 3, student_id="s003", student_name="王五",
            error_message="LLM 超时",
        )
        # 关联作业已被删除的孤儿行不导出
        db.add(LLMComment(
            id=4, student_name="孤儿", student_id="s004", document_id=999,
            code_id=999, topic_id=topic.id, comment="不应出现",
        ))
        db.commit()

        ws = _sheet(marking_service.export_marking_results(db, topic.id))

    assert ws.max_row == 4
    assert tuple(cell.value for cell in ws[1]) == HEADERS
    assert ws.freeze_panes == "A2"

    # 按学号排序；同一学生多行时按 id
    assert [ws.cell(2, 2).value, ws.cell(3, 2).value, ws.cell(4, 2).value] == [
        "s001", "s002", "s003",
    ]
    assert ws.cell(2, 1).value == "张三"
    assert ws.cell(2, 3).value == "topic1"
    assert ws.cell(2, 4).value == 88.5
    assert ws.cell(2, 5).value == "评语A"
    assert ws.cell(2, 6).value == "已批阅"

    # 待批阅：分数与评阅结果留空，状态为待批阅
    assert ws.cell(3, 4).value is None
    assert not ws.cell(3, 5).value
    assert ws.cell(3, 6).value == "待批阅"

    # 批阅失败：comment 仍为空但记录了失败原因
    assert ws.cell(4, 4).value is None
    assert ws.cell(4, 6).value == "批阅失败"


def test_export_topic_not_found():
    engine = _engine()
    with Session(engine) as db:
        with pytest.raises(TopicNotFound):
            marking_service.export_marking_results(db, 404)


def test_export_empty_topic():
    engine = _engine()
    with Session(engine) as db:
        topic = marking_service.insert_topic(db, "topic1", "d", 100)

        ws = _sheet(marking_service.export_marking_results(db, topic.id))

    assert ws.max_row == 1
    assert ws.max_column == len(HEADERS)
