from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

import pytest

from automaticgradingagentproject.core.database import Base
from automaticgradingagentproject.core.enums.rule_type_enum import RuleTypeEnum
from automaticgradingagentproject.core.exception import MarkingResultNotFound
from automaticgradingagentproject.core.score import parse_final_score
from automaticgradingagentproject.models.marking import (
    Code,
    Document,
    LLMComment,
    Rule,
    Topic,
)
from automaticgradingagentproject.models.student import Student
from automaticgradingagentproject.models.teacher import Teacher
from automaticgradingagentproject.services import agent_service, marking_service

WEIGHTS = {
    RuleTypeEnum.FORMAT_ERROR.value: 10,
    RuleTypeEnum.CHAPTER_MISSING.value: 10,
    RuleTypeEnum.AST_ERROR.value: 25,
    RuleTypeEnum.RUNNING_NO_RESULT.value: 20,
    RuleTypeEnum.RUNNING_RESULT_ERROR.value: 25,
    RuleTypeEnum.MEANING_ANALYSIS.value: 10,
}


def _engine():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine


def _topic_with_weights(db: Session, name: str = "topic1") -> Topic:
    topic = marking_service.insert_topic(db, name, "d", 100)
    for rule in db.scalars(select(Rule).where(Rule.topic_id == topic.id)).all():
        rule.weight = WEIGHTS.get(rule.name, 0)
    db.commit()
    return topic


def _add_submission(db: Session, topic_id: int, idx: int,
                    student_id: str = "s1", **comment_fields) -> LLMComment:
    db.add(Document(
        id=idx, word_doc=f"doc{idx}.docx", content_hash=f"doc-hash-{idx}",
        student_id=student_id, topic_id=topic_id,
    ))
    db.add(Code(
        id=idx, source_code=f"code{idx}.cpp", content_hash=f"code-hash-{idx}",
        student_id=student_id, topic_id=topic_id,
    ))
    comment = LLMComment(
        id=idx, student_name=f"学生{idx}", student_id=student_id,
        document_id=idx, code_id=idx, topic_id=topic_id,
        **{"comment": "", **comment_fields},
    )
    db.add(comment)
    db.commit()
    return comment


class _FakeGraph:
    def __init__(self, comment="新评语", score=88, error=None):
        self.comment = comment
        self.score = score
        self.error = error
        self.calls = 0
        self.states = []

    async def ainvoke(self, state):
        self.calls += 1
        self.states.append(state)
        if self.error is not None:
            raise self.error
        return {"llm_comment": self.comment, "output": {"score": self.score}}


# ---------- 全量回滚重批 ----------

@pytest.mark.asyncio
async def test_marking_batch_force_reruns_all_rows(monkeypatch):
    engine = _engine()
    fake = _FakeGraph(comment="重批评语", score=88)
    monkeypatch.setattr(agent_service, "graph", fake)
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db)
            _add_submission(
                db, topic.id, 1, "s1", comment="老师改过", score=42,
                ai_comment="旧AI", ai_score=50,
            )
            _add_submission(
                db, topic.id, 2, "s2", comment="旧评语", score=60,
                ai_comment="旧AI2", ai_score=60,
            )

            result = await agent_service.marking_batch(db, topic.id, force=True)

            assert result == {"ok": "批阅完成", "error_count": 0}
            assert fake.calls == 2
            db.expire_all()
            for idx in (1, 2):
                row = db.get(LLMComment, idx)
                assert row.comment == "重批评语"
                assert row.score == 88
                assert row.ai_comment == "重批评语"
                assert row.ai_score == 88
                assert row.error_message is None
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_marking_batch_force_failure_preserves_ai_snapshot(monkeypatch):
    engine = _engine()
    fake = _FakeGraph(error=RuntimeError("环境坏了"))
    monkeypatch.setattr(agent_service, "graph", fake)
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db)
            _add_submission(
                db, topic.id, 1, "s1", comment="老师评语", score=70,
                ai_comment="AI快照", ai_score=90,
            )

            result = await agent_service.marking_batch(db, topic.id, force=True)

            assert result == {"ok": "批阅完成", "error_count": 1}
            db.expire_all()
            row = db.get(LLMComment, 1)
            assert row.comment == ""
            assert row.score is None
            assert row.ai_comment == "AI快照"
            assert row.ai_score == 90
            assert "环境坏了" in row.error_message
    finally:
        engine.dispose()


# ---------- 单条重试 ----------

@pytest.mark.asyncio
async def test_marking_single_success(monkeypatch):
    engine = _engine()
    fake = _FakeGraph(comment="单条新评语", score=77)
    monkeypatch.setattr(agent_service, "graph", fake)
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db)
            _add_submission(
                db, topic.id, 1, "s1", comment="旧评语", score=50,
                ai_comment="旧AI", ai_score=50, error_message="旧错误",
            )

            result = await agent_service.marking_single(db, 1)

            assert result["ok"] == "批阅完成"
            assert result["error_count"] == 0
            assert result["score"] == 77
            assert result["llm_comment"] == "单条新评语"
            assert fake.calls == 1
            # 路径必须在 commit 让 ORM 属性过期之前复制进 basic。
            assert fake.states[0]["basic"]["doc_path"] == "doc1.docx"
            assert fake.states[0]["basic"]["code_path"] == "code1.cpp"
            db.expire_all()
            row = db.get(LLMComment, 1)
            assert row.comment == "单条新评语"
            assert row.score == 77
            assert row.ai_comment == "单条新评语"
            assert row.ai_score == 77
            assert row.error_message is None
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_marking_single_failure_leaves_pending_and_keeps_ai(monkeypatch):
    engine = _engine()
    fake = _FakeGraph(error=RuntimeError("LLM 超时"))
    monkeypatch.setattr(agent_service, "graph", fake)
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db)
            _add_submission(
                db, topic.id, 1, "s1", comment="旧评语", score=50,
                ai_comment="AI快照", ai_score=80,
            )

            result = await agent_service.marking_single(db, 1)

            assert result["ok"] == "批阅失败"
            assert result["error_count"] == 1
            assert result["score"] is None
            assert result["llm_comment"] == ""
            db.expire_all()
            row = db.get(LLMComment, 1)
            assert row.comment == ""
            assert row.score is None
            assert row.ai_comment == "AI快照"
            assert row.ai_score == 80
            assert "LLM 超时" in row.error_message
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_marking_single_missing_id_raises():
    engine = _engine()
    try:
        with Session(engine) as db:
            with pytest.raises(MarkingResultNotFound):
                await agent_service.marking_single(db, 999)
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_marking_single_orphan_association_raises():
    engine = _engine()
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db)
            db.add(LLMComment(
                id=1, student_name="学生", student_id="s1",
                document_id=999, code_id=999, topic_id=topic.id,
                comment="旧评语",
            ))
            db.commit()

            with pytest.raises(ValueError):
                await agent_service.marking_single(db, 1)
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_marking_single_invalid_config_does_not_reset(monkeypatch):
    engine = _engine()
    fake = _FakeGraph()
    monkeypatch.setattr(agent_service, "graph", fake)
    try:
        with Session(engine) as db:
            # 权重全为 0 的专题无法通过 get_teacher_config 校验。
            topic = marking_service.insert_topic(db, "topic1", "d", 100)
            _add_submission(
                db, topic.id, 1, "s1", comment="旧评语", score=60,
                ai_comment="AI快照", ai_score=60,
            )

            with pytest.raises(ValueError):
                await agent_service.marking_single(db, 1)

            db.expire_all()
            row = db.get(LLMComment, 1)
            assert row.comment == "旧评语"
            assert row.score == 60
            assert fake.calls == 0
    finally:
        engine.dispose()


# ---------- 老师编辑分数/评语 ----------

def test_update_marking_result_score_only_keeps_comment_and_ai():
    engine = _engine()
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db)
            _add_submission(
                db, topic.id, 1, "s1", comment="AI评语", score=80,
                ai_comment="AI评语", ai_score=80,
            )

            row = agent_service.update_marking_result(db, 1, score=72.5)

            assert row.score == 72.5
            assert row.comment == "AI评语"
            assert row.ai_comment == "AI评语"
            assert row.ai_score == 80
    finally:
        engine.dispose()


def test_update_marking_result_comment_only_keeps_score_and_ai():
    engine = _engine()
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db)
            _add_submission(
                db, topic.id, 1, "s1", comment="AI评语", score=80,
                ai_comment="AI评语", ai_score=80,
            )

            row = agent_service.update_marking_result(db, 1, comment="老师改写")

            assert row.comment == "老师改写"
            assert row.score == 80
            assert row.ai_comment == "AI评语"
            assert row.ai_score == 80
    finally:
        engine.dispose()


def test_update_marking_result_validation():
    engine = _engine()
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db)
            _add_submission(
                db, topic.id, 1, "s1", comment="AI评语", score=80,
            )
            _add_submission(db, topic.id, 2, "s2", comment="")

            with pytest.raises(ValueError):
                agent_service.update_marking_result(db, 1)
            with pytest.raises(ValueError):
                agent_service.update_marking_result(db, 1, score=-1)
            with pytest.raises(ValueError):
                agent_service.update_marking_result(db, 1, score=101)
            with pytest.raises(ValueError):
                agent_service.update_marking_result(db, 1, comment="   ")
            # 待批行只改分数会被下一次批量批阅覆盖，因此拒绝。
            with pytest.raises(ValueError):
                agent_service.update_marking_result(db, 2, score=60)

            # 待批行同时提供评语则允许手工批阅。
            row = agent_service.update_marking_result(
                db, 2, score=60, comment="老师手工评语"
            )
            assert row.comment == "老师手工评语"
            assert row.score == 60

            with pytest.raises(MarkingResultNotFound):
                agent_service.update_marking_result(db, 999, score=10)
    finally:
        engine.dispose()


# ---------- 回退 AI 结果 ----------

def test_restore_ai_result_restores_both_and_clears_error():
    engine = _engine()
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db)
            _add_submission(
                db, topic.id, 1, "s1", comment="老师改写", score=50,
                ai_comment="AI原评", ai_score=90, error_message="旧错误",
            )

            row = agent_service.restore_ai_result(db, 1)

            assert row.comment == "AI原评"
            assert row.score == 90
            assert row.ai_comment == "AI原评"
            assert row.ai_score == 90
            assert row.error_message is None
    finally:
        engine.dispose()


def test_restore_ai_result_requires_snapshot():
    engine = _engine()
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db)
            _add_submission(db, topic.id, 1, "s1", comment="老师评语", score=50)

            with pytest.raises(ValueError):
                agent_service.restore_ai_result(db, 1)
            with pytest.raises(MarkingResultNotFound):
                agent_service.restore_ai_result(db, 999)
    finally:
        engine.dispose()


def test_restore_ai_result_without_ai_score_keeps_current_score():
    engine = _engine()
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db)
            # 迁移前的历史行：只有评语快照，没有 AI 分数，评语里也解析不到分数。
            _add_submission(
                db, topic.id, 1, "s1", comment="老师改写", score=55,
                ai_comment="AI原评", ai_score=None,
            )

            row = agent_service.restore_ai_result(db, 1)

            assert row.comment == "AI原评"
            assert row.score == 55
    finally:
        engine.dispose()


def test_restore_ai_result_without_ai_score_parses_comment():
    engine = _engine()
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db)
            # 历史行的评语里有分数时，恢复应同时回填 ai_score 和当前分数。
            _add_submission(
                db, topic.id, 1, "s1", comment="老师改写", score=55,
                ai_comment="最终得分：72.5 分（总分 100 分）。\n\n1. 格式错误：扣 2 分",
                ai_score=None,
            )

            row = agent_service.restore_ai_result(db, 1)

            assert row.comment.startswith("最终得分")
            assert row.score == 72.5
            assert row.ai_score == 72.5
            assert row.error_message is None
    finally:
        engine.dispose()


def test_parse_final_score_variants():
    assert parse_final_score("最终得分：72.5 分（总分 100 分）") == 72.5
    assert parse_final_score("总分：100 分，最终得分：90") == 90.0
    assert parse_final_score("最终得分 ０ 分") == 0.0
    assert parse_final_score("总分：100 分") is None
    assert parse_final_score("没有分数的评语") is None
    assert parse_final_score(None) is None


# ---------- 学生档案 upsert ----------

def test_get_or_create_student_creates_reuses_claims_and_rejects():
    engine = _engine()
    try:
        with Session(engine) as db:
            owner = Teacher(name="owner", password_hash="h")
            other = Teacher(name="other", password_hash="h")
            db.add_all([owner, other])
            db.flush()

            created = marking_service._get_or_create_student(
                db, owner.id, "2504310101", "张三"
            )
            assert created.name == "张三"
            assert created.teacher_id == owner.id

            reused = marking_service._get_or_create_student(
                db, owner.id, "2504310101", "改名"
            )
            assert reused.id == created.id
            assert reused.name == "张三"

            db.add(Student(student_id="2504310102", name="李四"))
            db.flush()
            claimed = marking_service._get_or_create_student(
                db, owner.id, "2504310102", "李四"
            )
            assert claimed.teacher_id == owner.id

            with pytest.raises(PermissionError):
                marking_service._get_or_create_student(
                    db, other.id, "2504310101", "张三"
                )
    finally:
        engine.dispose()
