from automaticgradingagentproject.models.student import Student
from automaticgradingagentproject.repositories.basedao import BaseRepository


class StudentDao(BaseRepository[Student]):
    model = Student
    updatable_fields = {"name", "teacher_id", "source", "class_name"}
