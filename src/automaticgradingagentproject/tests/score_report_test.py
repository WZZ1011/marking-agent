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
    assert report["final_score"] == 69
    assert report["final_score_text"] == "69"
    assert report["total_deduction"] == pytest.approx(10 + 10 / 3 + 7.5 + 10)
    assert report["total_deduction_text"] == "30.83"
    assert report["raw_final_score"] == pytest.approx(100 - report["total_deduction"])
    assert report["raw_final_score_text"] == "69.17"
    assert sum(
        entry["deducted_points"] for entry in report["entries"]
    ) == pytest.approx(report["total_deduction"])

    assert [entry["rule"] for entry in report["entries"]] == [
        rule.value for rule in SCORING_RULE_TYPES
    ]

    entries = entries_by_rule(report)
    for entry in report["entries"]:
        assert entry["applied"] == entry["de_level"]
        assert entry["max_hits"] == entry["max_level"]

    assert entries["format_error"]["status"] == "deducted"
    assert entries["format_error"]["applied"] == 2
    assert entries["format_error"]["de_level"] == 2
    assert entries["format_error"]["max_level"] == 2
    assert entries["format_error"]["deducted_points_text"] == "10"
    assert entries["format_error"]["items"][0]["name"] == "file_naming"

    assert entries["chapter_missing"]["status"] == "deducted"
    assert entries["chapter_missing"]["count"] == 1
    assert entries["chapter_missing"]["de_level"] == 1
    assert entries["chapter_missing"]["max_level"] == 3
    assert entries["chapter_missing"]["deducted_points_text"] == "3.33"
    assert entries["chapter_missing"]["review"]["recovered"] == ["功能与设计"]
    assert entries["chapter_missing"]["note"] == (
        "缺失 1 章；章节复核已恢复：功能与设计"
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


def test_score_report_total_deduction_is_not_reverse_inferred():
    word, ast, sandbox, meaning = sample_materials()
    report = score_report(WEIGHTS, 100, word, ast, sandbox, meaning)

    reverse_value = report["total_score"] - report["final_score"]
    assert report["total_deduction"] != reverse_value
    assert report["total_deduction"] == pytest.approx(
        sum(entry["deducted_points"] for entry in report["entries"])
    )
    assert report["raw_final_score"] == pytest.approx(
        report["total_score"] - report["total_deduction"]
    )
    assert report["final_score"] == 69


def test_score_report_skips_running_result_error_without_testcase():
    sandbox = {
        "have_testcase": False,
        "running_result_error": {
            "count": 1,
            "pass_rate": "0%",
            "average_run_time": "0ms",
        },
    }

    report = score_report(
        {RuleTypeEnum.RUNNING_RESULT_ERROR: 25}, 100, {}, {}, sandbox, {}
    )

    entry = entries_by_rule(report)["running_result_error"]
    assert entry["status"] == "skipped"
    assert entry["de_level"] == 0
    assert entry["deducted_points"] == 0
    assert entry["skip_reason"] == "没有测试用例"
    assert entry["comment_visible"] is False
    assert report["final_score"] == 100


def test_score_report_scores_running_result_error_with_testcase():
    sandbox = {
        "have_testcase": True,
        "running_result_error": {
            "count": 1,
            "pass_rate": "0%",
            "average_run_time": "0ms",
        },
    }

    report = score_report(
        {RuleTypeEnum.RUNNING_RESULT_ERROR: 25}, 100, {}, {}, sandbox, {}
    )

    entry = entries_by_rule(report)["running_result_error"]
    assert entry["status"] == "deducted"
    assert entry["de_level"] == 1
    assert entry["deducted_points_text"] == "25"
    assert report["final_score"] == 75


def test_score_report_no_testcase_hides_only_running_result_error():
    sandbox = {
        "have_testcase": False,
        "running_no_result": {
            "count": 1,
            "compilation_error_message": ["undefined reference to `main'"],
            "error_message": [],
        },
    }

    report = score_report(
        {RuleTypeEnum.RUNNING_NO_RESULT: 20}, 100, {}, {}, sandbox, {}
    )
    entries = entries_by_rule(report)

    compile_entry = entries["running_no_result"]
    assert compile_entry["status"] == "deducted"
    assert compile_entry["deducted_points"] == 20
    assert compile_entry["comment_visible"] is True
    assert compile_entry["comment_label"] == "编译检查"
    assert compile_entry["note"] == "代码未能通过编译"

    result_entry = entries["running_result_error"]
    assert result_entry["status"] == "skipped"
    assert result_entry["deducted_points"] == 0
    assert result_entry["comment_visible"] is False
    assert report["final_score"] == 80

    prompt = build_comment_prompt(
        {}, {}, sandbox, {}, report["final_score"], report
    )
    assert "编译检查：扣 20 分" in prompt
    assert "代码未能通过编译" in prompt
    assert "运行无结果" not in prompt
    assert "运行结果错误" not in prompt


def test_score_report_compile_passed_note():
    sandbox = {
        "have_testcase": False,
        "running_no_result": {
            "count": 0,
            "compilation_error_message": None,
            "error_message": [],
        },
    }

    report = score_report(
        {RuleTypeEnum.RUNNING_NO_RESULT: 20}, 100, {}, {}, sandbox, {}
    )
    entry = entries_by_rule(report)["running_no_result"]

    assert entry["status"] == "ok"
    assert entry["note"] == "代码编译通过"
    assert entry["comment_label"] == "编译检查"

    prompt = build_comment_prompt(
        {}, {}, sandbox, {}, report["final_score"], report
    )
    assert "编译检查：未扣分" in prompt


def test_score_report_guaranteed_score_scales_deduction():
    word, ast, sandbox, meaning = sample_materials()

    report = score_report(
        WEIGHTS, 100, word, ast, sandbox, meaning,
        guaranteed_score=60,
    )

    assert report["guaranteed_score"] == 60
    assert report["guaranteed_score_text"] == "60"
    assert report["deductible_score"] == 40
    assert report["deductible_score_text"] == "40"
    assert report["total_deduction"] == pytest.approx(4 + 4 / 3 + 3 + 4)
    assert report["total_deduction_text"] == "12.33"
    assert report["raw_final_score_text"] == "87.67"
    assert report["final_score"] == 87
    assert sum(
        entry["deducted_points"] for entry in report["entries"]
    ) == pytest.approx(report["total_deduction"])
    assert sum(entry["max_points"] for entry in report["entries"]) == pytest.approx(40)


def test_score_report_cannot_fall_below_guaranteed():
    word, ast, sandbox, meaning = full_deduction_materials()

    report = score_report(
        WEIGHTS, 100, word, ast, sandbox, meaning,
        guaranteed_score=60,
    )

    assert report["guaranteed_score"] == 60
    assert report["deductible_score"] == 40
    assert report["total_deduction"] == 40
    assert report["raw_final_score"] == 60
    assert report["final_score"] == 60
    assert sum(
        entry["deducted_points"] for entry in report["entries"]
    ) == pytest.approx(report["total_deduction"])


@pytest.mark.parametrize("total_score", [0, 50, 60])
def test_score_report_guaranteed_score_requires_total_above_it(total_score):
    word, ast, sandbox, meaning = full_deduction_materials()

    report = score_report(
        WEIGHTS, total_score, word, ast, sandbox, meaning,
        guaranteed_score=60,
    )

    assert report["guaranteed_score"] == 0
    assert report["deductible_score"] == total_score


def test_score_report_negative_guaranteed_score_is_ignored():
    report = score_report(
        WEIGHTS, 100, {}, {}, {}, {},
        guaranteed_score=-5,
    )

    assert report["guaranteed_score"] == 0
    assert report["deductible_score"] == 100


def test_score_report_oversized_guaranteed_score_is_ignored():
    report = score_report(
        WEIGHTS, 100, {}, {}, {}, {},
        guaranteed_score=999,
    )

    assert report["guaranteed_score"] == 0
    assert report["deductible_score"] == 100


def test_score_passes_guaranteed_arguments():
    word, ast, sandbox, meaning = full_deduction_materials()

    result = score_(
        WEIGHTS, 100, word, ast, sandbox, meaning,
        guaranteed_score=60,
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
        # max_level=2 后，为了让“累计扣分恰好越过整数”的浮点漂移场景仍然成立，
        # 用 10/3 的权重让 1 级扣分仍为 5/3。
        RuleTypeEnum.FORMAT_ERROR: 10 / 3,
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
    assert report["total_deduction"] == pytest.approx(60)
    assert report["total_deduction_text"] == "60"
    assert report["raw_final_score"] == pytest.approx(40)
    assert report["raw_final_score_text"] == "40"
    assert sum(
        entry["deducted_points"] for entry in report["entries"]
    ) == pytest.approx(report["total_deduction"])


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
        assert entry["note"] == f"缺失 {count} 章"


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
    assert entry["note"].startswith("缺失 4 章")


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

    assert "实际扣分合计：30.83" in prompt
    assert "未取整得分：69.17" in prompt
    assert "最终得分：69" in prompt
    assert "不得用总分减最终得分反推扣分合计" in prompt
    assert "格式错误：扣 10 分" in prompt
    assert "章节缺失：扣 3.33 分" in prompt
    assert "未参与评分" in prompt
    assert "不得自行计算" in prompt
    assert "章节复核已恢复" in prompt
    assert "缺失章节：总结" in prompt
    assert "功能与设计" in prompt
    assert "缺失 1 章" in prompt
    assert "计分方式：" not in prompt
    assert "等级上限 2" not in prompt
    assert "按 2 级计扣" not in prompt
    assert "SECRET_REPORT_BODY" not in prompt
    assert "SECRET_SUMMARY" not in prompt


def test_build_comment_prompt_shows_applied_guaranteed_score():
    word, ast, sandbox, meaning = sample_materials()
    report = score_report(
        WEIGHTS, 100, word, ast, sandbox, meaning,
        guaranteed_score=60,
    )

    prompt = build_comment_prompt(
        word, ast, sandbox, meaning, report["final_score"], report
    )

    assert "保底分：60" in prompt
    assert "可扣分总额：40" in prompt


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


def test_build_comment_prompt_lists_internal_term_glossary():
    word, ast, sandbox, meaning = sample_materials()
    report = score_report(WEIGHTS, 100, word, ast, sandbox, meaning)

    prompt = build_comment_prompt(
        word, ast, sandbox, meaning, report["final_score"], report
    )

    assert "【术语对照（内部标识只用于对账，禁止出现在评语中）】" in prompt
    assert "- file_naming = 文件命名（学号-姓名）" in prompt
    assert "禁止照抄" in prompt
    # AST 子项在详情里直接给中文事实，不再出现在术语对照中。
    assert "要求未满足：未检测到自行实现的堆排序" in prompt
    assert (
        "禁止项命中：调用了标准库排序函数（如 std::sort、qsort），共 1 处"
        in prompt
    )
    assert "topic1.no_std_sort" not in prompt
    assert "topic1.require_self_heap_sort" not in prompt


def test_build_comment_prompt_requirement_miss_is_not_forbidden_use():
    ast = {
        RuleTypeEnum.AST_ERROR.value: {
            "count": 2,
            "topic3.require_self_quick_sort": {"count": 1},
            "topic3.require_self_merge_sort": {"count": 1},
        }
    }
    report = score_report({RuleTypeEnum.AST_ERROR: 15}, 100, {}, ast, {}, {})

    prompt = build_comment_prompt({}, ast, {}, {}, report["final_score"], report)

    assert "要求未满足：未检测到自行实现的快速排序" in prompt
    assert "要求未满足：未检测到自行实现的归并排序" in prompt
    assert "禁止项命中：调用了" not in prompt
    assert "禁止调用系统排序函数" not in prompt
    assert "topic3." not in prompt


def test_build_comment_prompt_groups_ast_items_by_topic():
    ast = {
        RuleTypeEnum.AST_ERROR.value: {
            "count": 2,
            "topic1.no_std_sort": {"count": 2},
            "topic3.require_self_quick_sort": {"count": 1},
        }
    }
    report = score_report({RuleTypeEnum.AST_ERROR: 15}, 100, {}, ast, {}, {})

    prompt = build_comment_prompt({}, ast, {}, {}, report["final_score"], report)

    assert "专题一（线性表与排序）：" in prompt
    assert "专题三（图、Dijkstra 与排序）：" in prompt
    assert "共 2 处" in prompt
    assert prompt.index("专题一（线性表与排序）：") < prompt.index(
        "要求未满足：未检测到自行实现的快速排序"
    )


def test_build_comment_prompt_omits_zero_count_details():
    word = {
        RuleTypeEnum.FORMAT_ERROR: {
            "count": 0,
            DocFormatCheck.FILE_NAMING: {"count": 0, "messages": []},
            DocFormatCheck.LINE_SPACING: {"count": 0, "messages": []},
            DocFormatCheck.PAGE_NUMBER_FORMAT: {"count": 0, "messages": []},
        }
    }
    ast = {
        RuleTypeEnum.AST_ERROR.value: {
            "count": 0,
            "topic1.no_std_sort": {"count": 0},
        }
    }
    weights = {RuleTypeEnum.FORMAT_ERROR: 10, RuleTypeEnum.AST_ERROR: 10}
    report = score_report(weights, 100, word, ast, {}, {})

    prompt = build_comment_prompt(word, ast, {}, {}, report["final_score"], report)

    assert "×0" not in prompt
    assert "【术语对照（内部标识只用于对账，禁止出现在评语中）】" not in prompt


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


MEANING_EVIDENCE = [
    {
        "chapter": "调试与测试",
        "quote": "测试全部通过",
        "issue": "与功能代码章节未实现该功能矛盾",
    }
]


def test_score_report_carries_meaning_evidence():
    meaning = {
        RuleTypeEnum.MEANING_ANALYSIS.value: {
            "status": "evaluated",
            "grade": MeaningGradeEnum.B.value,
            "evidence": MEANING_EVIDENCE,
        }
    }
    plain = {
        RuleTypeEnum.MEANING_ANALYSIS.value: {
            "status": "evaluated",
            "grade": MeaningGradeEnum.B.value,
        }
    }
    weights = {RuleTypeEnum.MEANING_ANALYSIS: 20}

    report = score_report(weights, 100, {}, {}, {}, meaning)
    baseline = score_report(weights, 100, {}, {}, {}, plain)

    entry = entries_by_rule(report)["meaning_analysis"]
    baseline_entry = entries_by_rule(baseline)["meaning_analysis"]

    assert entry["details"]["evidence"] == MEANING_EVIDENCE
    # 证据只透传给评语，不改变评分口径。
    assert entry["grade"] == baseline_entry["grade"] == "B"
    assert entry["de_level"] == baseline_entry["de_level"] == 1
    assert entry["deducted_points"] == baseline_entry["deducted_points"]
    assert report["final_score"] == baseline["final_score"]


def test_score_report_meaning_without_evidence_key():
    meaning = {
        RuleTypeEnum.MEANING_ANALYSIS.value: {
            "status": "evaluated",
            "grade": MeaningGradeEnum.B.value,
        }
    }

    report = score_report(
        {RuleTypeEnum.MEANING_ANALYSIS: 20}, 100, {}, {}, {}, meaning
    )

    entry = entries_by_rule(report)["meaning_analysis"]
    assert entry["details"]["evidence"] == []
    assert entry["de_level"] == 1


def test_build_comment_prompt_renders_meaning_evidence():
    meaning = {
        RuleTypeEnum.MEANING_ANALYSIS.value: {
            "status": "evaluated",
            "grade": MeaningGradeEnum.B.value,
            "evidence": MEANING_EVIDENCE,
        }
    }
    report = score_report(
        {RuleTypeEnum.MEANING_ANALYSIS: 20}, 100, {}, {}, {}, meaning
    )

    prompt = build_comment_prompt({}, {}, {}, meaning, report["final_score"], report)

    assert (
        "   证据：调试与测试：「测试全部通过」——与功能代码章节未实现该功能矛盾"
        in prompt
    )
    assert "必须引用【证据】行给出的章节名与原文片段" in prompt
    assert "不得只写“章节之间存在逻辑不自洽”" in prompt


def test_build_comment_prompt_omits_evidence_lines_when_absent():
    meaning = {
        RuleTypeEnum.MEANING_ANALYSIS.value: {
            "status": "evaluated",
            "grade": MeaningGradeEnum.B.value,
        }
    }
    report = score_report(
        {RuleTypeEnum.MEANING_ANALYSIS: 20}, 100, {}, {}, {}, meaning
    )

    prompt = build_comment_prompt({}, {}, {}, meaning, report["final_score"], report)

    assert "证据：" not in prompt
