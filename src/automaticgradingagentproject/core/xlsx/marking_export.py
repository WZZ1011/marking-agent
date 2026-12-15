"""批阅结果 xlsx 导出的排版层。

纯数据层：不碰数据库、不依赖 models/services。调用方（service）负责查库
并把 ORM 行转成 ``MarkingResultRow``，这里只负责排版与序列化成字节流。
"""

from __future__ import annotations

from io import BytesIO
from typing import Iterable, NamedTuple

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

HEADERS = ("学生姓名", "学生学号", "专题", "总分", "评阅结果", "批阅状态")
# 按 HEADERS 顺序；评阅结果列给足宽度以便阅读长文本。
_COLUMN_WIDTHS = (14, 16, 18, 8, 80, 12)


class MarkingResultRow(NamedTuple):
    student_name: str
    student_id: str
    topic_name: str
    score: float | None
    comment: str
    status: str


def marking_status(comment: str | None, error_message: str | None) -> str:
    """按 LLMComment 的待批语义换算导出状态。

    comment 非空表示已批阅；为空但有 error_message 说明上次批阅失败；
    两者都没有则是待批阅。
    """
    if (comment or "").strip():
        return "已批阅"
    if (error_message or "").strip():
        return "批阅失败"
    return "待批阅"


def build_results_workbook(rows: Iterable[MarkingResultRow]) -> bytes:
    """把批阅结果行渲染成 xlsx 字节流；空输入也返回仅含表头的文件。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "批阅结果"

    ws.append(list(HEADERS))
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for row in rows:
        # score 为 None 时 openpyxl 会留空，不会写成 0。
        ws.append([
            row.student_name,
            row.student_id,
            row.topic_name,
            row.score,
            row.comment,
            row.status,
        ])
        for index, cell in enumerate(ws[ws.max_row], start=1):
            cell.alignment = Alignment(
                wrap_text=index == 5, vertical="top"
            )

    ws.freeze_panes = "A2"
    for index, width in enumerate(_COLUMN_WIDTHS, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width

    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
