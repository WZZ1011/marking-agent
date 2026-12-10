"""从上传文件名解析学生姓名与学号。

纯解析层：不写盘、不碰数据库。优先尝试报告文件名，失败再由调用方
传入源码文件名兜底。
"""

from __future__ import annotations

import posixpath
import re
from typing import NamedTuple

_NAME = r"[一-鿿·]+"
_ID = r"[0-9]{8,12}"
_SEP = r"[\s\-_+]*"

# 姓名在前或学号在前均支持；学号/姓名之后允许任意后缀（如 -专题一）。
# 学号后用 (?!\d) 防止 13 位以上数字被截断后误判为合法学号。
_STUDENT_FILENAME_RE = re.compile(
    rf"^(?:"
    rf"(?P<name_first>{_NAME}){_SEP}(?P<id_first>{_ID})(?!\d)"
    rf"|(?P<id_second>{_ID})(?!\d){_SEP}(?P<name_second>{_NAME})"
    rf").*$"
)


class StudentIdentity(NamedTuple):
    student_id: str
    name: str


def parse_student_identity(*file_names: str | None) -> StudentIdentity:
    """按传入顺序逐个从文件名解析学生身份，命中即返回。

    解析对象是去掉路径与扩展名后的文件名主幹；全部无法解析时抛
    ``ValueError``，由 API 层转成 400 并清理已落盘文件。
    """
    for file_name in file_names:
        stem = posixpath.splitext(
            posixpath.basename((file_name or "").replace("\\", "/")).strip()
        )[0].strip()
        match = _STUDENT_FILENAME_RE.match(stem)
        if match is None:
            continue
        if match.group("id_first") is not None:
            return StudentIdentity(match.group("id_first"), match.group("name_first"))
        return StudentIdentity(match.group("id_second"), match.group("name_second"))
    raise ValueError(
        "无法从文件名解析学生姓名和学号"
        f"（支持“姓名+学号”或“学号+姓名”，可用 -、_、+、空格等分隔）：{file_names}"
    )
