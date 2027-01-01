from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

import automaticgradingagentproject.core.llm_invoke as llm_invoke_module
from automaticgradingagentproject.core.database import Base
from automaticgradingagentproject.core.enums.meaning_grade_enum import MeaningGradeEnum
from automaticgradingagentproject.core.enums.rule_type_enum import RuleTypeEnum
from automaticgradingagentproject.core.graph_start_imformation import get_basic
from automaticgradingagentproject.core.llm_invoke import (
    llm_meaning_analysis,
    parse_meaning_grade,
    parse_meaning_result,
)
from automaticgradingagentproject.core.score import score_
from automaticgradingagentproject.models.marking import (
    Code,
    Document,
    LLMComment,
    Rule,
    Topic,
)
from automaticgradingagentproject.schemas.markingschemas import (
    GetMarkingResultsResponse,
)
from automaticgradingagentproject.services import agent_service, marking_service
from automaticgradingagentproject.services.agent_service import (
    get_marking_result,
    marking_batch,
)

TEACHER_CONFIG = {
    "total_score": 100,
    "weights": {
        RuleTypeEnum.FORMAT_ERROR: 10,
        RuleTypeEnum.CHAPTER_MISSING: 10,
        RuleTypeEnum.AST_ERROR: 25,
        RuleTypeEnum.RUNNING_NO_RESULT: 20,
        RuleTypeEnum.RUNNING_RESULT_ERROR: 25,
        RuleTypeEnum.MEANING_ANALYSIS: 10,
    },
}


@pytest.mark.asyncio
async def test_marking_batch_normal():
    #Arrange
    db = MagicMock()
    basics=[{
        "id":1,
        "student_name":"test_studnet_name_1",
        "student_id":"test_student_id_1",
        "doc_id":1,
        "code_id":1,
        "topic_id":1
    },
    {
        "id":2,
        "student_name":"test_studnet_name_2",
        "student_id":"test_student_id_2",
        "doc_id":2,
        "code_id":2,
        "topic_id":2
    }]
    teacher_config = TEACHER_CONFIG
    fake_graph_result={
        "basic": {"id":1},
        "teacher_config": {},
        "word_parsing_return": {},
        "ast_validation_return": {},
        "sandbox_validation_return": {},
        "output": {"score": 80},
        "llm_comment": "1_很好",

    }

    with patch("automaticgradingagentproject.services.agent_service.get_basic",return_value=basics) as gb,\
         patch("automaticgradingagentproject.services.agent_service.get_teacher_config",return_value=teacher_config) as cfg,\
         patch("automaticgradingagentproject.services.agent_service.graph",autospec=True)  as g,\
         patch("automaticgradingagentproject.services.agent_service.LLMCommentDao",autospec=True) as Dao:
        g.ainvoke=AsyncMock(return_value=fake_graph_result)
        repo=Dao.return_value
    #Act
        result = await marking_batch(db, 1)
    #Assert
        assert result== {"ok":"批阅完成",
                         "error_count":0}
        assert g.ainvoke.await_count == 2
        assert repo.update.call_count == 2
        update_calls = {
            call.args[0]: call.kwargs for call in repo.update.call_args_list
        }
        expected_success = {
            "comment": "1_很好",
            "score": 80,
            "ai_comment": "1_很好",
            "ai_score": 80,
            "error_message": None,
        }
        assert update_calls == {1: expected_success, 2: expected_success}
        gb.assert_called_once_with(db, 1)
        cfg.assert_called_once_with(db, 1)
        db.commit.assert_called_once()
        db.rollback.assert_not_called()



@pytest.mark.asyncio
async def test_marking_batch_one_error():
    # Arrange
    db = MagicMock()
    basics = [
        {
            "id": 1,
            "student_name": "test_student_name_1",
            "student_id": "test_student_id_1",
            "doc_id": 1,
            "code_id": 1,
            "topic_id": 1,
        },
        {
            "id": 2,
            "student_name": "test_student_name_2",
            "student_id": "test_student_id_2",
            "doc_id": 2,
            "code_id": 2,
            "topic_id": 2,
        },
    ]
    teacher_config = TEACHER_CONFIG
    fake_graph_result = {
        "basic": {"id": 1},
        "teacher_config": {},
        "word_parsing_return": {},
        "ast_validation_return": {},
        "sandbox_validation_return": {},
        "output": {"score": 80},
        "llm_comment": "1_很好",
    }

    with patch(
        "automaticgradingagentproject.services.agent_service.get_basic",
        return_value=basics,
    ) as gb, patch(
        "automaticgradingagentproject.services.agent_service.get_teacher_config",
        return_value=teacher_config,
    ) as cfg, patch(
        "automaticgradingagentproject.services.agent_service.graph",
        autospec=True,
    ) as g, patch(
        "automaticgradingagentproject.services.agent_service.LLMCommentDao",
        autospec=True,
    ) as Dao:
        # 第一次成功，第二次抛异常
        g.ainvoke = AsyncMock(
            side_effect=[fake_graph_result, RuntimeError("图节点爆炸了")]
        )
        repo = Dao.return_value

        # Act
        result = await marking_batch(db, 1)

        # Assert
        assert result == {"ok": "批阅完成", "error_count": 1}
        assert g.ainvoke.await_count == 2
        assert repo.update.call_count == 2
        gb.assert_called_once_with(db, 1)
        cfg.assert_called_once_with(db, 1)
        db.commit.assert_called_once()
        db.rollback.assert_not_called()

        # 成功项写评语并清空失败原因；失败项只写原因，comment 保持为空便于重试
        update_calls = {
            call.args[0]: call.kwargs for call in repo.update.call_args_list
        }
        assert update_calls[1] == {
            "comment": "1_很好",
            "score": 80,
            "ai_comment": "1_很好",
            "ai_score": 80,
            "error_message": None,
        }
        assert "comment" not in update_calls[2]
        assert "图节点爆炸了" in update_calls[2]["error_message"]


@pytest.mark.asyncio
async def test_marking_batch_retry_clears_error_message():
    db = MagicMock()
    basics = [{
        "id": 1,
        "student_name": "test_student_name_1",
        "student_id": "test_student_id_1",
        "doc_id": 1,
        "code_id": 1,
        "topic_id": 1,
    }]
    fake_graph_result = {
        "basic": {"id": 1},
        "teacher_config": {},
        "word_parsing_return": {},
        "ast_validation_return": {},
        "sandbox_validation_return": {},
        "output": {"score": 80},
        "llm_comment": "1_很好",
    }

    with patch(
        "automaticgradingagentproject.services.agent_service.get_basic",
        return_value=basics,
    ), patch(
        "automaticgradingagentproject.services.agent_service.get_teacher_config",
        return_value=TEACHER_CONFIG,
    ), patch(
        "automaticgradingagentproject.services.agent_service.graph",
        autospec=True,
    ) as g, patch(
        "automaticgradingagentproject.services.agent_service.LLMCommentDao",
        autospec=True,
    ) as Dao:
        # 第一次失败，第二次重试成功
        g.ainvoke = AsyncMock(
            side_effect=[RuntimeError("LLM 超时"), fake_graph_result]
        )
        repo = Dao.return_value

        first = await marking_batch(db, 1)
        assert first == {"ok": "批阅完成", "error_count": 1}
        assert repo.update.call_args.kwargs["error_message"] == "RuntimeError: LLM 超时"
        assert "comment" not in repo.update.call_args.kwargs

        repo.update.reset_mock()
        second = await marking_batch(db, 1)
        assert second == {"ok": "批阅完成", "error_count": 0}
        assert repo.update.call_args.kwargs == {
            "comment": "1_很好",
            "score": 80,
            "ai_comment": "1_很好",
            "ai_score": 80,
            "error_message": None,
        }


@pytest.mark.asyncio
async def test_llm_comment_node_awaits(monkeypatch):
    async def fake_llm_comment(*args):
        return "测试评语"

    monkeypatch.setattr(agent_service, "llm_comment_", fake_llm_comment)

    state = {
        "word_parsing_return": {},
        "ast_validation_return": {},
        "sandbox_validation_return": {},
        "meaning_validation_return": {},
        "output": {"score": 80},
    }
    result = await agent_service.llm_comment(state)
    assert result["llm_comment"] == "测试评语"


def test_get_marking_result_serializes():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            db.add_all([
                Topic(id=1, name="topic1", total_score=100),
                Topic(id=2, name="topic2", total_score=100),
            ])
            db.add_all([
                Document(
                    id=i, word_doc=f"doc{i}", content_hash=f"doc-hash-{i}",
                    student_id=str(i), topic_id=1 if i < 3 else 2,
                )
                for i in (1, 2, 3)
            ])
            db.add_all([
                Code(
                    id=i, source_code=f"code{i}.cpp", content_hash=f"code-hash-{i}",
                    student_id=str(i), topic_id=1 if i < 3 else 2,
                )
                for i in (1, 2, 3)
            ])
            db.add_all([
                LLMComment(
                    student_name="学生A", student_id="1", document_id=1,
                    code_id=1, topic_id=1, comment="评语A",
                ),
                LLMComment(
                    student_name="学生B", student_id="2", document_id=2,
                    code_id=2, topic_id=1, comment="",
                    error_message="RuntimeError: LLM 超时",
                ),
                LLMComment(
                    student_name="学生C", student_id="3", document_id=3,
                    code_id=3, topic_id=2, comment="评语C",
                ),
            ])
            db.commit()

            data = get_marking_result(db, 1, 20, topic_id=1)
            assert data["page"] == 1
            assert data["size"] == 20
            assert data["total"] == 2

            response = GetMarkingResultsResponse(**data)
            assert [item.llm_comment for item in response.items] == ["评语A", ""]
            assert [item.error_message for item in response.items] == [
                None, "RuntimeError: LLM 超时",
            ]
            assert [item.score for item in response.items] == [None, None]
            assert [item.ai_comment for item in response.items] == [None, None]
            assert [item.ai_score for item in response.items] == [None, None]

            assert get_marking_result(db, 1, 20)["total"] == 3
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_marking_batch_guaranteed_score_applies_regardless_of_completeness(
    tmp_path, monkeypatch
):
    url = f"sqlite:///{(tmp_path / 'guaranteed.db').as_posix()}"
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    monkeypatch.setenv("AST_DATABASE_URL", url)

    doc_path = tmp_path / "report.docx"
    doc_path.write_bytes(b"doc")
    code_path = tmp_path / "main.cpp"
    code_path.write_bytes(b"int main() { return 0; }")
    empty_code = tmp_path / "empty.cpp"
    empty_code.write_bytes(b"")

    async def fake_llm_comment(*args):
        return "测试评语"

    monkeypatch.setattr(agent_service, "llm_comment_", fake_llm_comment)
    monkeypatch.setattr(
        agent_service,
        "doc_parsing",
        lambda doc_id, code_id: {"full_text": "", "word_parsing_return": {}},
    )
    monkeypatch.setattr(
        agent_service,
        "AST_validation",
        lambda code_id: {"ast_error": {"count": 4}},
    )
    monkeypatch.setattr(
        agent_service,
        "sandbox_runing_validation",
        lambda code_id, test_cases, expected: {},
    )
    monkeypatch.setattr(
        agent_service, "llm_meaning_analysis", AsyncMock(return_value={})
    )

    try:
        with Session(engine) as db:
            topic = marking_service.insert_topic(db, "topic1", "d", 100)
            weights = {
                RuleTypeEnum.FORMAT_ERROR.value: 10,
                RuleTypeEnum.CHAPTER_MISSING.value: 10,
                RuleTypeEnum.AST_ERROR.value: 25,
                RuleTypeEnum.RUNNING_NO_RESULT.value: 20,
                RuleTypeEnum.RUNNING_RESULT_ERROR.value: 25,
                RuleTypeEnum.MEANING_ANALYSIS.value: 10,
            }
            for rule in db.scalars(
                select(Rule).where(Rule.topic_id == topic.id)
            ).all():
                if rule.name in weights:
                    rule.weight = weights[rule.name]

            db.add_all([
                Document(
                    id=1, word_doc=str(doc_path), content_hash="doc-1",
                    student_id="s1", topic_id=topic.id,
                ),
                Code(
                    id=1, source_code=str(code_path), content_hash="code-1",
                    student_id="s1", topic_id=topic.id,
                ),
                Document(
                    id=2, word_doc=str(doc_path), content_hash="doc-2",
                    student_id="s2", topic_id=topic.id,
                ),
                Code(
                    id=2, source_code=str(empty_code), content_hash="code-2",
                    student_id="s2", topic_id=topic.id,
                ),
                LLMComment(
                    id=1, student_name="完整学生", student_id="s1",
                    document_id=1, code_id=1, topic_id=topic.id, comment="",
                ),
                LLMComment(
                    id=2, student_name="缺源码学生", student_id="s2",
                    document_id=2, code_id=2, topic_id=topic.id, comment="",
                ),
            ])
            db.commit()

            result = await marking_batch(db, topic.id)
            assert result == {"ok": "批阅完成", "error_count": 0}

            db.expire_all()
            complete = db.get(LLMComment, 1)
            incomplete = db.get(LLMComment, 2)
            # AST 权重 25%、满级 4：保底 60，可扣总额 40 → 扣 10 分。
            # 提交完整性不再参与判定，0 字节源码占位同样从保底分起算。
            assert complete.score == 90
            assert complete.ai_score == 90
            assert incomplete.score == 90
            assert incomplete.ai_score == 90
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_marking_batch_persists_comment(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'batch.db').as_posix()}"
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    monkeypatch.setenv("AST_DATABASE_URL", url)

    fixture = (Path(__file__).parent / "AST/fixtures/topic1.cpp").resolve()

    async def fake_llm_comment(*args):
        return "测试评语"

    monkeypatch.setattr(agent_service, "llm_comment_", fake_llm_comment)
    # 文档解析会自建 SessionLocal / 读真实文件，这里用固定结果隔离外部依赖；
    # contents 为空时语义分析直接返回 error_message，不会发起网络调用。
    monkeypatch.setattr(
        agent_service,
        "doc_parsing",
        lambda doc_id, code_id: {"full_text": "", "word_parsing_return": {}},
    )

    try:
        with Session(engine) as db:
            topic = marking_service.insert_topic(db, "topic1", "d", 100)
            weights = {
                RuleTypeEnum.FORMAT_ERROR.value: 10,
                RuleTypeEnum.CHAPTER_MISSING.value: 10,
                RuleTypeEnum.AST_ERROR.value: 25,
                RuleTypeEnum.RUNNING_NO_RESULT.value: 20,
                RuleTypeEnum.RUNNING_RESULT_ERROR.value: 25,
                RuleTypeEnum.MEANING_ANALYSIS.value: 10,
            }
            for rule in db.scalars(
                select(Rule).where(Rule.topic_id == topic.id)
            ).all():
                if rule.name in weights:
                    rule.weight = weights[rule.name]

            for rule_name in (
                "topic1.no_std_sort",
                "topic1.require_self_linear_list",
                "topic1.require_self_quick_sort",
                "topic1.require_self_heap_sort",
            ):
                db.add(Rule(
                    name=rule_name, description="ast", weight=0, topic_id=topic.id
                ))

            db.add(Document(
                id=1,
                word_doc="batch-integration.docx",
                content_hash="batch-integration-doc",
                student_id="u1",
                topic_id=topic.id,
            ))
            db.add(Code(
                id=1,
                source_code=str(fixture),
                content_hash="batch-integration",
                student_id="u1",
                topic_id=topic.id,
            ))
            db.add(LLMComment(
                id=1,
                student_name="学生A",
                student_id="u1",
                document_id=1,
                code_id=1,
                topic_id=topic.id,
                comment="",
            ))
            db.add(LLMComment(
                id=2,
                student_name="学生B",
                student_id="u2",
                document_id=2,
                code_id=2,
                topic_id=topic.id,
                comment="已有评语",
            ))
            db.commit()

            result = await marking_batch(db, topic.id)
            assert result == {"ok": "批阅完成", "error_count": 0}

            db.expire_all()
            pending = db.get(LLMComment, 1)
            already = db.get(LLMComment, 2)
            assert pending is not None and pending.comment == "测试评语"
            assert pending.score is not None
            assert pending.ai_comment == "测试评语"
            assert pending.ai_score == pending.score
            assert already is not None and already.comment == "已有评语"
            assert already.ai_comment is None
            assert already.ai_score is None
    finally:
        engine.dispose()


def test_get_basic_filters_pending_and_topic():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            db.add_all([
                Topic(id=1, name="topic1", total_score=100),
                Topic(id=2, name="topic2", total_score=100),
            ])
            db.add_all([
                Document(
                    id=i, word_doc=f"doc{i}", content_hash=f"doc-hash-{i}",
                    student_id=str(i), topic_id=1 if i < 3 else 2,
                )
                for i in (1, 2, 3)
            ])
            db.add_all([
                Code(
                    id=i, source_code=f"code{i}.cpp", content_hash=f"code-hash-{i}",
                    student_id=str(i), topic_id=1 if i < 3 else 2,
                )
                for i in (1, 2, 3)
            ])
            db.add_all([
                LLMComment(
                    id=1, student_name="A", student_id="1", document_id=1,
                    code_id=1, topic_id=1, comment="",
                ),
                LLMComment(
                    id=2, student_name="B", student_id="2", document_id=2,
                    code_id=2, topic_id=1, comment="已评",
                ),
                LLMComment(
                    id=3, student_name="C", student_id="3", document_id=3,
                    code_id=3, topic_id=2, comment="",
                ),
            ])
            db.commit()

            topic1_rows = get_basic(db, 1)
            assert [row["id"] for row in topic1_rows] == [1]
            assert [row["id"] for row in get_basic(db, 2)] == [3]
            assert get_basic(db, 99) == []
    finally:
        engine.dispose()


def test_score_running_result_error_uses_count():
    weights = {RuleTypeEnum.RUNNING_RESULT_ERROR: 25}
    result = score_(
        weights, 100, {}, {},
        {"running_result_error": {"count": 1, "pass_rate": "50%"}},
        {},
    )
    assert result == 75


def test_score_skips_sandbox_infrastructure_error():
    weights = {RuleTypeEnum.RUNNING_NO_RESULT: 25}
    result = score_(
        weights, 100, {}, {},
        {"running_no_result": {
            "count": 1,
            "error_message": ["docker unavailable"],
        }},
        {},
    )
    assert result == 100


def test_score_applies_running_no_result():
    weights = {RuleTypeEnum.RUNNING_NO_RESULT: 25}
    result = score_(
        weights, 100, {}, {},
        {"running_no_result": {"count": 1, "error_message": []}},
        {},
    )
    assert result == 75


def test_report_code_match_is_not_scored():
    result = score_(
        {RuleTypeEnum.REPORT_CODE_MATCH: 30},
        100,
        {RuleTypeEnum.REPORT_CODE_MATCH: {"count": 3, "checked": False}},
        {}, {}, {},
    )
    assert result == 100


def test_score_meaning_grade_a_no_deduction():
    result = score_(
        {RuleTypeEnum.MEANING_ANALYSIS: 20}, 100, {}, {}, {},
        {"meaning_analysis": {
            "status": "evaluated",
            "grade": MeaningGradeEnum.A.value,
        }},
    )
    assert result == 100


def test_score_meaning_grade_b_deducts_half():
    result = score_(
        {RuleTypeEnum.MEANING_ANALYSIS: 20}, 100, {}, {}, {},
        {"meaning_analysis": {
            "status": "evaluated",
            "grade": MeaningGradeEnum.B.value,
        }},
    )
    assert result == 90


def test_score_meaning_grade_c_deducts_all():
    result = score_(
        {RuleTypeEnum.MEANING_ANALYSIS: 20}, 100, {}, {}, {},
        {"meaning_analysis": {
            "status": "evaluated",
            "grade": MeaningGradeEnum.C.value,
        }},
    )
    assert result == 80


def test_score_skips_meaning_error():
    result = score_(
        {RuleTypeEnum.MEANING_ANALYSIS: 20}, 100, {}, {}, {},
        {"meaning_analysis": {
            "status": "skipped",
            "error_message": "缺少文档内容",
        }},
    )
    assert result == 100


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a", MeaningGradeEnum.A),
        (" A ", MeaningGradeEnum.A),
        ("A档", MeaningGradeEnum.A),
        ("B+", MeaningGradeEnum.B),
        ("答案：C", MeaningGradeEnum.C),
        ("c", MeaningGradeEnum.C),
    ],
)
def test_parse_meaning_grade(text, expected):
    assert parse_meaning_grade(text) is expected


@pytest.mark.parametrize("text", [None, "", "无法判断", "unknown", "AB"])
def test_parse_meaning_grade_rejects_invalid(text):
    assert parse_meaning_grade(text) is None


MEANING_CONTENTS = {
    "4 调试与测试": "调试与测试\n本程序实现了快速排序与堆排序，测试全部通过。",
    "总结": "总结\n本程序实现了快速排序与堆排序。",
}

MEANING_EVIDENCE_JSON = (
    '{"grade": "B", "evidence": [{"chapter": "4 调试与测试", '
    '"quote": "测试全部通过", "issue": "与代码静态检查反馈矛盾"}]}'
)


@pytest.mark.parametrize(
    "text",
    [
        MEANING_EVIDENCE_JSON,
        f"```json\n{MEANING_EVIDENCE_JSON}\n```",
        f"以下是结果：\n{MEANING_EVIDENCE_JSON}\n请查收。",
    ],
)
def test_parse_meaning_result_parses_grade_and_evidence(text):
    result = parse_meaning_result(text, MEANING_CONTENTS)

    assert result["grade"] is MeaningGradeEnum.B
    assert result["evidence"] == [
        {
            "chapter": "调试与测试",
            "quote": "测试全部通过",
            "issue": "与代码静态检查反馈矛盾",
        }
    ]


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "无法判断",
        '{"grade": "A"',
        '[{"grade": "A", "evidence": []}]',
        '{"grade": "AB", "evidence": []}',
        '{"evidence": []}',
        123,
    ],
)
def test_parse_meaning_result_rejects_non_json(text):
    assert parse_meaning_result(text, MEANING_CONTENTS) is None


def test_parse_meaning_result_drops_unverifiable_evidence():
    contents = {
        "4 调试与测试": "调试与测试\n本程序实现了快速排序与堆排序，测试全部通过。",
        "chapter_none_5 总结": "none",
    }
    text = (
        '{"grade": "C", "evidence": ['
        '{"chapter": "调试与测试", "quote": "测试全部通过", "issue": "与功能代码章节矛盾"},'
        '{"chapter": "调试与测试", "quote": "测试全部失败", "issue": "原文里没有这句话"},'
        '{"chapter": "性能分析", "quote": "测试全部通过", "issue": "章节不存在"},'
        '{"chapter": "5 总结", "quote": "none", "issue": "占位章节没有正文"},'
        '{"chapter": "调试与测试", "quote": "测试全部通过"},'
        '{"chapter": "调试与测试", "quote": 123, "issue": "字段类型不对"},'
        '"not-a-dict"'
        "]}"
    )

    result = parse_meaning_result(text, contents)

    assert result["grade"] is MeaningGradeEnum.C
    assert result["evidence"] == [
        {
            "chapter": "调试与测试",
            "quote": "测试全部通过",
            "issue": "与功能代码章节矛盾",
        }
    ]


@pytest.mark.parametrize(
    "text",
    ['{"grade": "A"}', '{"grade": "A", "evidence": "bad"}'],
)
def test_parse_meaning_result_accepts_missing_evidence_field(text):
    result = parse_meaning_result(text, MEANING_CONTENTS)

    assert result == {"grade": MeaningGradeEnum.A, "evidence": []}


def test_parse_meaning_result_without_contents_dict_drops_evidence():
    result = parse_meaning_result(MEANING_EVIDENCE_JSON, None)

    assert result == {"grade": MeaningGradeEnum.B, "evidence": []}


@pytest.mark.asyncio
async def test_llm_meaning_analysis_without_contents_skips_llm(monkeypatch):
    ainvoke = AsyncMock()
    monkeypatch.setattr(
        llm_invoke_module, "llm", MagicMock(ainvoke=ainvoke)
    )

    result = await llm_meaning_analysis({}, {}, {})

    ainvoke.assert_not_awaited()
    payload = result[RuleTypeEnum.MEANING_ANALYSIS.value]
    assert payload["status"] == "skipped"
    assert payload["error_message"]
    assert "count" not in payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "grade"),
    [
        ('{"grade": "a", "evidence": []}', MeaningGradeEnum.A),
        (MEANING_EVIDENCE_JSON, MeaningGradeEnum.B),
        (
            '{"grade": "C", "evidence": [{"chapter": "调试与测试", '
            '"quote": "测试全部通过", "issue": "与功能代码章节矛盾"}]}',
            MeaningGradeEnum.C,
        ),
    ],
)
async def test_llm_meaning_analysis_parses_grade(monkeypatch, content, grade):
    monkeypatch.setattr(
        llm_invoke_module,
        "llm",
        MagicMock(ainvoke=AsyncMock(return_value=MagicMock(content=content))),
    )

    result = await llm_meaning_analysis(
        {"contents": MEANING_CONTENTS}, {}, {}
    )

    payload = result[RuleTypeEnum.MEANING_ANALYSIS.value]
    assert payload["status"] == "evaluated"
    assert payload["grade"] == grade.value
    assert "error_message" not in payload
    assert "count" not in payload
    if grade is MeaningGradeEnum.A:
        assert payload["evidence"] == []
    else:
        assert len(payload["evidence"]) == 1
        assert payload["evidence"][0]["chapter"] == "调试与测试"


@pytest.mark.asyncio
@pytest.mark.parametrize("grade_letter", ["B", "C"])
async def test_llm_meaning_analysis_downgrades_to_a_without_valid_evidence(
    monkeypatch, grade_letter
):
    content = (
        '{"grade": "%s", "evidence": [{"chapter": "调试与测试", '
        '"quote": "报告里没有这句话", "issue": "与代码静态检查反馈矛盾"}]}'
    ) % grade_letter
    monkeypatch.setattr(
        llm_invoke_module,
        "llm",
        MagicMock(ainvoke=AsyncMock(return_value=MagicMock(content=content))),
    )

    result = await llm_meaning_analysis(
        {"contents": MEANING_CONTENTS}, {}, {}
    )

    payload = result[RuleTypeEnum.MEANING_ANALYSIS.value]
    assert payload == {
        "status": "evaluated",
        "grade": MeaningGradeEnum.A.value,
        "evidence": [],
    }


@pytest.mark.asyncio
async def test_llm_meaning_analysis_keeps_grade_with_partial_evidence(
    monkeypatch,
):
    content = (
        '{"grade": "B", "evidence": ['
        '{"chapter": "调试与测试", "quote": "测试全部通过", '
        '"issue": "与代码静态检查反馈矛盾"},'
        '{"chapter": "调试与测试", "quote": "报告里没有这句话", '
        '"issue": "编造的原文"}]}'
    )
    monkeypatch.setattr(
        llm_invoke_module,
        "llm",
        MagicMock(ainvoke=AsyncMock(return_value=MagicMock(content=content))),
    )

    result = await llm_meaning_analysis(
        {"contents": MEANING_CONTENTS}, {}, {}
    )

    payload = result[RuleTypeEnum.MEANING_ANALYSIS.value]
    assert payload["grade"] == MeaningGradeEnum.B.value
    assert payload["evidence"] == [
        {
            "chapter": "调试与测试",
            "quote": "测试全部通过",
            "issue": "与代码静态检查反馈矛盾",
        }
    ]


@pytest.mark.asyncio
async def test_llm_meaning_analysis_grade_a_needs_no_evidence(monkeypatch):
    monkeypatch.setattr(
        llm_invoke_module,
        "llm",
        MagicMock(
            ainvoke=AsyncMock(
                return_value=MagicMock(content='{"grade": "A", "evidence": []}')
            )
        ),
    )

    result = await llm_meaning_analysis(
        {"contents": MEANING_CONTENTS}, {}, {}
    )

    payload = result[RuleTypeEnum.MEANING_ANALYSIS.value]
    assert payload == {
        "status": "evaluated",
        "grade": MeaningGradeEnum.A.value,
        "evidence": [],
    }


@pytest.mark.asyncio
async def test_llm_meaning_analysis_invalid_output(monkeypatch):
    monkeypatch.setattr(
        llm_invoke_module,
        "llm",
        MagicMock(ainvoke=AsyncMock(return_value=MagicMock(content="无法判断"))),
    )

    result = await llm_meaning_analysis(
        {"contents": {"总结": "这是总结"}}, {}, {}
    )

    payload = result[RuleTypeEnum.MEANING_ANALYSIS.value]
    assert payload["status"] == "skipped"
    assert payload["error_message"]
    assert "count" not in payload


@pytest.mark.asyncio
async def test_graph_runs_meaning_analysis(monkeypatch):
    async def fake_meaning(doc, ast, sandbox):
        return {
            RuleTypeEnum.MEANING_ANALYSIS.value: {
                "status": "evaluated",
                "grade": MeaningGradeEnum.B.value,
            }
        }

    async def fake_comment(*args):
        return "测试评语"

    monkeypatch.setattr(agent_service, "llm_meaning_analysis", fake_meaning)
    monkeypatch.setattr(agent_service, "llm_comment_", fake_comment)
    monkeypatch.setattr(
        agent_service,
        "doc_parsing",
        lambda doc_id, code_id: {
            "full_text": "5 总结\n这是总结",
            "word_parsing_return": {"contents": {"总结": "这是总结"}},
        },
    )
    monkeypatch.setattr(
        agent_service, "AST_validation", lambda code_id: {"ast_error": {"count": 0}}
    )
    monkeypatch.setattr(
        agent_service, "sandbox_runing_validation",
        lambda code_id, test_cases, expected: {},
    )

    state = {
        "basic": {"id": 1, "doc_id": 1, "code_id": 1, "topic_id": 1},
        "teacher_config": TEACHER_CONFIG,
        "word_parsing_return": {},
        "ast_validation_return": {},
        "sandbox_validation_return": {},
        "meaning_validation_return": {},
        "output": {},
        "llm_comment": "",
    }
    result = await agent_service.graph.ainvoke(state)

    payload = result["meaning_validation_return"][
        RuleTypeEnum.MEANING_ANALYSIS.value
    ]
    assert payload == {
        "status": "evaluated",
        "grade": MeaningGradeEnum.B.value,
    }
    meaning_entry = next(
        entry for entry in result["output"]["report"]["entries"]
        if entry["rule"] == RuleTypeEnum.MEANING_ANALYSIS.value
    )
    assert meaning_entry["count"] == 1
    assert meaning_entry["de_level"] == 1
    assert meaning_entry["max_level"] == 2
    # 语义权重 10%，B 档在 40 分可扣总额中扣 2 分 → 98
    assert result["output"]["score"] == 98
    assert result["llm_comment"] == "测试评语"
