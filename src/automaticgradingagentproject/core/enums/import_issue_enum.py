from enum import Enum


class ImportIssueCategoryEnum(str, Enum):
    """批量导入问题的四类划分，聚焦流水线能否推进、由谁介入。"""

    BLOCKING = "A"   # 材料无法进入批阅流程
    DEGRADED = "B"   # 可以进入流程，但结果不保证可信
    CONFLICT = "C"   # 数据归属需要裁决，重交无用
    FAULT = "D"      # 系统自身故障


class ImportIssueReasonEnum(str, Enum):
    """可穷举的问题原因；每个 reason 只属于一个类别。"""

    UNRECOGNIZED_UNIT = "unrecognized_unit"
    MISSING_REPORT = "missing_report"
    BROKEN_ARCHIVE = "broken_archive"
    EXTRA_FILES = "extra_files"
    EXIST_FILE = "exist_file"
    MISSING_SOURCE = "missing_source"
    OWNER_CONFLICT = "owner_conflict"
    NAME_MISMATCH = "name_mismatch"
    SYSTEM_ERROR = "system_error"

    @property
    def category(self) -> ImportIssueCategoryEnum:
        return _REASON_TO_CATEGORY[self]


_REASON_TO_CATEGORY: dict[ImportIssueReasonEnum, ImportIssueCategoryEnum] = {
    ImportIssueReasonEnum.UNRECOGNIZED_UNIT: ImportIssueCategoryEnum.BLOCKING,
    ImportIssueReasonEnum.MISSING_REPORT: ImportIssueCategoryEnum.BLOCKING,
    ImportIssueReasonEnum.BROKEN_ARCHIVE: ImportIssueCategoryEnum.BLOCKING,
    ImportIssueReasonEnum.EXTRA_FILES: ImportIssueCategoryEnum.DEGRADED,
    ImportIssueReasonEnum.EXIST_FILE: ImportIssueCategoryEnum.DEGRADED,
    ImportIssueReasonEnum.MISSING_SOURCE: ImportIssueCategoryEnum.DEGRADED,
    ImportIssueReasonEnum.OWNER_CONFLICT: ImportIssueCategoryEnum.CONFLICT,
    ImportIssueReasonEnum.NAME_MISMATCH: ImportIssueCategoryEnum.CONFLICT,
    ImportIssueReasonEnum.SYSTEM_ERROR: ImportIssueCategoryEnum.FAULT,
}
