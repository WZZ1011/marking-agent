from enum import Enum


class StudentSourceEnum(str, Enum):
    """学生档案的来源。

    batch：批量导入时按规范化的包名建立，视为系统权威；
    manual：老师单独上传时手工填写，可能手误。
    """

    BATCH = "batch"
    MANUAL = "manual"
