"""批量导入 zip 的纯解析层：不写盘、不碰数据库。

输入是老师上传的整批 zip（一层一个学生单元），输出是每个学生单元的
``StudentUnit``。真正的落盘和入库由 ``marking_service.upload_batch`` 完成。
"""

from __future__ import annotations

import io
import posixpath
import re
import zipfile
from dataclasses import dataclass, field

from automaticgradingagentproject.core.enums.import_issue_enum import (
    ImportIssueCategoryEnum,
    ImportIssueReasonEnum,
)

# 安全上限：防止异常/恶意压缩包撑爆内存或磁盘。
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_ENTRIES = 5000
MAX_UNCOMPRESSED_BYTES = 500 * 1024 * 1024
MAX_NESTED_DEPTH = 2  # 学生 zip 算第 1 层，内部再嵌一层 zip 算第 2 层

# 学生单元名：学号-姓名.zip
_STUDENT_UNIT_RE = re.compile(
    r"^(?P<student_id>[0-9]{8,12})-(?P<name>.+?)\.zip$", re.IGNORECASE
)
_IGNORED_BASENAMES = {".ds_store", "thumbs.db"}
_SUPPORTED_SOURCE_EXTS = {".c", ".cpp"}
_UNSUPPORTED_EXTS = {".doc", ".rar"}


class ZipImportError(ValueError):
    """整批 zip 无法解析时抛出；单学生的文件问题只记录在结果里。"""


class ZipEntryError(ZipImportError):
    """单个条目读取失败；只跳过对应学生，不终止整批。"""


@dataclass(frozen=True, slots=True)
class StudentFile:
    original_name: str
    data: bytes


@dataclass
class StudentUnit:
    student_id: str
    student_name: str
    docx: StudentFile | None = None
    source: StudentFile | None = None
    skip_reason: str | None = None
    notes: list[str] = field(default_factory=list)
    source_name: str = ""                                  # 外层条目原始名
    issue_reason: ImportIssueReasonEnum | None = None      # 阻断型原因
    extra_files: list[str] = field(default_factory=list)   # 多出来的同类文件

    @property
    def issue_category(self) -> ImportIssueCategoryEnum | None:
        return self.issue_reason.category if self.issue_reason else None


@dataclass
class _Budget:
    count: int = 0
    total_size: int = 0


def parse_batch(zip_bytes: bytes) -> list[StudentUnit]:
    """解析整批 zip；结构与文件类型问题尽量降级为单个学生的 skip/notes。"""
    if len(zip_bytes) > MAX_UPLOAD_BYTES:
        raise ZipImportError("zip 文件过大")

    try:
        outer = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as exc:
        raise ZipImportError("上传文件不是有效的 zip") from exc

    budget = _Budget()
    units: list[StudentUnit] = []
    with outer:
        for info in outer.infolist():
            if info.is_dir():
                continue
            name = _decode_zip_name(info)
            source_name = name
            if _is_ignored(name):
                continue

            match = _STUDENT_UNIT_RE.match(
                posixpath.basename(name.replace("\\", "/"))
            )
            if match is None:
                units.append(
                    StudentUnit(
                        student_id="",
                        student_name="",
                        source_name=source_name,
                        skip_reason=f"无法识别学生单元：{name}",
                        issue_reason=ImportIssueReasonEnum.UNRECOGNIZED_UNIT,
                    )
                )
                continue

            student_id = match.group("student_id")
            student_name = match.group("name").strip()
            if not student_name:
                units.append(
                    StudentUnit(
                        student_id=student_id,
                        student_name="",
                        source_name=source_name,
                        skip_reason=f"无法识别学生单元：{source_name}",
                        issue_reason=ImportIssueReasonEnum.UNRECOGNIZED_UNIT,
                    )
                )
                continue
            notes: list[str] = []

            _charge(budget, info)
            if info.flag_bits & 0x1:
                units.append(
                    StudentUnit(
                        student_id=student_id,
                        student_name=student_name,
                        source_name=source_name,
                        skip_reason="学生 zip 已加密，无法读取",
                        issue_reason=ImportIssueReasonEnum.BROKEN_ARCHIVE,
                    )
                )
                continue

            try:
                raw = _read_entry(outer, info)
            except ZipEntryError as exc:
                units.append(
                    StudentUnit(
                        student_id=student_id,
                        student_name=student_name,
                        source_name=source_name,
                        skip_reason=f"学生 zip 读取失败：{exc}",
                        issue_reason=ImportIssueReasonEnum.BROKEN_ARCHIVE,
                    )
                )
                continue
            try:
                student_zip = zipfile.ZipFile(io.BytesIO(raw))
            except zipfile.BadZipFile:
                units.append(
                    StudentUnit(
                        student_id=student_id,
                        student_name=student_name,
                        source_name=source_name,
                        skip_reason="学生单元不是有效的 zip",
                        issue_reason=ImportIssueReasonEnum.BROKEN_ARCHIVE,
                    )
                )
                continue

            files: list[tuple[str, bytes]] = []
            try:
                with student_zip:
                    _expand_zip(
                        student_zip, depth=1, budget=budget, notes=notes, files=files
                    )
            except ZipEntryError as exc:
                units.append(
                    StudentUnit(
                        student_id=student_id,
                        student_name=student_name,
                        source_name=source_name,
                        notes=notes,
                        skip_reason=f"学生单元读取失败：{exc}",
                        issue_reason=ImportIssueReasonEnum.BROKEN_ARCHIVE,
                    )
                )
                continue
            units.append(
                _build_unit(
                    student_id,
                    student_name,
                    source_name=source_name,
                    files=files,
                    notes=notes,
                )
            )

    return units


def _expand_zip(
    zf: zipfile.ZipFile,
    depth: int,
    budget: _Budget,
    notes: list[str],
    files: list[tuple[str, bytes]],
) -> None:
    """递归展开学生单元；嵌套 zip（如杜曼萍）再展开一层。"""
    for info in zf.infolist():
        if info.is_dir():
            continue
        name = _decode_zip_name(info)
        if _is_ignored(name):
            continue

        _charge(budget, info)
        if info.flag_bits & 0x1:
            notes.append(f"{name}: 加密文件，已跳过")
            continue

        if name.lower().endswith(".zip"):
            if depth >= MAX_NESTED_DEPTH:
                notes.append(f"{name}: 嵌套层数过深，已跳过")
                continue
            raw = _read_entry(zf, info)
            try:
                nested = zipfile.ZipFile(io.BytesIO(raw))
            except zipfile.BadZipFile:
                notes.append(f"{name}: 不是有效的 zip，已跳过")
                continue
            with nested:
                _expand_zip(nested, depth + 1, budget, notes, files)
            continue

        files.append((name, _read_entry(zf, info)))


def _build_unit(
    student_id: str,
    student_name: str,
    source_name: str,
    files: list[tuple[str, bytes]],
    notes: list[str],
) -> StudentUnit:
    docx: StudentFile | None = None
    source_candidates: list[tuple[str, bytes]] = []
    extra_files: list[str] = []
    for name, data in files:
        ext = posixpath.splitext(name)[1].lower()
        if ext == ".docx":
            if docx is None:
                docx = StudentFile(original_name=name, data=data)
            else:
                extra_files.append(name)
                notes.append(f"{name}: 多余的报告，只取第一份")
        elif ext in _SUPPORTED_SOURCE_EXTS:
            source_candidates.append((name, data))
        elif ext == ".h":
            notes.append(f"{name}: 头文件，已忽略")
        elif ext in _UNSUPPORTED_EXTS:
            notes.append(f"{name}: 不支持的文件类型，已跳过")
        else:
            notes.append(f"{name}: 未知文件类型，已跳过")

    source = _pick_source(source_candidates, extra_files, notes)

    if docx is None:
        return StudentUnit(
            student_id=student_id,
            student_name=student_name,
            source_name=source_name,
            source=source,
            skip_reason="没有可用的 .docx 报告",
            notes=notes,
            issue_reason=ImportIssueReasonEnum.MISSING_REPORT,
        )
    return StudentUnit(
        student_id=student_id,
        student_name=student_name,
        source_name=source_name,
        docx=docx,
        source=source,
        notes=notes,
        extra_files=extra_files,
    )


def _pick_source(
    candidates: list[tuple[str, bytes]],
    extra_files: list[str],
    notes: list[str],
) -> StudentFile | None:
    """从源码候选中选一份：优先 .cpp，同类取首份；其余记入 extra_files。"""
    if not candidates:
        return None
    chosen_index = next(
        (
            i
            for i, (name, _) in enumerate(candidates)
            if posixpath.splitext(name)[1].lower() == ".cpp"
        ),
        0,
    )
    for i, (name, _) in enumerate(candidates):
        if i == chosen_index:
            continue
        extra_files.append(name)
        notes.append(f"{name}: 多个源码文件，只取其中一份")
    name, data = candidates[chosen_index]
    return StudentFile(original_name=name, data=data)


def _charge(budget: _Budget, info: zipfile.ZipInfo) -> None:
    budget.count += 1
    if budget.count > MAX_ENTRIES:
        raise ZipImportError("zip 条目数超过上限")
    budget.total_size += info.file_size
    if budget.total_size > MAX_UNCOMPRESSED_BYTES:
        raise ZipImportError("zip 解压后总大小超过上限")


def _read_entry(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    try:
        data = zf.read(info)
    except (zipfile.BadZipFile, RuntimeError) as exc:
        raise ZipEntryError(f"{_decode_zip_name(info)}: 读取失败（{exc}）") from exc
    if len(data) != info.file_size:
        raise ZipEntryError(f"{_decode_zip_name(info)}: 文件大小与声明不一致")
    return data


def _decode_zip_name(info: zipfile.ZipInfo) -> str:
    """还原 zip 内文件名。

    有 UTF-8 flag 时 zipfile 已正确解码；否则 zipfile 按 cp437 解码，
    需要回转成原始字节再尝试 UTF-8 / GB18030（兼容 GBK）。
    """
    if info.flag_bits & 0x800:
        return info.filename
    raw = info.filename.encode("cp437", errors="replace")
    for encoding in ("utf-8", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return info.filename


def _is_ignored(name: str) -> bool:
    parts = name.replace("\\", "/").lstrip("/").split("/")
    if "__MACOSX" in parts:
        return True
    return bool(parts) and parts[-1].lower() in _IGNORED_BASENAMES
