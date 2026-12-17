from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

_NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class TeacherCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    password: str = Field(..., min_length=1)


class TeacherOut(BaseModel):
    id: int
    name: str
    created_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class StudentOut(BaseModel):
    student_id: str = Field(..., description="学号")
    name: str = Field(..., description="学生姓名")
    class_name: str | None = Field(None, alias="class", description="班级")
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class StudentListResponse(BaseModel):
    total: int = Field(..., description="学生总数")
    page: int = Field(..., description="当前页码")
    size: int = Field(..., description="每页数量")
    items: list[StudentOut] = Field(default_factory=list, description="学生列表")


class StudentClassCheckRequest(BaseModel):
    student_ids: list[_NonBlank] = Field(..., min_length=1, description="学号数组")


class StudentClassCheckResponse(BaseModel):
    exists: bool = Field(..., description="是否所有学号都存在班级")


class InsertStudentClassRequest(BaseModel):
    student_ids: list[_NonBlank] = Field(..., min_length=1, description="学号数组")
    class_name: _NonBlank = Field(..., alias="class", description="班级")
    model_config = ConfigDict(populate_by_name=True)


class InsertStudentClassResponse(BaseModel):
    ok: bool = Field(..., description="是否处理成功")
    updated: int = Field(..., description="本次实际补写班级的学生数")
