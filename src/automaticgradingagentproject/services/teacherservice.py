from fastapi import HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from automaticgradingagentproject.core import auth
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
