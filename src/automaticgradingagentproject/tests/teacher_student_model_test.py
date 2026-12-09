import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from automaticgradingagentproject.core.database import Base
from automaticgradingagentproject.models.student import Student
from automaticgradingagentproject.models.teacher import Teacher


def _engine():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine


def test_teacher_persists_password_hash():
    engine = _engine()
    try:
        with Session(engine) as db:
            db.add(Teacher(name="admin", password_hash="$2b$fake"))
            db.commit()

            teacher = db.query(Teacher).one()
            assert teacher.name == "admin"
            assert teacher.password_hash == "$2b$fake"
    finally:
        engine.dispose()


def test_teacher_name_is_unique():
    engine = _engine()
    try:
        with Session(engine) as db:
            db.add(Teacher(name="admin", password_hash="h1"))
            db.commit()
            db.add(Teacher(name="admin", password_hash="h2"))
            with pytest.raises(IntegrityError):
                db.commit()
    finally:
        engine.dispose()


def test_student_links_to_teacher():
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = Teacher(name="admin", password_hash="h")
            db.add(teacher)
            db.flush()
            db.add(
                Student(
                    student_id="2504310101",
                    name="郑智怀",
                    teacher_id=teacher.id,
                )
            )
            db.commit()

            student = db.query(Student).one()
            assert student.student_id == "2504310101"
            assert student.name == "郑智怀"
            assert student.teacher_id == teacher.id
    finally:
        engine.dispose()


def test_student_id_is_globally_unique():
    engine = _engine()
    try:
        with Session(engine) as db:
            db.add(Student(student_id="2504310101", name="甲"))
            db.commit()
            db.add(Student(student_id="2504310101", name="乙"))
            with pytest.raises(IntegrityError):
                db.commit()
    finally:
        engine.dispose()


def test_student_teacher_id_may_be_null_for_migration():
    engine = _engine()
    try:
        with Session(engine) as db:
            db.add(Student(student_id="2504310101", name="甲"))
            db.commit()
            assert db.query(Student).one().teacher_id is None
    finally:
        engine.dispose()
