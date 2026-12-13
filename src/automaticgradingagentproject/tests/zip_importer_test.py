import io
import zipfile

import pytest

from automaticgradingagentproject.core import zip_importer
from automaticgradingagentproject.core.enums.import_issue_enum import (
    ImportIssueCategoryEnum,
    ImportIssueReasonEnum,
)
from automaticgradingagentproject.core.zip_importer import (
    ZipImportError,
    _decode_zip_name,
    parse_batch,
)


def _zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buffer.getvalue()


def _student_zip(student_id: str, name: str,
                 entries: list[tuple[str, bytes]]) -> tuple[str, bytes]:
    return f"{student_id}-{name}.zip", _zip_bytes(entries)


def test_parse_batch_normal_keeps_original_names():
    data = _zip_bytes([
        _student_zip("2504310101", "郑智怀", [
            ("2504310101-郑智怀-专题一  线性结构（1）.docx", b"docx"),
            ("2504310101-郑智怀-专题一  线性结构.cpp", b"cpp"),
        ]),
    ])

    units = parse_batch(data)

    assert len(units) == 1
    unit = units[0]
    assert unit.student_id == "2504310101"
    assert unit.student_name == "郑智怀"
    assert unit.skip_reason is None
    assert unit.docx is not None
    assert unit.docx.original_name == "2504310101-郑智怀-专题一  线性结构（1）.docx"
    assert unit.docx.data == b"docx"
    assert unit.source is not None
    assert unit.source.data == b"cpp"
    assert unit.source_name == "2504310101-郑智怀.zip"
    assert unit.issue_reason is None
    assert unit.extra_files == []


def test_parse_batch_docx_only_has_no_source():
    data = _zip_bytes([
        _student_zip("2504310107", "钟学杨", [
            ("2504310107-钟学杨-专题一  线性结构.docx", b"docx"),
        ]),
    ])

    unit = parse_batch(data)[0]

    assert unit.docx is not None
    assert unit.source is None
    assert unit.skip_reason is None
    assert unit.issue_reason is None


def test_parse_batch_skips_student_without_docx():
    data = _zip_bytes([
        _student_zip("2504310103", "范睿涵", [
            ("2504310103-范睿涵-专题一  线性结构.c", b"c"),
            ("2504310103-范睿涵-专题一  线性结构（1）.doc", b"doc"),
        ]),
    ])

    unit = parse_batch(data)[0]

    assert unit.docx is None
    assert unit.skip_reason == "没有可用的 .docx 报告"
    assert any(".doc" in note for note in unit.notes)
    assert unit.source is not None
    assert unit.source.data == b"c"
    assert unit.issue_reason is ImportIssueReasonEnum.MISSING_REPORT
    assert unit.issue_category is ImportIssueCategoryEnum.BLOCKING
    assert unit.source_name == "2504310103-范睿涵.zip"


def test_parse_batch_expands_nested_zip():
    nested = _zip_bytes([
        ("2504310130-杜曼萍.docx", b"docx"),
        ("线性结构与排序算法 1.cpp", b"cpp"),
    ])
    data = _zip_bytes([
        _student_zip("2504310130", "杜曼萍", [
            (
                "2504310130-杜曼萍-专题一  线性结构.zip",
                nested,
            ),
        ]),
    ])

    unit = parse_batch(data)[0]

    assert unit.student_id == "2504310130"
    assert unit.student_name == "杜曼萍"
    assert unit.docx is not None
    assert unit.docx.original_name == "2504310130-杜曼萍.docx"
    assert unit.source is not None
    assert unit.source.original_name == "线性结构与排序算法 1.cpp"


def test_parse_batch_multiple_cpp_takes_first():
    data = _zip_bytes([
        _student_zip("2504310102", "刘智涛", [
            ("2504310102-刘智涛-专题一  线性结构（1）.cpp", b"first"),
            ("2504310102-刘智涛-专题一  线性结构.docx", b"docx"),
            ("2504310102-刘智涛-专题一  线性结构（2）.cpp", b"second"),
            ("2504310102-刘智涛-专题一  线性结构（3）.h", b"header"),
        ]),
    ])

    unit = parse_batch(data)[0]

    assert unit.source is not None
    assert unit.source.data == b"first"
    assert any("只取其中一份" in note for note in unit.notes)
    assert any("头文件" in note for note in unit.notes)
    assert unit.extra_files == [
        "2504310102-刘智涛-专题一  线性结构（2）.cpp"
    ]
    assert unit.issue_reason is None


def test_parse_batch_ignores_macos_and_system_files():
    data = _zip_bytes([
        _student_zip("2504310101", "郑智怀", [
            ("__MACOSX/.DS_Store", b"x"),
            (".DS_Store", b"x"),
            ("Thumbs.db", b"x"),
            ("2504310101-郑智怀-专题一  线性结构.docx", b"docx"),
        ]),
    ])

    unit = parse_batch(data)[0]

    assert unit.docx is not None
    assert unit.source is None
    assert not any("DS_Store" in note for note in unit.notes)


def test_parse_batch_marks_unrecognized_outer_entry():
    data = _zip_bytes([
        ("说明.txt", b"hello"),
    ])

    unit = parse_batch(data)[0]

    assert unit.student_id == ""
    assert "无法识别学生单元" in unit.skip_reason
    assert unit.issue_reason is ImportIssueReasonEnum.UNRECOGNIZED_UNIT
    assert unit.issue_category is ImportIssueCategoryEnum.BLOCKING
    assert unit.source_name == "说明.txt"


def test_parse_batch_accepts_uppercase_extensions():
    data = _zip_bytes([
        _student_zip("2504310105", "秦嘉锋", [
            ("2504310105-秦嘉锋-专题一  线性结构.DOCX", b"docx"),
            ("2504310105-秦嘉锋-专题一  线性结构.CPP", b"cpp"),
        ]),
    ])

    unit = parse_batch(data)[0]

    assert unit.docx is not None
    assert unit.source is not None


def test_parse_batch_rejects_corrupt_zip():
    with pytest.raises(ZipImportError):
        parse_batch(b"not a zip")


def test_corrupt_entry_only_skips_that_student(monkeypatch):
    real_read_entry = zip_importer._read_entry

    def fake_read_entry(zf, info):
        if "钟学杨" in zip_importer._decode_zip_name(info):
            raise zip_importer.ZipEntryError("boom")
        return real_read_entry(zf, info)

    monkeypatch.setattr(zip_importer, "_read_entry", fake_read_entry)
    data = _zip_bytes([
        _student_zip("2504310101", "郑智怀", [
            ("2504310101-郑智怀-专题一  线性结构.docx", b"docx"),
        ]),
        _student_zip("2504310107", "钟学杨", [
            ("2504310107-钟学杨-专题一  线性结构.docx", b"docx"),
        ]),
    ])

    units = parse_batch(data)

    assert units[0].skip_reason is None
    assert units[1].student_id == "2504310107"
    assert "读取失败" in units[1].skip_reason
    assert units[1].issue_reason is ImportIssueReasonEnum.BROKEN_ARCHIVE
    assert units[1].source_name == "2504310107-钟学杨.zip"


def test_decode_zip_name_restores_gbk_without_utf8_flag():
    info = zipfile.ZipInfo()
    info.filename = "2504310130-杜曼萍.docx".encode("gbk").decode("cp437")
    info.flag_bits = 0

    assert _decode_zip_name(info) == "2504310130-杜曼萍.docx"


def test_decode_zip_name_uses_filename_when_utf8_flag_set():
    info = zipfile.ZipInfo()
    info.filename = "2504310130-杜曼萍.docx"
    info.flag_bits = 0x800

    assert _decode_zip_name(info) == "2504310130-杜曼萍.docx"


def test_parse_batch_marks_broken_student_archive():
    data = _zip_bytes([
        ("2504310101-郑智怀.zip", b"not a zip"),
    ])

    unit = parse_batch(data)[0]

    assert unit.student_id == "2504310101"
    assert unit.issue_reason is ImportIssueReasonEnum.BROKEN_ARCHIVE
    assert unit.issue_category is ImportIssueCategoryEnum.BLOCKING
    assert unit.source_name == "2504310101-郑智怀.zip"
    assert "不是有效的 zip" in unit.skip_reason


def test_parse_batch_rejects_blank_student_name():
    data = _zip_bytes([
        ("2504310101-   .zip", b"whatever"),
    ])

    unit = parse_batch(data)[0]

    assert unit.student_id == "2504310101"
    assert unit.issue_reason is ImportIssueReasonEnum.UNRECOGNIZED_UNIT
    assert unit.source_name == "2504310101-   .zip"
    assert "无法识别学生单元" in unit.skip_reason


def test_parse_batch_multiple_docx_takes_first_and_records_extra():
    data = _zip_bytes([
        _student_zip("2504310101", "郑智怀", [
            ("a.docx", b"docx1"),
            ("b.docx", b"docx2"),
            ("main.cpp", b"cpp"),
        ]),
    ])

    unit = parse_batch(data)[0]

    assert unit.docx is not None
    assert unit.docx.original_name == "a.docx"
    assert unit.extra_files == ["b.docx"]
    assert any("多余的报告" in note for note in unit.notes)
