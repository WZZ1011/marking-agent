import bcrypt
import pytest
from fastapi import HTTPException
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from automaticgradingagentproject.core.database import Base
from automaticgradingagentproject.models.teacher import Teacher
from automaticgradingagentproject.schemas.teacherschemas import (
    TeacherCreate,
    TeacherOut,
)
from automaticgradingagentproject.services import teacherservice


def _db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine


def _form(username: str, password: str) -> OAuth2PasswordRequestForm:
    return OAuth2PasswordRequestForm(username=username, password=password)


def test_register_stores_bcrypt_hash_not_plaintext():
    engine = _db()
    try:
        with Session(engine) as db:
            teacher = teacherservice.register(
                TeacherCreate(name="t1", password="secret"), db
            )

            assert teacher.password_hash != "secret"
            assert teacher.password_hash.startswith("$2b$")
            assert bcrypt.checkpw(b"secret", teacher.password_hash.encode())
    finally:
        engine.dispose()


def test_register_rejects_duplicate_name():
    engine = _db()
    try:
        with Session(engine) as db:
            teacherservice.register(TeacherCreate(name="t1", password="secret"), db)
            with pytest.raises(HTTPException) as exc:
                teacherservice.register(
                    TeacherCreate(name="t1", password="other"), db
                )
            assert exc.value.status_code == 400
    finally:
        engine.dispose()


def test_register_rejects_password_over_72_bytes():
    engine = _db()
    try:
        with Session(engine) as db:
            with pytest.raises(HTTPException) as exc:
                teacherservice.register(
                    TeacherCreate(name="t1", password="密" * 30), db
                )
            assert exc.value.status_code == 400
    finally:
        engine.dispose()


def test_login_returns_token_for_correct_password():
    engine = _db()
    try:
        with Session(engine) as db:
            teacherservice.register(TeacherCreate(name="t1", password="secret"), db)

            result = teacherservice.login(_form("t1", "secret"), db)

            assert result["token_type"] == "bearer"
            assert result["access_token"]
    finally:
        engine.dispose()


def test_login_rejects_wrong_password():
    engine = _db()
    try:
        with Session(engine) as db:
            teacherservice.register(TeacherCreate(name="t1", password="secret"), db)

            with pytest.raises(HTTPException) as exc:
                teacherservice.login(_form("t1", "wrong"), db)

            assert exc.value.status_code == 401
    finally:
        engine.dispose()


def test_login_rejects_unknown_teacher():
    engine = _db()
    try:
        with Session(engine) as db:
            with pytest.raises(HTTPException) as exc:
                teacherservice.login(_form("nobody", "secret"), db)
            assert exc.value.status_code == 401
    finally:
        engine.dispose()


def test_login_rejects_malformed_stored_hash():
    engine = _db()
    try:
        with Session(engine) as db:
            db.add(Teacher(name="legacy", password_hash="plaintext-password"))
            db.commit()

            with pytest.raises(HTTPException) as exc:
                teacherservice.login(_form("legacy", "plaintext-password"), db)

            assert exc.value.status_code == 401
    finally:
        engine.dispose()


def test_teacher_out_does_not_expose_password_hash():
    teacher = Teacher(id=1, name="t1", password_hash="$2b$secret")
    payload = TeacherOut.model_validate(teacher).model_dump()

    assert payload["name"] == "t1"
    assert "password_hash" not in payload
    assert "password" not in payload
