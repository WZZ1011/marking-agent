import math
import re
import unicodedata

from automaticgradingagentproject.core.enums.format_error_enum import DocFormatCheck
from automaticgradingagentproject.core.enums.meaning_grade_enum import MeaningGradeEnum
from automaticgradingagentproject.core.enums.rule_type_enum import RuleTypeEnum
from automaticgradingagentproject.core.score.rule_types import (
    RULE_TYPE_META,
    SCORING_RULE_TYPES,
)
from automaticgradingagentproject.core.score.score_policy import (
    decide_level,
    max_level_for,
)

_FORMAT_CHECK_LABELS = {
    DocFormatCheck.LINE_SPACING.value: "行间距",
    DocFormatCheck.PAGE_NUMBER_FORMAT.value: "页码格式",
}

_MEANING_GRADES: dict[str, tuple[str, int, str]] = {
    MeaningGradeEnum.A.value: ("A", 0, "逻辑自洽，且与代码/测试反馈一致"),
    MeaningGradeEnum.B.value: ("B", 1, "逻辑自洽，但与代码/测试反馈存在矛盾"),
    MeaningGradeEnum.C.value: ("C", 2, "章节之间存在逻辑不自洽"),
}

_FINAL_SCORE_PATTERNS = (
    re.compile(r"最终得分\s*(?:为|是)?\s*[:：]?\s*(\d+(?:\.\d+)?)"),
    re.compile(r"总得分\s*(?:为|是)?\s*[:：]?\s*(\d+(?:\.\d+)?)"),
    re.compile(r"(?:^|[\s，,。；;])得分\s*(?:为|是)?\s*[:：]?\s*(\d+(?:\.\d+)?)"),
)


def parse_final_score(comment: str | None) -> float | None:
    """从 AI 评语中解析「最终得分」。

    只用于迁移前的历史行：这些行有 ai_comment 但没有 ai_score。
    解析不到时返回 None，调用方应保留当前分数，不能用猜测值覆盖。
    """
    if not comment:
        return None

    text = unicodedata.normalize("NFKC", comment).replace(" ", " ")
    for pattern in _FINAL_SCORE_PATTERNS:
        matched = pattern.search(text)
        if matched is None:
            continue
        try:
            return float(matched.group(1))
        except ValueError:
            continue
    return None


def _weight_percent(weight: dict, rule_type: RuleTypeEnum) -> float:
    """读取百分数权重，兼容以枚举或枚举值作为 key 的字典。"""
    value = weight.get(rule_type)
    if value is None:
        value = weight.get(rule_type.value, 0)
    return value or 0


def calculation_deduction(deduction: float, de_level: int | float, max_level: int,
                          score_proportion: float):
    if max_level <= 0:
        return deduction
    unit_penalty = score_proportion / max_level
    applied_level = max(0, min(de_level, max_level))
    return deduction + applied_level * unit_penalty


def _format_points(value: float | int | None) -> str:
    """把分值格式化为人类可读文本，最多保留两位小数。"""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "0"
    rounded = round(float(value), 2)
    if abs(rounded - round(rounded)) < 1e-9:
        return str(int(round(rounded)))
    return f"{rounded:.2f}".rstrip("0").rstrip(".")


_SCORE_EPSILON = 1e-9

# 全局保底分：总分高于该值时，扣分只在此分值以上的范围内分摊。
GUARANTEED_SCORE = 60


def _effective_guaranteed(guaranteed_score: int, total_score: int) -> int:
    """计算本次实际生效的保底分。

    总分不高于保底分（或保底值为负数/异常大）时关闭保底，避免出现负的
    可扣分总额。正常情况下专题总分由配置校验保证大于
    ``GUARANTEED_SCORE``。
    """
    guaranteed = max(0, int(guaranteed_score))
    if total_score <= guaranteed:
        return 0
    return guaranteed


def _floored_final_score(total_score: int, deduction: float) -> int:
    """AI 最终得分向下取整，并用 epsilon 吸收浮点累加误差。"""
    raw = total_score - deduction
    # 先 clamp 再取整：扣分超过总分得 0，负扣分不会超过满分。
    clamped = min(float(total_score), max(0.0, raw))
    return min(total_score, math.floor(clamped + _SCORE_EPSILON))


def _as_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return [str(value)]


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "；".join(str(item) for item in value)
    return str(value)


def _truncate(value: object, limit: int = 300) -> str:
    text = _as_text(value)
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def _format_items(payload: dict) -> list[dict]:
    items = []
    for key, value in payload.items():
        if key in ("count", "messages", "review") or not isinstance(value, dict):
            continue
        raw = str(getattr(key, "value", key))
        items.append({
            "name": _FORMAT_CHECK_LABELS.get(raw, raw),
            "count": value.get("count", 0),
            "messages": _as_list(value.get("messages")),
        })
    return items


def _ast_items(payload: dict) -> list[dict]:
    items = []
    for key, value in payload.items():
        if key == "count" or not isinstance(value, dict):
            continue
        raw = str(getattr(key, "value", key))
        items.append({"name": raw, "count": value.get("count", 0)})
    return items


def _chapter_items(payload: dict) -> list[dict]:
    missing = payload.get("missing")
    if not isinstance(missing, list):
        return []
    return [
        {"name": str(name), "count": 1}
        for name in missing
        if isinstance(name, str) and name.strip()
    ]


def _chapter_missing_note(count: int | float,
                          review: dict | None = None) -> str:
    """章节缺失按分档扣分；说明只保留学生可读的事实，不暴露内部等级。"""
    if count <= 0:
        note = "未发现缺失章节"
    else:
        note = f"缺失 {_format_points(count)} 章"
    if isinstance(review, dict):
        recovered = review.get("recovered")
        if isinstance(recovered, list) and recovered:
            note += f"；章节复核已恢复：{'、'.join(map(str, recovered))}"
        error_message = review.get("error_message")
        if error_message:
            note += f"；章节复核未完成：{_truncate(error_message)}"
    return note


def _base_entry(rule: RuleTypeEnum, weight: dict,
                deductible_score: float) -> dict:
    meta = RULE_TYPE_META.get(rule, {})
    max_level = max_level_for(rule)
    weight_percent = _weight_percent(weight, rule)
    max_points = weight_percent / 100 * deductible_score
    unit_points = max_points / max_level if max_level else 0
    return {
        #身份
        "rule": rule.value,
        "label": meta.get("label", rule.value),
        # 学生向名称：默认与模块名一致，评分模块可按上下文覆盖（如编译检查）。
        "comment_label": meta.get("label", rule.value),
        "description": meta.get("description", ""),

        "count": None,
        "status": "unavailable",
        "de_level": 0,
        "applied": 0,
        "max_level": max_level,
        "max_hits": max_level,
        "weight_percent": weight_percent,
        "max_points": max_points,
        "unit_points": unit_points,
        "unit_points_text": _format_points(unit_points),
        "deducted_points": 0,
        "deducted_points_text": "0",
        "note": "未提供该模块结果，不参与评分",
        "items": [],
        "messages": [],
        "review": None,
        "skip_reason": None,
        "details": {},
        "grade": None,
        "checked": None,
        # False 表示该条目只参与计分对账，不进入学生评语。
        "comment_visible": True,
    }


def _format_note(rule: RuleTypeEnum, count: int | float, applied: int,
                 skipped: bool = False) -> str:
    max_level = max_level_for(rule)
    if skipped:
        return "基础设施错误，不扣学生分"
    if applied <= 0:
        return "未发现该模块错误"
    if count > max_level:
        return f"共 {count} 项，达到上限，按 {max_level} 项扣分"
    return f"共 {count} 项，未超过上限 {max_level} 项"


def _compile_note(count: int | float) -> str:
    """无测试用例时沙箱只做编译检查，说明只描述编译结果。"""
    return "代码未能通过编译" if count > 0 else "代码编译通过"


def score_report(
    weight: dict,
    total_score: int,
    word_parsing_return: dict,
    ast_validation_return: dict,
    sandbox_validation_return: dict,
    meaning_validation_return: dict,
    *,
    guaranteed_score: int = 0,
    is_placeholder: bool = False,
) -> dict:
    """按与 ``score_`` 完全相同的顺序计算分数，并旁路记录逐项扣分。

    ``score_`` 的浮点累加顺序必须保持不变：不同顺序相加可能产生末位差异。
    因此这里复刻原来的四段遍历，只额外记录每次 ``calculation_deduction``
    调用前后的差值。逐项扣分与扣分合计保留未取整值，``total_deduction``
    等于逐项扣分之和；``raw_final_score = total_score - total_deduction``；
    ``final_score`` 是展示分，等于 ``raw_final_score`` 经 clamp 后向下取整
    （epsilon 吸收浮点误差），不再由展示分反推扣分合计。

    只要总分高于保底分，各规则就只在 ``total_score - effective_guaranteed``
    的范围内分摊扣分；总分不高于保底分时，保底不生效。

    ``is_placeholder`` 为 True 时，代码类规则（AST / 编译 / 运行）直接按
    满额扣分，note 写"未提交源码"，而不是伪装成编译错误或基础设施异常。
    文档类与语义类仍按正常 payload 批阅。
    """
    effective_guaranteed = _effective_guaranteed(guaranteed_score, total_score)
    deductible_score = total_score - effective_guaranteed

    entries: dict[RuleTypeEnum, dict] = {}
    deduction = 0
    # 沙箱是否带测试用例；字段缺失（旧 payload）时为 None，保持旧口径。
    have_testcase = (
        sandbox_validation_return.get("have_testcase")
        if isinstance(sandbox_validation_return, dict) else None
    )

    def entry_for(rule: RuleTypeEnum) -> dict:
        if rule not in entries:
            entries[rule] = _base_entry(rule, weight, deductible_score)
        return entries[rule]

    def record(rule: RuleTypeEnum, payload: dict, level: int | float, *,
               status: str, note: str, items: list[dict] | None = None,
               messages: list[str] | None = None, review: dict | None = None,
               skip_reason: str | None = None, details: dict | None = None,
               grade: str | None = None, checked: object = None,
               legacy_count: int | float | None = None,
               comment_visible: bool = True) -> None:
        nonlocal deduction
        entry = entry_for(rule)
        entry["count"] = (
            payload.get("count", 0) if legacy_count is None else legacy_count
        )
        entry["status"] = status
        entry["de_level"] = 0 if status == "skipped" else level
        # ``applied`` 是过渡期兼容字段，与新的等级字段保持同步。
        entry["applied"] = entry["de_level"]
        entry["note"] = note
        entry["items"] = items or []
        entry["messages"] = messages or []
        entry["review"] = review
        entry["skip_reason"] = skip_reason
        entry["details"] = details or {}
        entry["grade"] = grade
        entry["checked"] = checked
        entry["comment_visible"] = comment_visible

        before = deduction
        if status != "skipped":
            deduction = calculation_deduction(
                deduction, level, entry["max_level"], entry["max_points"]
            )
        entry["deducted_points"] = deduction - before
        entry["deducted_points_text"] = _format_points(entry["deducted_points"])

    # 占位源码：代码类规则直接按满额扣分，不依赖 payload 里的 error_message。
    # 文档类（FORMAT_ERROR / CHAPTER_MISSING）与语义类（MEANING_ANALYSIS）
    # 仍按正常 payload 批阅。
    if is_placeholder:
        for rule in (
            RuleTypeEnum.AST_ERROR,
            RuleTypeEnum.RUNNING_NO_RESULT,
            RuleTypeEnum.RUNNING_RESULT_ERROR,
        ):
            entry = entry_for(rule)
            record(
                rule, {}, entry["max_level"],
                status="deducted",
                note="未提交源码",
            )

    # 与 score_ 相同的遍历顺序：word -> ast -> sandbox -> meaning。
    if isinstance(word_parsing_return, dict):
        for key, value in word_parsing_return.items():
            if key == RuleTypeEnum.FORMAT_ERROR and isinstance(value, dict):
                decision = decide_level(RuleTypeEnum.FORMAT_ERROR, value)
                record(
                    RuleTypeEnum.FORMAT_ERROR, value, decision.de_level,
                    status="deducted" if decision.de_level > 0 else "ok",
                    note=_format_note(
                        RuleTypeEnum.FORMAT_ERROR,
                        decision.legacy_count or 0,
                        decision.de_level,
                    ),
                    items=_format_items(value),
                    messages=_as_list(value.get("messages")),
                    legacy_count=decision.legacy_count,
                )
            elif key == RuleTypeEnum.CHAPTER_MISSING and isinstance(value, dict):
                decision = decide_level(RuleTypeEnum.CHAPTER_MISSING, value)
                raw_review = value.get("review")
                review = raw_review if isinstance(raw_review, dict) else None
                record(
                    RuleTypeEnum.CHAPTER_MISSING, value, decision.de_level,
                    status="deducted" if decision.de_level > 0 else "ok",
                    note=_chapter_missing_note(
                        decision.legacy_count or 0,
                        review,
                    ),
                    items=_chapter_items(value),
                    messages=_as_list(value.get("messages")),
                    review=review,
                    legacy_count=decision.legacy_count,
                )
    if isinstance(ast_validation_return, dict):
        for key, value in ast_validation_return.items():
            # 占位源码的 AST_ERROR 已在前面按满额扣分，跳过正常遍历避免覆盖。
            if is_placeholder and key == RuleTypeEnum.AST_ERROR:
                continue
            if key == RuleTypeEnum.AST_ERROR and isinstance(value, dict):
                decision = decide_level(RuleTypeEnum.AST_ERROR, value)
                record(
                    RuleTypeEnum.AST_ERROR, value, decision.de_level,
                    status="deducted" if decision.de_level > 0 else "ok",
                    note=_format_note(
                        RuleTypeEnum.AST_ERROR,
                        decision.legacy_count or 0,
                        decision.de_level,
                    ),
                    items=_ast_items(value),
                    legacy_count=decision.legacy_count,
                )

    if isinstance(sandbox_validation_return, dict):
        # 底层契约：无测试用例时 running_result_error 节点本应缺失；
        # 这里只防御"声明无用例却仍带节点"的自相矛盾 payload。
        # 字段缺失或非 False 时保持旧口径，按 count 正常计分。
        for key, value in sandbox_validation_return.items():
            if not isinstance(value, dict):
                continue
            # 占位源码的代码类规则已在前面按满额扣分，跳过正常遍历避免覆盖。
            if is_placeholder and key in (
                RuleTypeEnum.RUNNING_NO_RESULT,
                RuleTypeEnum.RUNNING_RESULT_ERROR,
            ):
                continue
            if key == RuleTypeEnum.RUNNING_NO_RESULT:
                decision = decide_level(RuleTypeEnum.RUNNING_NO_RESULT, value)
                # skipped 与正常分支共用同一份 details，只构造一次。
                details = {
                    "compilation_error_message": _truncate(
                        value.get("compilation_error_message")
                    ),
                    "error_message": _as_text(value.get("error_message")),
                }
                if have_testcase:
                    # 有测试用例分支暂不实现：整条规则不参与评分，避免沿用无测试
                    # 用例的 count 口径误扣（此时编译失败也暂不扣分）。
                    record(
                        RuleTypeEnum.RUNNING_NO_RESULT, value, 0,
                        status="skipped",
                        note="检测到测试用例，该分支尚未实现，本模块暂不参与评分",
                        skip_reason="有测试用例分支尚未实现",
                        details=details,
                        legacy_count=decision.legacy_count,
                    )
                elif decision.skipped:
                    record(
                        RuleTypeEnum.RUNNING_NO_RESULT, value, 0,
                        status="skipped",
                        note="沙箱基础设施/契约异常，本模块不参与评分、不扣学生分",
                        skip_reason=_as_text(decision.skip_reason),
                        details=details,
                        legacy_count=decision.legacy_count,
                    )
                else:
                    record(
                        RuleTypeEnum.RUNNING_NO_RESULT, value, decision.de_level,
                        status="deducted" if decision.de_level > 0 else "ok",
                        note=(
                            _compile_note(decision.legacy_count or 0)
                            if have_testcase is False
                            else _format_note(
                                RuleTypeEnum.RUNNING_NO_RESULT,
                                decision.legacy_count or 0,
                                decision.de_level,
                            )
                        ),
                        details=details,
                        legacy_count=decision.legacy_count,
                    )
            elif key == RuleTypeEnum.RUNNING_RESULT_ERROR:
                if have_testcase is False:
                    record(
                        RuleTypeEnum.RUNNING_RESULT_ERROR, value, 0,
                        status="skipped",
                        note="没有测试用例，本模块不参与评分",
                        skip_reason="没有测试用例",
                        comment_visible=False,
                    )
                else:
                    decision = decide_level(RuleTypeEnum.RUNNING_RESULT_ERROR, value)
                    record(
                        RuleTypeEnum.RUNNING_RESULT_ERROR, value, decision.de_level,
                        status="deducted" if decision.de_level > 0 else "ok",
                        note=f"共 {decision.legacy_count or 0} 项结果与预期不符",
                        details={
                            "pass_rate": value.get("pass_rate"),
                            "average_run_time": value.get("average_run_time"),
                        },
                        legacy_count=decision.legacy_count,
                    )

    if isinstance(meaning_validation_return, dict):
        for key, value in meaning_validation_return.items():
            if key == RuleTypeEnum.MEANING_ANALYSIS and isinstance(value, dict):
                decision = decide_level(RuleTypeEnum.MEANING_ANALYSIS, value)
                # grade_info / grade_note 是查表派生的展示数据，不是 decision 的别名。
                grade_info = (
                    _MEANING_GRADES.get(decision.grade.value)
                    if decision.grade else None
                )
                grade_note = grade_info[2] if grade_info else "语义档位无法识别"
                # 证据已在 LLM 边界完成章节与原文校验，这里只透传给评语使用。
                raw_evidence = value.get("evidence")
                evidence = raw_evidence if isinstance(raw_evidence, list) else []
                if decision.skipped:
                    record(
                        RuleTypeEnum.MEANING_ANALYSIS, value, 0,
                        status="skipped",
                        note=(
                            "语义分析未参与评分："
                            f"{_truncate(decision.skip_reason or '未返回可用结果')}"
                        ),
                        skip_reason=_as_text(decision.skip_reason),
                        grade=grade_info[0] if grade_info else None,
                        legacy_count=decision.legacy_count,
                    )
                else:
                    record(
                        RuleTypeEnum.MEANING_ANALYSIS, value, decision.de_level,
                        status="deducted" if decision.de_level > 0 else "ok",
                        note=(
                            f"{grade_info[0] if grade_info else '?'} 档：{grade_note}"
                        ),
                        items=(
                            [{"name": grade_info[0], "count": 1,
                              "label": f"{grade_info[0]} 档"}]
                            if grade_info else []
                        ),
                        details={"evidence": evidence},
                        grade=grade_info[0] if grade_info else None,
                        legacy_count=decision.legacy_count,
                    )

    # 没有上报的规则补占位条目，避免评语把缺失模块当成满分。
    for rule in SCORING_RULE_TYPES:
        entry = entry_for(rule)
        # 占位源码时代码类规则已在前面按满额扣分，跳过此处的 skipped 覆盖。
        if is_placeholder:
            continue
        if have_testcase is False and rule == RuleTypeEnum.RUNNING_RESULT_ERROR:
            # 没有测试用例时该规则恒不参与评分，也不应出现在评语里。
            entry["status"] = "skipped"
            entry["de_level"] = 0
            entry["applied"] = 0
            entry["note"] = "没有测试用例，本模块不参与评分"
            entry["skip_reason"] = "没有测试用例"
            entry["comment_visible"] = False

    if have_testcase is False:
        # 无测试用例时沙箱只做编译检查，学生看到的名字应更直观。
        compile_entry = entries.get(RuleTypeEnum.RUNNING_NO_RESULT)
        if compile_entry is not None:
            compile_entry["comment_label"] = "编译检查"

    ordered_entries = [entries[rule] for rule in SCORING_RULE_TYPES]
    # 扣分合计保留未取整的真实扣分，等于逐项扣分之和，不再从展示分反推。
    total_deduction = deduction
    raw_final_score = total_score - total_deduction
    # 最终得分是面向学生的整数展示分：未取整得分 clamp 后向下取整。
    final_score = _floored_final_score(total_score, total_deduction)

    contents = (
        word_parsing_return.get("contents")
        if isinstance(word_parsing_return, dict) else None
    )
    chapters = [str(key) for key in contents] if isinstance(contents, dict) else []

    return {
        "total_score": total_score,
        "guaranteed_score": effective_guaranteed,
        "guaranteed_score_text": _format_points(effective_guaranteed),
        "deductible_score": deductible_score,
        "deductible_score_text": _format_points(deductible_score),
        "total_deduction": total_deduction,
        "total_deduction_text": _format_points(total_deduction),
        "raw_final_score": raw_final_score,
        "raw_final_score_text": _format_points(raw_final_score),
        "final_score": final_score,
        "final_score_text": _format_points(final_score),
        "chapters": chapters,
        "entries": ordered_entries,
        "is_placeholder": is_placeholder,
    }


def score_(weight: dict, total_score: int, word_parsing_return: dict,
           ast_validation_return: dict, sandbox_validation_return: dict,
           meaning_validation_return: dict, *, guaranteed_score: int = 0):
    return score_report(
        weight, total_score, word_parsing_return, ast_validation_return,
        sandbox_validation_return, meaning_validation_return,
        guaranteed_score=guaranteed_score,
    )["final_score"]
