import pytest

from automaticgradingagentproject.core.enums.rule_type_enum import RuleTypeEnum
from automaticgradingagentproject.services import agent_service
from automaticgradingagentproject.services.agent_service import (
    _missing_chapters,
    doc_parsing_,
)

CHAPTER_MISSING = RuleTypeEnum.CHAPTER_MISSING

TEACHER_CONFIG = {
    "total_score": 100,
    "weights": {CHAPTER_MISSING: 10},
}

FULL_TEXT = (
    "1 题目与要求\n"
    "本系统要求实现一个学生成绩管理系统。\n"
    "2 功能设计\n"
    "系统包含录入、查询、排序三个功能。\n"
)


def parsing_result(missing_messages=None, contents=None):
    return {
        "full_text": FULL_TEXT,
        "word_parsing_return": {
            RuleTypeEnum.FORMAT_ERROR: {"count": 0},
            CHAPTER_MISSING: {
                "count": len(missing_messages or []),
                "messages": list(missing_messages or []),
            },
            "contents": {} if contents is None else contents,
            "document_no_result": {"count": 0, "messages": []},
        },
    }


def node_state(**overrides):
    state = {
        "basic": {"id": 1, "doc_id": 1, "code_id": 1, "topic_id": 1},
        "teacher_config": TEACHER_CONFIG,
        "word_parsing_return": {},
        "full_text": "",
        "ast_validation_return": {},
        "sandbox_validation_return": {},
        "meaning_validation_return": {},
        "output": {},
        "llm_comment": "",
    }
    state.update(overrides)
    return state


# ---------------------------------------------------------------------------
# _missing_chapters
# ---------------------------------------------------------------------------

def test_missing_chapters_from_contents():
    contents = {
        "1 题目与要求": "题目",
        "chapter_none_2 功能设计": "none",
        "chapter_none_附录": "none",
    }
    assert _missing_chapters({"contents": contents}) == ["功能与设计", "附录"]


def test_missing_chapters_deduplicates():
    contents = {
        "chapter_none_2 功能设计": "none",
        "chapter_none_功能与设计": "none",
    }
    assert _missing_chapters({"contents": contents}) == ["功能与设计"]


@pytest.mark.parametrize(
    "word_parsing_return",
    [{}, {"contents": None}, {"contents": "bad"}, {"contents": {}}],
)
def test_missing_chapters_without_contents(word_parsing_return):
    assert _missing_chapters(word_parsing_return) == []


# ---------------------------------------------------------------------------
# 节点本身
# ---------------------------------------------------------------------------

def test_doc_parsing_node_returns_partial_update(monkeypatch):
    contents = {
        "1 题目与要求": "题目",
        "chapter_none_2 功能设计": "none",
        "chapter_none_附录": "none",
    }
    monkeypatch.setattr(
        agent_service,
        "doc_parsing",
        lambda doc_id, code_id: parsing_result(
            ["缺少章节：2 功能设计", "缺少章节：附录"], contents
        ),
    )

    update = doc_parsing_(node_state())

    assert set(update) == {"word_parsing_return", "full_text"}
    assert update["full_text"] == FULL_TEXT
    chapter = update["word_parsing_return"][CHAPTER_MISSING]
    assert chapter["missing"] == ["功能与设计", "附录"]
    # count / messages 保持解析器原值，不被节点改写。
    assert chapter["count"] == 2
    assert chapter["messages"] == ["缺少章节：2 功能设计", "缺少章节：附录"]


def test_doc_parsing_node_degrades_without_chapter_missing(monkeypatch):
    monkeypatch.setattr(
        agent_service,
        "doc_parsing",
        lambda doc_id, code_id: {
            "full_text": "",
            "word_parsing_return": {
                "contents": {"chapter_none_1 题目与要求": "none"},
                "document_no_result": {"count": 1, "messages": ["加载失败"]},
            },
        },
    )

    update = doc_parsing_(node_state())

    chapter = update["word_parsing_return"][CHAPTER_MISSING]
    # 解析失败时 count=0，contents 的 chapter_none_* 只是兜底占位，不算缺失。
    assert chapter == {
        "count": 0,
        "messages": [],
        "missing": [],
    }
    assert update["full_text"] == ""


# ---------------------------------------------------------------------------
# 图路由
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_graph_routes_to_reconsider_after_doc_node(monkeypatch):
    meaning_calls = []

    async def fake_meaning(doc, ast, sandbox):
        meaning_calls.append(doc)
        return {}

    async def fake_comment(*args):
        return "测试评语"

    async def fake_reconsider(full_text, material_doc):
        return {
            "reviews": [
                {"name": "功能与设计", "present": True, "evidence": "2 功能设计"},
            ],
            "error_message": None,
        }

    monkeypatch.setattr(
        agent_service,
        "doc_parsing",
        lambda doc_id, code_id: parsing_result(
            ["缺少章节：2 功能设计", "缺少章节：附录"],
            {
                "1 题目与要求": "题目",
                "chapter_none_2 功能设计": "none",
                "chapter_none_附录": "none",
            },
        ),
    )
    monkeypatch.setattr(agent_service, "llm_meaning_analysis", fake_meaning)
    monkeypatch.setattr(agent_service, "llm_comment_", fake_comment)
    monkeypatch.setattr(agent_service, "llm_chapter_reconsider", fake_reconsider)
    monkeypatch.setattr(
        agent_service, "AST_validation", lambda code_id: {"ast_error": {"count": 0}}
    )
    monkeypatch.setattr(
        agent_service, "sandbox_runing_validation", lambda *args: {}
    )

    result = await agent_service.graph.ainvoke(node_state())

    # 复核恢复一章：missing 只剩附录，count 不超过原值。
    chapter = result["word_parsing_return"][CHAPTER_MISSING]
    assert chapter["missing"] == ["附录"]
    assert chapter["count"] == 1
    assert len(meaning_calls) == 1
    assert result["llm_comment"] == "测试评语"
