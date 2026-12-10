from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from automaticgradingagentproject.core import auth
from automaticgradingagentproject.core.database import get_db
from automaticgradingagentproject.models.teacher import Teacher
from automaticgradingagentproject.schemas.teacherschemas import (
    TeacherCreate,
    TeacherOut,
    Token,
)
from automaticgradingagentproject.services import teacherservice

teacher_router = APIRouter(prefix="/teacher")


@teacher_router.post("/register", response_model=TeacherOut, status_code=201)
def register(teacher_in: TeacherCreate, db: Annotated[Session, Depends(get_db)]):
    return teacherservice.register(teacher_in, db)


@teacher_router.post("/login", response_model=Token)
def login(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: Annotated[Session, Depends(get_db)],
):
    return teacherservice.login(form_data, db)


@teacher_router.get("/me", response_model=TeacherOut)
def read_me(
    current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)],
):
    return current_teacher
