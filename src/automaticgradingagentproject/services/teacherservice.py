from collections.abc import Iterable

from fastapi import HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from automaticgradingagentproject.core import auth
from automaticgradingagentproject.models.student import Student
from automaticgradingagentproject.models.teacher import Teacher
from automaticgradingagentproject.repositories.teacherdao import TeacherDao
from automaticgradingagentproject.schemas.teacherschemas import TeacherCreate

# bcrypt 5 对超过 72 字节的密码直接抛 ValueError，注册时先拦下。
_MAX_PASSWORD_BYTES = 72


def register(user_in: TeacherCreate, db: Session):
    """注册老师账号；密码只保存 bcrypt 哈希。"""
    if db.query(Teacher).filter(Teacher.name == user_in.name).first():
        raise HTTPException(status_code=400, detail="用户名已被注册")

    if len(user_in.password.encode("utf-8")) > _MAX_PASSWORD_BYTES:
        raise HTTPException(status_code=400, detail="密码过长（最多 72 字节）")

    teacher = Teacher(
        name=user_in.name,
        password_hash=auth.hash_password(user_in.password),
    )
    TeacherDao(db).add(teacher)
    db.commit()
    db.refresh(teacher)
    return teacher


def login(form_data: OAuth2PasswordRequestForm, db: Session):
    teacher = db.query(Teacher).filter(Teacher.name == form_data.username).first()
    if not teacher or not auth.verify_password(
        form_data.password, teacher.password_hash
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )

    token = auth.create_access_token({"sub": teacher.name})
    return {"access_token": token, "token_type": "bearer"}


def get_page_student(db: Session, teacher_id: int, page: int = 1,
                     size: int = 20) -> dict:
    """按老师隔离地分页查询学生档案，返回学号、姓名与班级。"""
    filters = [Student.teacher_id == teacher_id]
    total = db.scalar(
        select(func.count()).select_from(Student).where(*filters)
    ) or 0
    rows = db.execute(
        select(Student.student_id, Student.name, Student.class_name)
        .where(*filters)
        .order_by(Student.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    ).all()
    items = [
        {"student_id": sid, "name": name, "class_name": class_name}
        for sid, name, class_name in rows
    ]
    return {"total": total, "page": page, "size": size, "items": items}


def _normalize_class_name(value: str | None) -> str | None:
    text = (value or "").strip()
    return text or None


def _dedupe_student_ids(student_ids: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(
        sid.strip() for sid in student_ids if sid and sid.strip()
    ))


def check_students_have_class(db: Session, teacher_id: int,
                              student_ids: Iterable[str]) -> bool:
    """仅当所有学号都属于当前老师且班级均非空时返回 True。"""
    ids = _dedupe_student_ids(student_ids)
    if not ids:
        return False
    rows = db.execute(
        select(Student.student_id, Student.class_name).where(
            Student.student_id.in_(ids),
            Student.teacher_id == teacher_id,
        )
    ).all()
    filled = {sid for sid, class_name in rows if (class_name or "").strip()}
    return len(filled) == len(ids)


def fill_student_classes(db: Session, teacher_id: int,
                         student_ids: Iterable[str], class_name: str) -> int:
    """按学号补写班级；只填充当前老师名下缺失班级的学生。"""
    normalized = _normalize_class_name(class_name)
    if normalized is None:
        raise ValueError("班级不能为空")
    ids = _dedupe_student_ids(student_ids)
    if not ids:
        return 0
    result = db.execute(
        update(Student)
        .where(
            Student.student_id.in_(ids),
            Student.teacher_id == teacher_id,
            or_(
                Student.class_name.is_(None),
                func.trim(Student.class_name) == "",
            ),
        )
        .values({Student.class_name: normalized})
    )
    db.commit()
    return result.rowcount or 0
