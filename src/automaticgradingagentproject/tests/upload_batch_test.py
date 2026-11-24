import io
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from automaticgradingagentproject.core import save_upload_file as save_upload_module
from automaticgradingagentproject.core.database import Base
from automaticgradingagentproject.core.exception import TopicNotFound
from automaticgradingagentproject.models.marking import (
    Code,
    Document,
    LLMComment,
    Topic,
)
from automaticgradingagentproject.models.user import User
from automaticgradingagentproject.services import marking_service


def _engine():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine


def _zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buffer.getvalue()


def _student(student_id: str, name: str,
             entries: list[tuple[str, bytes]]) -> tuple[str, bytes]:
    return f"{student_id}-{name}.zip", _zip_bytes(entries)


def _normal_batch() -> bytes:
    return _zip_bytes([
        _student("2504310101", "郑智怀", [
            ("2504310101-郑智怀-专题一  线性结构（1）.docx", b"docx"),
            ("2504310101-郑智怀-专题一  线性结构.cpp", b"cpp"),
        ]),
    ])


def test_upload_batch_imports_student(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            result = marking_service.upload_batch(db, _normal_batch(), 1)

            assert result["total"] == 1
            assert result["imported"] == 1
            assert result["skipped"] == 0
            assert result["failed"] == 0
            assert result["items"][0]["student_id"] == "2504310101"
            assert result["items"][0]["status"] == "imported"

            student = db.scalars(
                select(User).where(User.user_id == "2504310101")
            ).one()
            doc = db.scalars(select(Document)).one()
            code = db.scalars(select(Code)).one()
            comment = db.scalars(select(LLMComment)).one()

            assert student.name == "郑智怀"
            assert doc.file_name == "2504310101-郑智怀-专题一  线性结构（1）.docx"
            assert code.file_name == "2504310101-郑智怀-专题一  线性结构.cpp"
            assert Path(doc.word_doc).parent == tmp_path
            assert len(Path(doc.word_doc).stem) == 32
            assert Path(doc.word_doc).read_bytes() == b"docx"
            assert Path(code.source_code).read_bytes() == b"cpp"
            assert comment.student_name == "郑智怀"
            assert comment.student_id == "2504310101"
            assert comment.document_id == doc.id
            assert comment.code_id == code.id
            assert comment.topic_id == 1
            assert comment.comment == ""
    finally:
        engine.dispose()


def test_upload_batch_creates_empty_cpp_placeholder(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    batch = _zip_bytes([
        _student("2504310107", "钟学杨", [
            ("2504310107-钟学杨-专题一  线性结构.docx", b"docx"),
        ]),
    ])
    engine = _engine()
    try:
        with Session(engine) as db:
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            result = marking_service.upload_batch(db, batch, 1)

            assert result["imported"] == 1
            code = db.scalars(select(Code)).one()
            assert code.file_name.endswith(".cpp")
            assert Path(code.source_code).read_bytes() == b""
    finally:
        engine.dispose()


def test_upload_batch_skips_student_without_docx(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    batch = _zip_bytes([
        _student("2504310103", "范睿涵", [
            ("2504310103-范睿涵-专题一  线性结构.c", b"c"),
            ("2504310103-范睿涵-专题一  线性结构（1）.doc", b"doc"),
        ]),
    ])
    engine = _engine()
    try:
        with Session(engine) as db:
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            result = marking_service.upload_batch(db, batch, 1)

            assert result["skipped"] == 1
            assert result["imported"] == 0
            assert "没有可用的 .docx" in result["items"][0]["reason"]
            assert db.query(Document).count() == 0
            assert db.query(Code).count() == 0
            assert db.query(LLMComment).count() == 0
            assert db.query(User).count() == 0
    finally:
        engine.dispose()


def test_upload_batch_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            first = marking_service.upload_batch(db, _normal_batch(), 1)
            second = marking_service.upload_batch(db, _normal_batch(), 1)

            assert first["imported"] == 1
            assert second["skipped"] == 1
            assert "已导入" in second["items"][0]["reason"]
            assert db.query(Document).count() == 1
            assert db.query(Code).count() == 1
            assert db.query(LLMComment).count() == 1
            assert db.query(User).count() == 1
    finally:
        engine.dispose()


def test_upload_batch_reuses_existing_user(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.add(User(name="郑智怀", user_id="2504310101"))
            db.commit()

            result = marking_service.upload_batch(db, _normal_batch(), 1)

            assert result["imported"] == 1
            assert db.query(User).count() == 1
            comment = db.scalars(select(LLMComment)).one()
            assert comment.student_name == "郑智怀"
    finally:
        engine.dispose()


def test_upload_batch_fails_when_name_belongs_to_other_student(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.add(User(name="郑智怀", user_id="2504319999"))
            db.commit()

            result = marking_service.upload_batch(db, _normal_batch(), 1)

            assert result["failed"] == 1
            assert result["imported"] == 0
            assert "已被其他学号占用" in result["items"][0]["reason"]
            assert db.query(Document).count() == 0
            assert db.query(User).count() == 1
    finally:
        engine.dispose()


def test_upload_batch_missing_topic_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            with pytest.raises(TopicNotFound):
                marking_service.upload_batch(db, _normal_batch(), 99)
    finally:
        engine.dispose()


def test_upload_batch_rejects_corrupt_zip(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()
            with pytest.raises(ValueError):
                marking_service.upload_batch(db, b"not a zip", 1)
    finally:
        engine.dispose()


def test_failed_student_files_are_cleaned(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    # 让所有 content_hash 相同：第二个学生提交时触发 UNIQUE 约束失败，
    # 以验证该生已落盘文件会被清理，而第一个学生仍然导入成功。
    monkeypatch.setattr(marking_service, "_sha256", lambda _: "same-hash")

    batch = _zip_bytes([
        _student("2504310101", "郑智怀", [
            ("2504310101-郑智怀-专题一  线性结构.docx", b"docx1"),
            ("2504310101-郑智怀-专题一  线性结构.cpp", b"cpp1"),
        ]),
        _student("2504310107", "钟学杨", [
            ("2504310107-钟学杨-专题一  线性结构.docx", b"docx2"),
            ("2504310107-钟学杨-专题一  线性结构.cpp", b"cpp2"),
        ]),
    ])
    engine = _engine()
    try:
        with Session(engine) as db:
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            result = marking_service.upload_batch(db, batch, 1)

            assert result["imported"] == 1
            assert result["failed"] == 1
            assert "IntegrityError" in result["items"][1]["reason"]
            # 只剩成功学生的 doc + code
            assert len(list(tmp_path.iterdir())) == 2
            assert db.query(Document).count() == 1
            assert db.query(Code).count() == 1
            assert db.query(LLMComment).count() == 1
    finally:
        engine.dispose()
