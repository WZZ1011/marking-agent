import io
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from automaticgradingagentproject.core.database import Base
from automaticgradingagentproject.core.exception import TopicNotFound
from automaticgradingagentproject.core.save_upload_file import SavedUpload
from automaticgradingagentproject.models.marking import Document, LLMComment, Topic
from automaticgradingagentproject.models.student import Student
from automaticgradingagentproject.models.teacher import Teacher
from automaticgradingagentproject.services import marking_service


def _engine():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine


def _saved(tmp_path: Path, name: str) -> SavedUpload:
    path = tmp_path / name
    path.write_bytes(b"x")
    return SavedUpload(path=str(path), file_name=name)


def _teacher(db: Session, name: str = "t1") -> Teacher:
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


def _student_zip(student_id: str, name: str) -> bytes:
    return _zip_bytes([
        (f"{student_id}-{name}.zip", _zip_bytes([
            (f"{student_id}-{name}-专题一.docx", b"docx"),
            (f"{student_id}-{name}-专题一.cpp", b"cpp"),
        ])),
    ])


def _upload(db, tmp_path, teacher, student_id, student_name,
            topic_id=1, suffix="1"):
    return marking_service.upload_document_and_code(
        _saved(tmp_path, f"doc-{suffix}.docx"),
        _saved(tmp_path, f"code-{suffix}.cpp"),
        teacher.id,
        student_id,
        student_name,
        topic_id,
        db,
    )


def test_upload_creates_student_owned_by_teacher(tmp_path):
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            result = _upload(db, tmp_path, teacher, "2504310101", "郑智怀")

            student = db.query(Student).one()
            assert student.student_id == "2504310101"
            assert student.name == "郑智怀"
            assert student.teacher_id == teacher.id

            doc = db.get(Document, result["doc_id"])
            comment = db.query(LLMComment).one()
            assert doc.student_id == "2504310101"
            assert comment.student_id == "2504310101"
            assert comment.student_name == "郑智怀"
    finally:
        engine.dispose()


def test_upload_creates_manual_source_student(tmp_path):
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            _upload(db, tmp_path, teacher, "2504310101", "郑智怀")

            assert db.query(Student).one().source == "manual"
    finally:
        engine.dispose()


def test_upload_does_not_overwrite_batch_student_name(tmp_path):
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Student(
                student_id="2504310101",
                name="库中姓名",
                teacher_id=teacher.id,
                source="batch",
            ))
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            _upload(db, tmp_path, teacher, "2504310101", "表单姓名")

            student = db.query(Student).one()
            assert student.name == "库中姓名"
            assert student.source == "batch"
    finally:
        engine.dispose()


def test_upload_reuses_existing_student(tmp_path):
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Student(
                student_id="2504310101", name="郑智怀", teacher_id=teacher.id
            ))
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            _upload(db, tmp_path, teacher, "2504310101", "郑智怀")

            assert db.query(Student).count() == 1
            assert db.query(LLMComment).one().student_name == "郑智怀"
    finally:
        engine.dispose()


def test_upload_rejects_student_owned_by_another_teacher(tmp_path):
    engine = _engine()
    try:
        with Session(engine) as db:
            owner = _teacher(db, "owner")
            other = _teacher(db, "other")
            db.add(Student(
                student_id="2504310101", name="郑智怀", teacher_id=owner.id
            ))
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            with pytest.raises(PermissionError):
                _upload(db, tmp_path, other, "2504310101", "郑智怀")

            assert db.query(Document).count() == 0
            assert db.query(LLMComment).count() == 0
    finally:
        engine.dispose()


def test_upload_claims_student_without_teacher(tmp_path):
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Student(student_id="2504310101", name="郑智怀"))
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            _upload(db, tmp_path, teacher, "2504310101", "郑智怀")

            assert db.query(Student).one().teacher_id == teacher.id
    finally:
        engine.dispose()


def test_upload_keeps_stored_name_when_form_name_differs(tmp_path):
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Student(
                student_id="2504310101", name="库中姓名", teacher_id=teacher.id
            ))
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            _upload(db, tmp_path, teacher, "2504310101", "表单姓名")

            assert db.query(Student).one().name == "库中姓名"
            assert db.query(LLMComment).one().student_name == "库中姓名"
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "student_id, student_name",
    [("", "郑智怀"), ("2504310101", ""), ("   ", "郑智怀"), ("2504310101", "   ")],
)
def test_upload_rejects_blank_student_fields(tmp_path, student_id, student_name):
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            with pytest.raises(ValueError):
                _upload(db, tmp_path, teacher, student_id, student_name)

            assert db.query(Student).count() == 0
    finally:
        engine.dispose()


def test_upload_missing_topic_does_not_create_student(tmp_path):
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.commit()

            with pytest.raises(TopicNotFound):
                _upload(db, tmp_path, teacher, "2504310101", "郑智怀", topic_id=999)

            assert db.query(Student).count() == 0
    finally:
        engine.dispose()


def test_list_uses_student_table_for_name():
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Student(
                student_id="2504310101", name="郑智怀", teacher_id=teacher.id
            ))
            db.add(Document(
                word_doc="d:/x.docx", content_hash="h1",
                student_id="2504310101", topic_id=1,
            ))
            db.commit()

            page = marking_service.get_page_doc(db)

            assert page["items"][0]["student_id"] == "2504310101"
            assert page["items"][0]["student_name"] == "郑智怀"
    finally:
        engine.dispose()


def test_batch_import_creates_students_owned_by_teacher(tmp_path, monkeypatch):
    from automaticgradingagentproject.core import save_upload_file as save_module

    monkeypatch.setattr(save_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            result = marking_service.upload_batch(
                db, _student_zip("2504310101", "郑智怀"), 1, teacher.id
            )

            assert result["imported"] == 1
            assert db.query(Student).one().teacher_id == teacher.id
    finally:
        engine.dispose()


def test_batch_import_rejects_student_owned_by_another_teacher(
    tmp_path, monkeypatch
):
    from automaticgradingagentproject.core import save_upload_file as save_module

    monkeypatch.setattr(save_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            owner = _teacher(db, "owner")
            other = _teacher(db, "other")
            db.add(Student(
                student_id="2504310101", name="郑智怀", teacher_id=owner.id
            ))
            db.add(Topic(id=1, name="topic1", total_score=100))
            db.commit()

            result = marking_service.upload_batch(
                db, _student_zip("2504310101", "郑智怀"), 1, other.id
            )

            assert result["failed"] == 1
            assert "其他老师" in result["items"][0]["reason"]
            assert db.query(Document).count() == 0
    finally:
        engine.dispose()
