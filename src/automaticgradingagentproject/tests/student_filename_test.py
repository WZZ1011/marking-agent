import pytest

from automaticgradingagentproject.core.student_filename import parse_student_identity

_VALID_FILE_NAMES = [
    "张三-2504310101-实验报告.docx",
    "张三+2504310101+专题一.docx",
    "张三 2504310101 专题一.docx",
    "张三_2504310101_专题一.docx",
    "张三　2504310101　专题一.docx",  # 全角空格
    "张三2504310101.docx",
    "张三2504310101实验报告.docx",
    "2504310101-张三-专题一.docx",
    "2504310101+张三.docx",
    "2504310101 张三.docx",
    "2504310101_张三.docx",
    "2504310101张三.docx",
    r"C:\fake\张三-2504310101.docx",
]


@pytest.mark.parametrize("file_name", _VALID_FILE_NAMES)
def test_parse_student_identity_accepts_common_formats(file_name):
    identity = parse_student_identity(file_name)

    assert identity.student_id == "2504310101"
    assert identity.name == "张三"


@pytest.mark.parametrize(
    "file_name",
    [
        "实验报告.docx",
        "main.cpp",
        "张三-.docx",
        "2504310101.docx",
        "张三-123-专题一.docx",
        "张三2504310101123.docx",  # 学号超过 12 位
        "",
    ],
)
def test_parse_student_identity_rejects_unrecognized_names(file_name):
    with pytest.raises(ValueError):
        parse_student_identity(file_name)


def test_parse_student_identity_falls_back_to_next_file_name():
    identity = parse_student_identity(
        None, "main.cpp", "张三-2504310101.docx"
    )

    assert identity.student_id == "2504310101"
    assert identity.name == "张三"
