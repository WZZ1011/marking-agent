from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from automaticgradingagentproject.core import auth
from automaticgradingagentproject.core.database import get_db
from automaticgradingagentproject.models.teacher import Teacher
from automaticgradingagentproject.schemas.markingschemas import PaginationRequest
from automaticgradingagentproject.schemas.teacherschemas import (
    InsertStudentClassRequest,
    InsertStudentClassResponse,
    StudentClassCheckRequest,
    StudentClassCheckResponse,
    StudentListResponse,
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


@teacher_router.post("/list_student", response_model=StudentListResponse)
def list_student(
    list_student_request: PaginationRequest,
    db: Annotated[Session, Depends(get_db)],
    current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)],
):
    """老师分页查看自己名下的学生档案（学号 + 姓名）。"""
    return teacherservice.get_page_student(
        db,
        current_teacher.id,
        page=list_student_request.page,
        size=list_student_request.size,
    )


@teacher_router.post("/check_student_class",
                     response_model=StudentClassCheckResponse)
def check_student_class(
    request: StudentClassCheckRequest,
    db: Annotated[Session, Depends(get_db)],
    current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)],
):
    """所有学号都已存在且归属于当前教师、且都有班级时返回 exists=True。"""
    return {
        "exists": teacherservice.check_students_have_class(
            db, current_teacher.id, request.student_ids
        )
    }


@teacher_router.post("/insert_student_class",
                     response_model=InsertStudentClassResponse)
def insert_student_class(
    request: InsertStudentClassRequest,
    db: Annotated[Session, Depends(get_db)],
    current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)],
):
    """按学号批量补写班级，仅填充当前教师名下班级缺失的学生。"""
    try:
        updated = teacherservice.fill_student_classes(
            db, current_teacher.id, request.student_ids, request.class_name
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "updated": updated}
