"""占位源码标记的端到端测试：上传打标、评分消费、prompt 注入、迁移回填。"""
import io
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from automaticgradingagentproject.core import save_upload_file as save_upload_module
from automaticgradingagentproject.core.database import Base
from automaticgradingagentproject.core.enums.rule_type_enum import RuleTypeEnum
from automaticgradingagentproject.core.llm_invoke import build_comment_prompt
from automaticgradingagentproject.core.score.score import GUARANTEED_SCORE, score_report
from automaticgradingagentproject.models.marking import (
    Code,
    Document,
    LLMComment,
    Topic,
)
from automaticgradingagentproject.models.student import Student
from automaticgradingagentproject.models.teacher import Teacher
from automaticgradingagentproject.services import marking_service


# ---------------------------------------------------------------------------
# 复用的 fixture
# ---------------------------------------------------------------------------

WEIGHTS = {
    RuleTypeEnum.FORMAT_ERROR: 10,
    RuleTypeEnum.CHAPTER_MISSING: 10,
    RuleTypeEnum.AST_ERROR: 15,
    RuleTypeEnum.RUNNING_NO_RESULT: 20,
    RuleTypeEnum.RUNNING_RESULT_ERROR: 25,
    RuleTypeEnum.MEANING_ANALYSIS: 20,
}


def _engine():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine


def _teacher(db: Session, name: str = "老师") -> Teacher:
    teacher = Teacher(name=name, password_hash="hash")
    db.add(teacher)
    db.flush()
    return teacher


def _zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buffer.getvalue()


def _student_unit(student_id: str, name: str,
                  entries: list[tuple[str, bytes]]) -> tuple[str, bytes]:
    return f"{student_id}-{name}.zip", _zip_bytes(entries)


def _batch_with_docx_only(student_id: str, name: str) -> bytes:
    """只含 docx、不含 .c/.cpp 的学生单元：应生成空占位并打标。"""
    return _zip_bytes([
        _student_unit(student_id, name, [
            (f"{student_id}-{name}-专题一.docx", b"docx"),
        ]),
    ])


def _batch_with_docx_and_cpp(student_id: str, name: str,
                             cpp_data: bytes = b"cpp-code") -> bytes:
    return _zip_bytes([
        _student_unit(student_id, name, [
            (f"{student_id}-{name}-专题一.docx", b"docx"),
            (f"{student_id}-{name}-专题一.cpp", cpp_data),
        ]),
    ])


# ---------------------------------------------------------------------------
# 1. 占位导入 -> Code.is_placeholder == True
# ---------------------------------------------------------------------------

def test_upload_batch_missing_source_marks_placeholder(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            result = marking_service.upload_batch(
                db, _batch_with_docx_only("2504310107", "钟学杨"), 1, teacher.id
            )

            assert result["imported"] == 1
            code = db.scalars(select(Code)).one()
            # 系统生成的空占位文件
            assert Path(code.source_code).read_bytes() == b""
            # 占位标记为 True
            assert code.is_placeholder is True
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 2. 补交真实源码 -> 占位标记清除
# ---------------------------------------------------------------------------

def test_resubmit_with_real_source_clears_placeholder(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            # 第一次：只交报告，生成占位
            first = marking_service.upload_batch(
                db, _batch_with_docx_only("2504310101", "郑智怀"), 1, teacher.id
            )
            assert first["imported"] == 1
            code = db.scalars(select(Code)).one()
            assert code.is_placeholder is True

            # 第二次：补交真实 .cpp
            second = marking_service.upload_batch(
                db,
                _batch_with_docx_and_cpp("2504310101", "郑智怀", b"real-cpp"),
                1,
                teacher.id,
            )
            assert second["imported"] == 1
            assert db.query(Code).count() == 1

            db.expire_all()
            code = db.scalars(select(Code)).one()
            # 占位标记被清除，文件内容为真实源码
            assert code.is_placeholder is False
            assert Path(code.source_code).read_bytes() == b"real-cpp"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 3. 真交空文件不被误标
# ---------------------------------------------------------------------------

def test_single_upload_empty_cpp_not_marked_placeholder(tmp_path, monkeypatch):
    """单个上传入口传 0 字节 .cpp：系统不生成占位，标记为 False。"""
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            # 用批量导入模拟单个上传：含 0 字节 .cpp
            batch = _zip_bytes([
                _student_unit("2504310109", "王五", [
                    ("2504310109-王五-专题一.docx", b"docx"),
                    ("2504310109-王五-专题一.cpp", b""),  # 0 字节但学生真交
                ]),
            ])
            result = marking_service.upload_batch(db, batch, 1, teacher.id)

            assert result["imported"] == 1
            code = db.scalars(select(Code)).one()
            # 学生自己交的空文件，不是系统占位
            assert code.is_placeholder is False
            assert Path(code.source_code).read_bytes() == b""
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 4. 评分层：is_placeholder 时代码类规则满额扣分，note = "未提交源码"
# ---------------------------------------------------------------------------

def test_score_report_placeholder_deducts_code_rules():
    word = {
        RuleTypeEnum.FORMAT_ERROR: {"count": 0, "messages": []},
        RuleTypeEnum.CHAPTER_MISSING: {"count": 0, "missing": [], "messages": []},
        "contents": {"功能分析": "x"},
    }
    # 占位报告里 AST / sandbox 都是 skipped，但评分层不依赖这些 payload
    ast = {RuleTypeEnum.AST_ERROR.value: {"count": 0, "error_message": "未提交源码"}}
    sandbox = {
        "running_no_result": {
            "status": "skipped", "error_message": "未提交源码", "count": 0,
        },
        "have_testcase": False,
    }
    meaning = {
        RuleTypeEnum.MEANING_ANALYSIS.value: {
            "status": "evaluated", "grade": "A",
        }
    }

    report = score_report(
        WEIGHTS, 100, word, ast, sandbox, meaning,
        guaranteed_score=GUARANTEED_SCORE,
        is_placeholder=True,
    )

    entries = {e["rule"]: e for e in report["entries"]}

    # 代码类规则满额扣分
    ast_entry = entries[RuleTypeEnum.AST_ERROR.value]
    sandbox_entry = entries[RuleTypeEnum.RUNNING_NO_RESULT.value]
    error_entry = entries[RuleTypeEnum.RUNNING_RESULT_ERROR.value]
    assert ast_entry["status"] == "deducted"
    assert ast_entry["note"] == "未提交源码"
    assert ast_entry["de_level"] == ast_entry["max_level"]  # 满额
    assert sandbox_entry["status"] == "deducted"
    assert sandbox_entry["note"] == "未提交源码"
    assert sandbox_entry["de_level"] == sandbox_entry["max_level"]
    assert error_entry["status"] == "deducted"
    assert error_entry["note"] == "未提交源码"
    assert error_entry["de_level"] == error_entry["max_level"]

    # 返回 dict 携带 is_placeholder
    assert report["is_placeholder"] is True


# ---------------------------------------------------------------------------
# 5. prompt 注入：report.is_placeholder 时评语提示词含"未提交源码"
# ---------------------------------------------------------------------------

def test_comment_prompt_includes_placeholder_fact():
    word = {
        RuleTypeEnum.FORMAT_ERROR: {"count": 0, "messages": []},
        RuleTypeEnum.CHAPTER_MISSING: {"count": 0, "missing": [], "messages": []},
        "contents": {"功能分析": "x"},
    }
    ast = {RuleTypeEnum.AST_ERROR.value: {"count": 0, "error_message": "未提交源码"}}
    sandbox = {
        "running_no_result": {
            "status": "skipped", "error_message": "未提交源码", "count": 0,
        },
        "have_testcase": False,
    }
    meaning = {
        RuleTypeEnum.MEANING_ANALYSIS.value: {
            "status": "evaluated", "grade": "A",
        }
    }
    report = score_report(
        WEIGHTS, 100, word, ast, sandbox, meaning,
        guaranteed_score=GUARANTEED_SCORE,
        is_placeholder=True,
    )

    prompt = build_comment_prompt(report=report)
    assert "该生未提交源码" in prompt
    assert "本次仅批阅报告" in prompt


def test_comment_prompt_no_placeholder_when_not_placeholder():
    word = {
        RuleTypeEnum.FORMAT_ERROR: {"count": 0, "messages": []},
        RuleTypeEnum.CHAPTER_MISSING: {"count": 0, "missing": [], "messages": []},
        "contents": {"功能分析": "x"},
    }
    ast = {RuleTypeEnum.AST_ERROR.value: {"count": 0}}
    sandbox = {"running_no_result": {"count": 0, "error_message": []}, "have_testcase": False}
    meaning = {
        RuleTypeEnum.MEANING_ANALYSIS.value: {
            "status": "evaluated", "grade": "A",
        }
    }
    report = score_report(
        WEIGHTS, 100, word, ast, sandbox, meaning,
        guaranteed_score=GUARANTEED_SCORE,
        is_placeholder=False,
    )

    prompt = build_comment_prompt(report=report)
    assert "该生未提交源码" not in prompt
