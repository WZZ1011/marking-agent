import io
import zipfile
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from automaticgradingagentproject.core.database import Base
from automaticgradingagentproject.core.save_upload_file import SavedUpload
from automaticgradingagentproject.models.marking import Topic
from automaticgradingagentproject.models.student import Student
from automaticgradingagentproject.models.teacher import Teacher
from automaticgradingagentproject.schemas.teacherschemas import (
    InsertStudentClassRequest,
    StudentClassCheckRequest,
    StudentOut,
)
from automaticgradingagentproject.services import marking_service, teacherservice


def _engine():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine


def _teacher(db: Session, name: str = "t1") -> Teacher:
    teacher = Teacher(name=name, password_hash="hash")
    db.add(teacher)
    db.flush()
    return teacher


def _student(db: Session, student_id: str, name: str = "学生",
             teacher: Teacher | None = None,
             class_name: str | None = None) -> Student:
    student = Student(
        student_id=student_id,
        name=name,
        teacher_id=teacher.id if teacher else None,
        class_name=class_name,
    )
    db.add(student)
    db.flush()
    return student


def _saved(tmp_path: Path, name: str) -> SavedUpload:
    path = tmp_path / name
    path.write_bytes(b"x")
    return SavedUpload(path=str(path), file_name=name)


def _zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buffer.getvalue()


def _student_files_zip(student_id: str, name: str) -> bytes:
    return _zip_bytes([
        (f"{student_id}-{name}-专题一.docx", b"docx"),
        (f"{student_id}-{name}-专题一.cpp", b"cpp"),
    ])


def _batch_zip(students: list[tuple[str, str]]) -> bytes:
    return _zip_bytes([
        (f"{sid}-{name}.zip", _student_files_zip(sid, name))
        for sid, name in students
    ])


def _upload(db, tmp_path, teacher, student_id, student_name,
            class_name=None, suffix="1"):
    return marking_service.upload_document_and_code(
        _saved(tmp_path, f"doc-{suffix}.docx"),
        _saved(tmp_path, f"code-{suffix}.cpp"),
        teacher.id,
        student_id,
        student_name,
        1,
        db,
        class_name=class_name,
    )


def test_student_class_defaults_none_and_persists():
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _student(db, "2504310101", teacher=teacher)
            _student(db, "2504310102", teacher=teacher, class_name="计科2501")
            db.commit()

            default_student = db.query(Student).filter_by(
                student_id="2504310101"
            ).one()
            classed_student = db.query(Student).filter_by(
                student_id="2504310102"
            ).one()
            assert default_student.class_name is None
            assert classed_student.class_name == "计科2501"
    finally:
        engine.dispose()


def test_check_students_have_class_requires_all_owned_and_filled():
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            other = _teacher(db, "t2")
            _student(db, "1", teacher=teacher, class_name="计科2501")
            _student(db, "2", teacher=teacher, class_name=None)
            _student(db, "3", teacher=teacher, class_name="  ")
            _student(db, "4", teacher=other, class_name="计科2501")
            db.commit()

            assert teacherservice.check_students_have_class(
                db, teacher.id, ["1", " 1 "]
            ) is True
            assert teacherservice.check_students_have_class(
                db, teacher.id, ["1", "2"]
            ) is False
            assert teacherservice.check_students_have_class(
                db, teacher.id, ["3"]
            ) is False
            assert teacherservice.check_students_have_class(
                db, teacher.id, ["missing"]
            ) is False
            assert teacherservice.check_students_have_class(
                db, teacher.id, ["1", "4"]
            ) is False
            assert teacherservice.check_students_have_class(
                db, teacher.id, []
            ) is False
    finally:
        engine.dispose()


def test_fill_student_classes_only_fills_missing_and_skips_unknown():
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            other = _teacher(db, "t2")
            _student(db, "1", teacher=teacher, class_name="旧班级")
            _student(db, "2", teacher=teacher, class_name=None)
            _student(db, "3", teacher=teacher, class_name="  ")
            _student(db, "4", teacher=other, class_name=None)
            db.commit()

            updated = teacherservice.fill_student_classes(
                db, teacher.id, ["1", "2", "3", "4", "missing"], "计科2501"
            )

            assert updated == 2
            by_id = {
                s.student_id: s.class_name
                for s in db.query(Student).all()
            }
            assert by_id == {
                "1": "旧班级",
                "2": "计科2501",
                "3": "计科2501",
                "4": None,
            }

            assert teacherservice.fill_student_classes(
                db, teacher.id, ["missing"], "计科2501"
            ) == 0
            with pytest.raises(ValueError):
                teacherservice.fill_student_classes(
                    db, teacher.id, ["2"], "   "
                )
    finally:
        engine.dispose()


def test_upload_with_class_name_creates_and_fills_missing(tmp_path):
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Topic(id=1, name="topic1", total_score=100))
            _student(db, "2504310102", teacher=teacher, class_name=None)
            _student(db, "2504310103", teacher=teacher, class_name="旧班级")
            db.commit()

            _upload(db, tmp_path, teacher=teacher,
                    student_id="2504310101", student_name="张三",
                    class_name="计科2501", suffix="a")
            _upload(db, tmp_path, teacher=teacher,
                    student_id="2504310102", student_name="李四",
                    class_name="计科2501", suffix="b")
            _upload(db, tmp_path, teacher=teacher,
                    student_id="2504310103", student_name="王五",
                    class_name="新班级", suffix="c")
            _upload(db, tmp_path, teacher=teacher,
                    student_id="2504310104", student_name="赵六",
                    suffix="d")

            by_id = {
                s.student_id: s.class_name
                for s in db.query(Student).all()
            }
            assert by_id == {
                "2504310101": "计科2501",
                "2504310102": "计科2501",
                "2504310103": "旧班级",
                "2504310104": None,
            }
    finally:
        engine.dispose()


def test_upload_batch_with_class_name_sets_new_students(tmp_path, monkeypatch):
    from automaticgradingagentproject.core import save_upload_file as save_module

    monkeypatch.setattr(save_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(Topic(id=1, name="topic1", total_score=100))
            _student(db, "2504310102", name="李四", teacher=teacher,
                     class_name="旧班级")
            db.commit()

            result = marking_service.upload_batch(
                db,
                _batch_zip([("2504310101", "张三"), ("2504310102", "李四")]),
                1,
                teacher.id,
                class_name="计科2501",
            )

            assert result["imported"] == 2
            by_id = {
                s.student_id: s.class_name
                for s in db.query(Student).all()
            }
            assert by_id["2504310101"] == "计科2501"
            assert by_id["2504310102"] == "旧班级"
    finally:
        engine.dispose()


def test_get_page_student_returns_class_and_teacher_isolation():
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            other = _teacher(db, "t2")
            _student(db, "1", name="甲", teacher=teacher, class_name="计科2501")
            _student(db, "2", name="乙", teacher=teacher)
            _student(db, "3", name="丙", teacher=other, class_name="计科2502")
            db.commit()

            page = teacherservice.get_page_student(db, teacher.id)

            assert page["total"] == 2
            by_id = {item["student_id"]: item for item in page["items"]}
            assert set(by_id) == {"1", "2"}
            assert by_id["1"]["class_name"] == "计科2501"
            assert by_id["2"]["class_name"] is None

            dumped = StudentOut.model_validate(by_id["1"]).model_dump(
                by_alias=True
            )
            assert dumped == {
                "student_id": "1",
                "name": "甲",
                "class": "计科2501",
            }
    finally:
        engine.dispose()


def test_class_request_schemas_strip_and_reject_blank():
    with pytest.raises(ValidationError):
        StudentClassCheckRequest(student_ids=[])
    with pytest.raises(ValidationError):
        StudentClassCheckRequest(student_ids=["  "])

    parsed = InsertStudentClassRequest.model_validate(
        {"student_ids": [" 1 ", "1"], "class": " 计科2501 "}
    )
    assert parsed.student_ids == ["1", "1"]
    assert parsed.class_name == "计科2501"

    with pytest.raises(ValidationError):
        InsertStudentClassRequest.model_validate(
            {"student_ids": ["1"], "class": "   "}
        )
    with pytest.raises(ValidationError):
        InsertStudentClassRequest.model_validate(
            {"student_ids": [], "class": "计科2501"}
        )
    with pytest.raises(ValidationError):
        InsertStudentClassRequest.model_validate(
            {"student_ids": ["  "], "class": "计科2501"}
        )
