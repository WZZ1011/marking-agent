import pytest

import automaticgradingagentproject.core.llm_invoke as llm_invoke_module
from automaticgradingagentproject.core.enums.format_error_enum import DocFormatCheck
from automaticgradingagentproject.core.enums.meaning_grade_enum import MeaningGradeEnum
from automaticgradingagentproject.core.enums.rule_type_enum import RuleTypeEnum
from automaticgradingagentproject.core.llm_invoke import build_comment_prompt
from automaticgradingagentproject.core.score.rule_types import SCORING_RULE_TYPES
from automaticgradingagentproject.core.score.score import (
    _floored_final_score,
    calculation_deduction,
    score_,
    score_report,
)
from automaticgradingagentproject.services import agent_service

WEIGHTS = {
    RuleTypeEnum.FORMAT_ERROR: 10,
    RuleTypeEnum.CHAPTER_MISSING: 10,
    RuleTypeEnum.AST_ERROR: 15,
    RuleTypeEnum.RUNNING_NO_RESULT: 20,
    RuleTypeEnum.RUNNING_RESULT_ERROR: 25,
    RuleTypeEnum.MEANING_ANALYSIS: 20,
}


def sample_materials():
    word = {
        RuleTypeEnum.FORMAT_ERROR: {
            "count": 2,
            "messages": [],
            DocFormatCheck.FILE_NAMING: {
                "count": 1, "messages": ["文件名不规范"],
            },
            DocFormatCheck.LINE_SPACING: {"count": 1, "messages": []},
        },
        RuleTypeEnum.CHAPTER_MISSING: {
            "count": 1,
            "missing": ["总结"],
            "messages": ["缺少章节：总结"],
            "review": {
                "recovered": ["功能与设计"],
                "confirmed_missing": ["总结"],
                "error_message": None,
            },
        },
        RuleTypeEnum.REPORT_CODE_MATCH: {
            "count": 1,
            "checked": True,
            "messages": [],
        },
        "contents": {
            "功能分析": "SECRET_REPORT_BODY",
            "总结": "SECRET_SUMMARY",
        },
    }
    ast = {
        RuleTypeEnum.AST_ERROR.value: {
            "count": 2,
            "topic1.no_std_sort": {"count": 1},
            "topic1.require_self_heap_sort": {"count": 1},
        }
    }
    sandbox = {
        "running_no_result": {
            "count": 1,
            "compilation_error_message": "",
            "error_message": ["docker unavailable"],
        },
        "running_result_error": {
            "count": 0,
            "pass_rate": "0%",
            "average_run_time": "0ms",
        },
    }
    meaning = {
        RuleTypeEnum.MEANING_ANALYSIS.value: {
            "status": "evaluated",
            "grade": MeaningGradeEnum.B.value,
        }
    }
    return word, ast, sandbox, meaning


def full_deduction_materials():
    """所有评分规则都达到满级的材料，用于验证保底分上限。"""
    word = {
        RuleTypeEnum.FORMAT_ERROR: {"count": 3, "messages": []},
        RuleTypeEnum.CHAPTER_MISSING: {
            "count": 5,
            "missing": ["功能设计", "功能代码", "总结"],
            "messages": [],
        },
    }
    ast = {RuleTypeEnum.AST_ERROR.value: {"count": 4}}
    sandbox = {
        "running_no_result": {
            "count": 1,
            "compilation_error_message": "",
            "error_message": [],
        },
        "running_result_error": {
            "count": 1,
            "pass_rate": "0%",
            "average_run_time": "0ms",
        },
    }
    meaning = {
        RuleTypeEnum.MEANING_ANALYSIS.value: {
            "status": "evaluated",
            "grade": MeaningGradeEnum.C.value,
        }
    }
    return word, ast, sandbox, meaning


def entries_by_rule(report):
    return {entry["rule"]: entry for entry in report["entries"]}


def test_score_report_matches_score_and_records_entries():
    word, ast, sandbox, meaning = sample_materials()

    report = score_report(WEIGHTS, 100, word, ast, sandbox, meaning)

    assert report["final_score"] == score_(WEIGHTS, 100, word, ast, sandbox, meaning)
    assert report["final_score"] == 72
    assert report["final_score_text"] == "72"
    assert report["total_deduction"] == 28
    assert report["total_deduction_text"] == "28"
    assert report["total_score"] - report["total_deduction"] == report["final_score"]

    assert [entry["rule"] for entry in report["entries"]] == [
        rule.value for rule in SCORING_RULE_TYPES
    ]
    assert report["code_consistency"] == {
        "checked": True,
        "count": 1,
        "messages": [],
    }

    entries = entries_by_rule(report)
    for entry in report["entries"]:
        assert entry["applied"] == entry["de_level"]
        assert entry["max_hits"] == entry["max_level"]

    assert entries["format_error"]["status"] == "deducted"
    assert entries["format_error"]["applied"] == 2
    assert entries["format_error"]["de_level"] == 2
    assert entries["format_error"]["max_level"] == 3
    assert entries["format_error"]["deducted_points_text"] == "6.67"
    assert entries["format_error"]["items"][0]["name"] == "文件命名"

    assert entries["chapter_missing"]["status"] == "deducted"
    assert entries["chapter_missing"]["count"] == 1
    assert entries["chapter_missing"]["de_level"] == 1
    assert entries["chapter_missing"]["max_level"] == 3
    assert entries["chapter_missing"]["deducted_points_text"] == "3.33"
    assert entries["chapter_missing"]["review"]["recovered"] == ["功能与设计"]
    assert entries["chapter_missing"]["note"] == (
        "缺失 1 章，按 1 级扣分（上限 3 级）；"
        "章节复核已恢复：功能与设计"
    )

    assert "report_code_match" not in entries

    assert entries["ast_error"]["applied"] == 2
    assert entries["ast_error"]["de_level"] == 2
    assert entries["ast_error"]["max_level"] == 4
    assert entries["ast_error"]["deducted_points_text"] == "7.5"

    assert entries["running_no_result"]["status"] == "skipped"
    assert entries["running_no_result"]["applied"] == 0
    assert entries["running_no_result"]["de_level"] == 0
    assert entries["running_no_result"]["max_level"] == 1
    assert entries["running_no_result"]["deducted_points"] == 0
    assert entries["running_no_result"]["skip_reason"] == "docker unavailable"

    assert entries["running_result_error"]["status"] == "ok"
    assert entries["running_result_error"]["de_level"] == 0
    assert entries["running_result_error"]["max_level"] == 1
    assert entries["running_result_error"]["details"]["pass_rate"] == "0%"

    assert entries["meaning_analysis"]["status"] == "deducted"
    assert entries["meaning_analysis"]["grade"] == "B"
    assert entries["meaning_analysis"]["applied"] == 1
    assert entries["meaning_analysis"]["count"] == 1
    assert entries["meaning_analysis"]["de_level"] == 1
    assert entries["meaning_analysis"]["max_level"] == 2


def test_score_report_guaranteed_score_scales_complete_submission():
    word, ast, sandbox, meaning = sample_materials()

    report = score_report(
        WEIGHTS, 100, word, ast, sandbox, meaning,
        guaranteed_score=60, submission_complete=True,
    )

    assert report["guaranteed_score"] == 60
    assert report["guaranteed_score_text"] == "60"
    assert report["deductible_score"] == 40
    assert report["deductible_score_text"] == "40"
    assert report["submission_complete"] is True
    assert report["total_deduction"] == 11
    assert report["final_score"] == 89
    assert report["total_score"] - report["total_deduction"] == report["final_score"]
    assert sum(entry["max_points"] for entry in report["entries"]) == pytest.approx(40)


def test_score_report_complete_submission_cannot_fall_below_guaranteed():
    word, ast, sandbox, meaning = full_deduction_materials()

    report = score_report(
        WEIGHTS, 100, word, ast, sandbox, meaning,
        guaranteed_score=60, submission_complete=True,
    )

    assert report["guaranteed_score"] == 60
    assert report["deductible_score"] == 40
    assert report["total_deduction"] == 40
    assert report["final_score"] == 60


def test_score_report_incomplete_submission_has_no_guaranteed_floor():
    word, ast, sandbox, meaning = full_deduction_materials()

    report = score_report(
        WEIGHTS, 100, word, ast, sandbox, meaning,
        guaranteed_score=60, submission_complete=False,
    )

    assert report["guaranteed_score"] == 0
    assert report["deductible_score"] == 100
    assert report["submission_complete"] is False
    assert report["total_deduction"] == 100
    assert report["final_score"] == 0


def test_score_report_incomplete_submission_without_issues_keeps_full_score():
    report = score_report(
        WEIGHTS, 100, {}, {}, {}, {},
        guaranteed_score=60, submission_complete=False,
    )

    assert report["guaranteed_score"] == 0
    assert report["final_score"] == 100


@pytest.mark.parametrize("total_score", [0, 50, 60])
def test_score_report_guaranteed_score_requires_total_above_it(total_score):
    word, ast, sandbox, meaning = full_deduction_materials()

    report = score_report(
        WEIGHTS, total_score, word, ast, sandbox, meaning,
        guaranteed_score=60, submission_complete=True,
    )

    assert report["guaranteed_score"] == 0
    assert report["deductible_score"] == total_score


def test_score_report_negative_guaranteed_score_is_ignored():
    report = score_report(
        WEIGHTS, 100, {}, {}, {}, {},
        guaranteed_score=-5, submission_complete=True,
    )

    assert report["guaranteed_score"] == 0
    assert report["deductible_score"] == 100


def test_score_report_oversized_guaranteed_score_is_ignored():
    report = score_report(
        WEIGHTS, 100, {}, {}, {}, {},
        guaranteed_score=999, submission_complete=True,
    )

    assert report["guaranteed_score"] == 0
    assert report["deductible_score"] == 100


def test_score_passes_guaranteed_arguments():
    word, ast, sandbox, meaning = full_deduction_materials()

    result = score_(
        WEIGHTS, 100, word, ast, sandbox, meaning,
        guaranteed_score=60, submission_complete=True,
    )

    assert result == 60


@pytest.mark.parametrize(
    ("total_score", "deduction", "expected"),
    [
        (100, 0, 100),                   # 无扣分
        (100, 10, 90),                   # 整数扣分
        (100, 10.000000000000002, 90),   # 89.99999999999999 的漂移
        (100, 89.99999999999999, 10),
        (100, 100, 0),                   # 扣满
        (100, 150, 0),                   # 扣分超过总分
        (100, -1, 100),                  # 负扣分 clamp 到满分
        (0, 0, 0),
    ],
)
def test_floored_final_score(total_score, deduction, expected):
    result = _floored_final_score(total_score, deduction)
    assert result == expected
    assert isinstance(result, int)


@pytest.mark.parametrize(
    ("de_level", "expected"),
    [(0, 0), (1, 10), (3, 30), (5, 30)],
)
def test_calculation_deduction_uses_level_scale_and_clamps(de_level, expected):
    assert calculation_deduction(0, de_level, 3, 30) == expected


def test_score_report_floors_float_drift_to_integer():
    weights = {
        RuleTypeEnum.FORMAT_ERROR: 5,
        RuleTypeEnum.CHAPTER_MISSING: 5,
        RuleTypeEnum.AST_ERROR: 55,
        RuleTypeEnum.RUNNING_NO_RESULT: 5,
        RuleTypeEnum.RUNNING_RESULT_ERROR: 5,
        RuleTypeEnum.MEANING_ANALYSIS: 25,
    }
    word = {
        RuleTypeEnum.FORMAT_ERROR: {"count": 1, "messages": []},
        RuleTypeEnum.CHAPTER_MISSING: {
            "count": 3,
            "missing": ["功能设计", "功能代码", "总结"],
            "messages": [],
        },
    }
    ast = {
        RuleTypeEnum.AST_ERROR.value: {"count": 4},
    }

    report = score_report(weights, 100, word, ast, {}, {})

    # 55/100*100 的浮点误差让累计扣分为 60.00000000000001，
    # raw = 39.99999999999999；没有 epsilon 时 floor 会得到 39。
    assert report["final_score"] == 40
    assert report["final_score_text"] == "40"
    assert report["total_deduction"] == 60
    assert report["total_deduction_text"] == "60"
    assert report["total_score"] - report["total_deduction"] == report["final_score"]


@pytest.mark.parametrize(
    ("count", "level", "points_text", "status"),
    [
        (0, 0, "0", "ok"),
        (1, 1, "3.33", "deducted"),
        (2, 1, "3.33", "deducted"),
        (3, 2, "6.67", "deducted"),
        (4, 2, "6.67", "deducted"),
        (5, 3, "10", "deducted"),
        (6, 3, "10", "deducted"),
        (7, 3, "10", "deducted"),
    ],
)
def test_score_report_chapter_missing_buckets(count, level, points_text, status):
    word = {
        RuleTypeEnum.CHAPTER_MISSING: {
            "count": count,
            "missing": [f"章节{i}" for i in range(min(count, 6))],
            "messages": [],
        }
    }

    report = score_report({RuleTypeEnum.CHAPTER_MISSING: 10}, 100, word, {}, {}, {})
    entry = entries_by_rule(report)["chapter_missing"]

    assert entry["count"] == count
    assert entry["de_level"] == level
    assert entry["applied"] == level
    assert entry["max_level"] == 3
    assert entry["max_hits"] == 3
    assert entry["status"] == status
    assert entry["deducted_points"] == pytest.approx(level * 10 / 3)
    assert entry["deducted_points_text"] == points_text
    if count == 0:
        assert entry["note"] == "未发现缺失章节"
    else:
        assert entry["note"] == f"缺失 {count} 章，按 {level} 级扣分（上限 3 级）"


def test_score_report_chapter_missing_count_is_authoritative():
    word = {
        RuleTypeEnum.CHAPTER_MISSING: {
            "count": 4,
            "missing": ["总结"],
            "messages": ["缺少章节：总结"],
        }
    }

    report = score_report({RuleTypeEnum.CHAPTER_MISSING: 10}, 100, word, {}, {}, {})
    entry = entries_by_rule(report)["chapter_missing"]

    assert entry["count"] == 4
    assert entry["de_level"] == 2
    assert len(entry["items"]) == 1
    assert entry["note"].startswith("缺失 4 章，按 2 级扣分")


def test_score_report_marks_unreported_modules_unavailable():
    report = score_report(WEIGHTS, 100, {}, {}, {}, {})

    assert report["final_score"] == 100
    entries = entries_by_rule(report)
    for rule in SCORING_RULE_TYPES:
        entry = entries[rule.value]
        assert entry["status"] == "unavailable"
        assert entry["count"] is None
        assert entry["de_level"] == 0
        assert entry["deducted_points"] == 0
        assert "满分" not in entry["note"]
        assert "未提供该模块结果" in entry["note"]
    assert "report_code_match" not in entries


def test_score_report_report_code_match_is_display_only():
    payload = {
        "count": 2,
        "checked": True,
        "messages": ["代码片段与源码不一致：x"],
    }
    report = score_report(
        WEIGHTS, 100,
        {RuleTypeEnum.REPORT_CODE_MATCH: payload}, {}, {}, {},
    )

    assert report["final_score"] == 100
    assert report["total_deduction"] == 0
    assert all(
        entry["rule"] != "report_code_match" for entry in report["entries"]
    )
    assert report["code_consistency"] == {
        "checked": True,
        "count": 2,
        "messages": ["代码片段与源码不一致：x"],
    }


def test_score_report_unchecked_code_consistency_is_not_deducted():
    report = score_report(
        WEIGHTS, 100,
        {RuleTypeEnum.REPORT_CODE_MATCH: {"count": 0, "checked": False}},
        {}, {}, {},
    )

    assert report["final_score"] == 100
    assert report["code_consistency"] == {
        "checked": False,
        "count": 0,
        "messages": [],
    }


@pytest.mark.parametrize(
    ("grade", "applied", "letter", "status"),
    [
        (MeaningGradeEnum.A, 0, "A", "ok"),
        (MeaningGradeEnum.B, 1, "B", "deducted"),
        (MeaningGradeEnum.C, 2, "C", "deducted"),
    ],
)
def test_score_report_meaning_grades(grade, applied, letter, status):
    meaning = {
        RuleTypeEnum.MEANING_ANALYSIS.value: {
            "status": "evaluated",
            "grade": grade.value,
        }
    }
    report = score_report(
        {RuleTypeEnum.MEANING_ANALYSIS: 20}, 100, {}, {}, {}, meaning
    )
    entry = entries_by_rule(report)["meaning_analysis"]
    assert entry["applied"] == applied
    assert entry["de_level"] == applied
    assert entry["max_level"] == 2
    assert entry["grade"] == letter
    assert entry["status"] == status


def test_score_report_meaning_error_is_skipped():
    meaning = {
        RuleTypeEnum.MEANING_ANALYSIS.value: {
            "status": "skipped",
            "error_message": "语义分析调用失败",
        }
    }
    report = score_report(
        {RuleTypeEnum.MEANING_ANALYSIS: 20}, 100, {}, {}, {}, meaning
    )
    entry = entries_by_rule(report)["meaning_analysis"]
    assert entry["status"] == "skipped"
    assert entry["de_level"] == 0
    assert entry["deducted_points"] == 0
    assert "语义分析调用失败" in entry["skip_reason"]


def test_score_report_reads_legacy_meaning_payload():
    meaning = {
        RuleTypeEnum.MEANING_ANALYSIS.value: {
            "count": 1,
            MeaningGradeEnum.B.value: {"count": 1},
        }
    }
    report = score_report(
        {RuleTypeEnum.MEANING_ANALYSIS: 20}, 100, {}, {}, {}, meaning
    )
    entry = entries_by_rule(report)["meaning_analysis"]

    assert entry["de_level"] == 1
    assert entry["max_level"] == 2
    assert entry["count"] == 1
    assert entry["grade"] == "B"


def test_build_comment_prompt_uses_report_and_hides_contents():
    word, ast, sandbox, meaning = sample_materials()
    report = score_report(WEIGHTS, 100, word, ast, sandbox, meaning)

    prompt = build_comment_prompt(
        word, ast, sandbox, meaning, report["final_score"], report
    )

    assert "最终得分：72" in prompt
    assert "扣分合计：28" in prompt
    assert "格式错误：扣 6.67 分" in prompt
    assert "章节缺失：扣 3.33 分" in prompt
    assert "未参与评分" in prompt
    assert "不得自行计算" in prompt
    assert "章节复核已恢复" in prompt
    assert "缺失章节：总结" in prompt
    assert "功能与设计" in prompt
    assert "缺失 1 章，按 1 级扣分（上限 3 级）" in prompt
    assert "等级上限 3，按 2 级计扣" in prompt
    assert "【仅供参考，不参与评分】" in prompt
    assert "报告与代码一致性：发现 1 处代码片段与源码不一致" in prompt
    assert "报告与代码一致性：扣" not in prompt
    assert "不得写成扣分项" in prompt
    assert "SECRET_REPORT_BODY" not in prompt
    assert "SECRET_SUMMARY" not in prompt


def test_build_comment_prompt_shows_applied_guaranteed_score():
    word, ast, sandbox, meaning = sample_materials()
    report = score_report(
        WEIGHTS, 100, word, ast, sandbox, meaning,
        guaranteed_score=60, submission_complete=True,
    )

    prompt = build_comment_prompt(
        word, ast, sandbox, meaning, report["final_score"], report
    )

    assert "保底分：60" in prompt
    assert "可扣分总额：40" in prompt


def test_build_comment_prompt_reports_disabled_guaranteed_score():
    word, ast, sandbox, meaning = sample_materials()
    report = score_report(
        WEIGHTS, 100, word, ast, sandbox, meaning,
        guaranteed_score=60, submission_complete=False,
    )

    prompt = build_comment_prompt(
        word, ast, sandbox, meaning, report["final_score"], report
    )

    assert "保底分：未启用" in prompt


def test_build_comment_prompt_weight_zero_is_explained():
    word = {
        RuleTypeEnum.FORMAT_ERROR: {
            "count": 1,
            DocFormatCheck.FILE_NAMING: {"count": 1, "messages": []},
        }
    }
    report = score_report({RuleTypeEnum.FORMAT_ERROR: 0}, 100, word, {}, {}, {})

    prompt = build_comment_prompt(word, {}, {}, {}, report["final_score"], report)

    assert report["entries"][0]["status"] == "deducted"
    assert report["entries"][0]["deducted_points"] == 0
    assert "权重为 0" in prompt


def test_build_comment_prompt_legacy_strips_contents():
    word, ast, sandbox, meaning = sample_materials()

    prompt = build_comment_prompt(word, ast, sandbox, meaning, 80, None)

    assert "他的得分是80" in prompt
    assert "禁止编造" in prompt
    assert "功能与设计" in prompt
    assert "SECRET_REPORT_BODY" not in prompt
    assert "SECRET_SUMMARY" not in prompt


def test_llm_client_temperature_is_zero():
    assert llm_invoke_module.llm.temperature == 0


@pytest.mark.asyncio
async def test_llm_comment_node_passes_report(monkeypatch):
    captured = {}

    async def fake_comment(*args):
        captured["args"] = args
        return "测试评语"

    monkeypatch.setattr(agent_service, "llm_comment_", fake_comment)
    report = {"final_score": 80, "entries": []}
    state = {
        "word_parsing_return": {},
        "ast_validation_return": {},
        "sandbox_validation_return": {},
        "meaning_validation_return": {},
        "output": {"score": 80, "report": report},
    }

    result = await agent_service.llm_comment(state)

    assert result["llm_comment"] == "测试评语"
    assert captured["args"][4] == 80
    assert captured["args"][5] is report


@pytest.mark.asyncio
async def test_llm_comment_node_without_report_passes_none(monkeypatch):
    captured = {}

    async def fake_comment(*args):
        captured["args"] = args
        return "测试评语"

    monkeypatch.setattr(agent_service, "llm_comment_", fake_comment)
    state = {
        "word_parsing_return": {},
        "ast_validation_return": {},
        "sandbox_validation_return": {},
        "meaning_validation_return": {},
        "output": {"score": 80},
    }

    result = await agent_service.llm_comment(state)

    assert result["llm_comment"] == "测试评语"
    assert captured["args"][5] is None
