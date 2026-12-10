import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from automaticgradingagentproject.api.markingapi import insert_rule
from automaticgradingagentproject.core.database import Base
from automaticgradingagentproject.core.enums.rule_type_enum import RuleTypeEnum
from automaticgradingagentproject.core.graph_start_imformation import get_teacher_config
from automaticgradingagentproject.core.score.rule_types import (
    ALLOWED_RULE_TYPE_VALUES,
    RULE_TYPE_META,
    SCORING_RULE_TYPES,
    SYSTEM_RULE_NAMES,
    normalize_rule_type,
    rule_type_items,
    validate_rule_weights,
)
from automaticgradingagentproject.models.marking import Rule, Topic
from automaticgradingagentproject.schemas.markingschemas import (
    InsertTopicRequest,
    InsertTopicRuleRequest,
    UpdateTopicRequest,
)
from automaticgradingagentproject.services import marking_service

EXPECTED_SCORING = (
    RuleTypeEnum.FORMAT_ERROR,
    RuleTypeEnum.CHAPTER_MISSING,
    RuleTypeEnum.AST_ERROR,
    RuleTypeEnum.RUNNING_NO_RESULT,
    RuleTypeEnum.RUNNING_RESULT_ERROR,
    RuleTypeEnum.MEANING_ANALYSIS,
)


def test_scoring_rule_types_exclude_report_code():
    assert SCORING_RULE_TYPES == EXPECTED_SCORING
    assert ALLOWED_RULE_TYPE_VALUES == {
        rule.value for rule in EXPECTED_SCORING
    }

    items = rule_type_items()
    assert [item["value"] for item in items] == [
        rule.value for rule in EXPECTED_SCORING
    ]
    assert "report_code_match" not in {item["value"] for item in items}


def test_metadata_and_system_names_keep_report_code():
    assert len(RULE_TYPE_META) == 7
    assert RuleTypeEnum.REPORT_CODE_MATCH in RULE_TYPE_META
    assert "report_code_match" in SYSTEM_RULE_NAMES


def test_normalize_rule_type_rejects_report_code():
    assert normalize_rule_type("format_error") == "format_error"
    with pytest.raises(ValueError):
        normalize_rule_type("report_code_match")


def test_validate_rule_weights_uses_six_scoring_rules():
    weights = {
        RuleTypeEnum.FORMAT_ERROR: 10,
        RuleTypeEnum.CHAPTER_MISSING: 10,
        RuleTypeEnum.AST_ERROR: 25,
        RuleTypeEnum.RUNNING_NO_RESULT: 20,
        RuleTypeEnum.RUNNING_RESULT_ERROR: 25,
        RuleTypeEnum.MEANING_ANALYSIS: 10,
    }
    validate_rule_weights(weights)

    # 旧调用方即使还带着 report_code_match，也只按 6 条评分规则求和。
    validate_rule_weights({**weights, RuleTypeEnum.REPORT_CODE_MATCH: 10})

    with pytest.raises(ValueError):
        validate_rule_weights({
            rule_type: weight
            for rule_type, weight in weights.items()
            if rule_type is not RuleTypeEnum.MEANING_ANALYSIS
        })

    with pytest.raises(ValueError):
        validate_rule_weights({**weights, RuleTypeEnum.FORMAT_ERROR: 0})


def test_insert_topic_seeds_six_scoring_rules():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            topic = marking_service.insert_topic(db, "topic1", "d", 100)
            names = set(db.scalars(
                select(Rule.name).where(Rule.topic_id == topic.id)
            ).all())
            assert names == {rule.value for rule in EXPECTED_SCORING}
            assert "report_code_match" not in names
    finally:
        engine.dispose()


def _topic_with_weights(db: Session, values=(10, 10, 25, 20, 25, 10)):
    topic = marking_service.insert_topic(db, "topic1", "d", 100)
    rules = {
        rule.name: rule
        for rule in db.scalars(
            select(Rule).where(Rule.topic_id == topic.id)
        ).all()
    }
    for rule_type, value in zip(EXPECTED_SCORING, values):
        rules[rule_type.value].weight = value
    db.commit()
    return topic


def test_insert_rule_rejects_report_code_with_400():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            request = InsertTopicRuleRequest(
                name=RuleTypeEnum.REPORT_CODE_MATCH,
                description="x",
                weight=10,
                topic_id=1,
            )
            with pytest.raises(HTTPException) as exc_info:
                insert_rule(request, db, None)
            assert exc_info.value.status_code == 400
    finally:
        engine.dispose()


def test_legacy_report_code_row_is_hidden_from_teacher_config():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db)
            # 旧开发库里可能残留的 RCM 行：权重不参与 6 条评分规则的合计。
            db.add(Rule(
                name="report_code_match",
                description="旧规则",
                weight=10,
                topic_id=topic.id,
            ))
            db.commit()

            config = get_teacher_config(db, topic.id)
            assert set(config["weights"]) == set(EXPECTED_SCORING)
            assert sum(config["weights"].values()) == 100

            items = marking_service.get_topic_all_rule(
                db, topic_id=topic.id
            )["items"]
            assert {rule.name for rule in items} == {
                rule.value for rule in EXPECTED_SCORING
            }
    finally:
        engine.dispose()


def test_legacy_report_code_row_does_not_fill_missing_weight():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            topic = _topic_with_weights(db, values=(10, 10, 15, 20, 25, 10))
            db.add(Rule(
                name="report_code_match",
                description="旧规则",
                weight=10,
                topic_id=topic.id,
            ))
            db.commit()

            with pytest.raises(ValueError, match="当前为 90"):
                get_teacher_config(db, topic.id)
    finally:
        engine.dispose()


@pytest.mark.parametrize("total_score", [0, 50, 60])
def test_insert_topic_request_requires_total_above_guaranteed(total_score):
    with pytest.raises(ValidationError):
        InsertTopicRequest(name="topic1", total_score=total_score)


def test_insert_topic_request_accepts_total_above_guaranteed():
    request = InsertTopicRequest(name="topic1", total_score=61)
    assert request.total_score == 61


@pytest.mark.parametrize("total_score", [0, 50, 60])
def test_update_topic_request_rejects_total_not_above_guaranteed(total_score):
    with pytest.raises(ValidationError):
        UpdateTopicRequest(total_score=total_score)


@pytest.mark.parametrize("total_score", [None, 0, 50, 60])
def test_insert_topic_service_rejects_total_not_above_guaranteed(total_score):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            with pytest.raises(ValueError, match="60"):
                marking_service.insert_topic(
                    db, "topic1", "d", total_score
                )
    finally:
        engine.dispose()


def test_update_topic_service_rejects_total_not_above_guaranteed():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            topic = marking_service.insert_topic(db, "topic1", "d", 100)

            with pytest.raises(ValueError, match="60"):
                marking_service.update_topic(db, topic.id, total_score=60)

            db.expire_all()
            assert db.get(Topic, topic.id).total_score == 100
    finally:
        engine.dispose()


def test_get_teacher_config_rejects_total_not_above_guaranteed():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            db.add(Topic(id=1, name="topic1", total_score=60))
            db.commit()

            with pytest.raises(ValueError, match="总分必须大于保底分 60"):
                get_teacher_config(db, 1)
    finally:
        engine.dispose()
