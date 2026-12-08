"""把各校验模块的事实映射为统一扣分等级。

校验模块只负责报告发生了什么；本模块负责解释这些事实应该落到哪个
``de_level``。教师权重仍然只决定每条规则最多占总分的多少。

过渡期内，策略仍兼容各模块当前的 ``count`` payload。后续逐条迁移规则时，
只需要替换对应策略，不需要改动通用扣分公式。
"""

from dataclasses import dataclass
from typing import Callable

from automaticgradingagentproject.core.enums.meaning_grade_enum import MeaningGradeEnum
from automaticgradingagentproject.core.enums.rule_type_enum import RuleTypeEnum


@dataclass(frozen=True)
class LevelDecision:
    """一条规则的评分等级决策。"""

    de_level: int | float
    legacy_count: int | float | None = None
    skipped: bool = False
    skip_reason: object | None = None
    grade: MeaningGradeEnum | None = None


@dataclass(frozen=True)
class RuleScorePolicy:
    """规则等级上限和事实映射函数。"""

    max_level: int
    decide: Callable[[dict], LevelDecision]


def _count(payload: dict) -> int | float:
    value = payload.get("count", 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return value


def _count_decision(payload: dict, max_level: int) -> LevelDecision:
    count = _count(payload)
    return LevelDecision(
        de_level=max(0, min(count, max_level)),
        legacy_count=count,
    )


def _chapter_missing_decision(payload: dict) -> LevelDecision:
    """缺失章节数按 0 / 1-2 / 3-4 / 5-6 分档，不再线性映射。"""
    count = _count(payload)
    if count >= 5:
        level = 3
    elif count >= 3:
        level = 2
    elif count >= 1:
        level = 1
    else:
        level = 0
    return LevelDecision(de_level=level, legacy_count=count)


def _running_no_result_decision(payload: dict) -> LevelDecision:
    error_message = payload.get("error_message")
    if payload.get("status") == "skipped" or error_message:
        return LevelDecision(
            de_level=0,
            legacy_count=_count(payload),
            skipped=True,
            skip_reason=error_message,
        )
    return _count_decision(payload, max_level=1)


def _meaning_grade(payload: dict) -> MeaningGradeEnum | None:
    explicit = payload.get("grade")
    if isinstance(explicit, MeaningGradeEnum):
        return explicit
    if isinstance(explicit, str):
        try:
            return MeaningGradeEnum(explicit)
        except ValueError:
            pass

    # 过渡期兼容旧的 ``meaning_a``/``meaning_b``/``meaning_c`` 嵌套结构。
    for grade in MeaningGradeEnum:
        if isinstance(payload.get(grade.value), dict):
            return grade
    return None


def _meaning_decision(payload: dict) -> LevelDecision:
    grade = _meaning_grade(payload)
    error_message = payload.get("error_message")
    skipped = payload.get("status") == "skipped" or bool(error_message)
    if skipped:
        return LevelDecision(
            de_level=0,
            legacy_count=_count(payload),
            skipped=True,
            skip_reason=error_message,
            grade=grade,
        )

    # 新 payload 使用 grade；旧 payload 继续用 count=severity 作为回退。
    level = (
        grade.severity
        if grade is not None
        else max(0, min(_count(payload), 2))
    )
    legacy_count = _count(payload) if "count" in payload else level
    return LevelDecision(
        de_level=level,
        legacy_count=legacy_count,
        grade=grade,
    )


RULE_SCORE_POLICIES: dict[RuleTypeEnum, RuleScorePolicy] = {
    RuleTypeEnum.FORMAT_ERROR: RuleScorePolicy(
        max_level=3,
        decide=lambda payload: _count_decision(payload, max_level=3),
    ),
    RuleTypeEnum.CHAPTER_MISSING: RuleScorePolicy(
        max_level=3,
        decide=_chapter_missing_decision,
    ),
    RuleTypeEnum.AST_ERROR: RuleScorePolicy(
        max_level=4,
        decide=lambda payload: _count_decision(payload, max_level=4),
    ),
    RuleTypeEnum.RUNNING_NO_RESULT: RuleScorePolicy(
        max_level=1,
        decide=_running_no_result_decision,
    ),
    RuleTypeEnum.RUNNING_RESULT_ERROR: RuleScorePolicy(
        max_level=1,
        decide=lambda payload: _count_decision(payload, max_level=1),
    ),
    RuleTypeEnum.MEANING_ANALYSIS: RuleScorePolicy(
        max_level=2,
        decide=_meaning_decision,
    ),
}


def max_level_for(rule: RuleTypeEnum) -> int:
    return RULE_SCORE_POLICIES[rule].max_level


def decide_level(rule: RuleTypeEnum, payload: dict) -> LevelDecision:
    return RULE_SCORE_POLICIES[rule].decide(payload)
