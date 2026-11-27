from automaticgradingagentproject.models.teacher import Teacher
from automaticgradingagentproject.repositories.basedao import BaseRepository


class TeacherDao(BaseRepository[Teacher]):
    model = Teacher
    updatable_fields = {"password_hash"}
