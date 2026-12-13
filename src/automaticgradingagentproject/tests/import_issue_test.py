import io
import zipfile

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from automaticgradingagentproject.core import save_upload_file as save_upload_module
from automaticgradingagentproject.core.database import Base
from automaticgradingagentproject.core.enums.import_issue_enum import (
    ImportIssueCategoryEnum,
    ImportIssueReasonEnum,
)
from automaticgradingagentproject.core.enums.student_source_enum import (
    StudentSourceEnum,
)
from automaticgradingagentproject.core.exception import (
    ImportIssueNotFound,
    TopicNotFound,
)
from automaticgradingagentproject.models.import_issue import ImportIssue
from automaticgradingagentproject.models.marking import Topic
from automaticgradingagentproject.models.student import Student
from automaticgradingagentproject.models.teacher import Teacher
from automaticgradingagentproject.schemas.markingschemas import (
    ImportIssueOut,
    UploadBatchItem,
)
from automaticgradingagentproject.services import marking_service


@pytest.mark.parametrize(
    ("reason", "category"),
    [
        (ImportIssueReasonEnum.UNRECOGNIZED_UNIT, ImportIssueCategoryEnum.BLOCKING),
        (ImportIssueReasonEnum.MISSING_REPORT, ImportIssueCategoryEnum.BLOCKING),
        (ImportIssueReasonEnum.BROKEN_ARCHIVE, ImportIssueCategoryEnum.BLOCKING),
        (ImportIssueReasonEnum.EXTRA_FILES, ImportIssueCategoryEnum.DEGRADED),
        (ImportIssueReasonEnum.EXIST_FILE, ImportIssueCategoryEnum.DEGRADED),
        (ImportIssueReasonEnum.MISSING_SOURCE, ImportIssueCategoryEnum.DEGRADED),
        (ImportIssueReasonEnum.OWNER_CONFLICT, ImportIssueCategoryEnum.CONFLICT),
        (ImportIssueReasonEnum.NAME_MISMATCH, ImportIssueCategoryEnum.CONFLICT),
        (ImportIssueReasonEnum.SYSTEM_ERROR, ImportIssueCategoryEnum.FAULT),
    ],
)
def test_import_issue_reason_maps_to_category(reason, category):
    assert reason.category is category


def test_enum_values_are_stable():
    assert ImportIssueCategoryEnum.BLOCKING.value == "A"
    assert ImportIssueCategoryEnum.DEGRADED.value == "B"
    assert ImportIssueCategoryEnum.CONFLICT.value == "C"
    assert ImportIssueCategoryEnum.FAULT.value == "D"
    assert ImportIssueReasonEnum.UNRECOGNIZED_UNIT.value == "unrecognized_unit"
    assert ImportIssueReasonEnum.MISSING_REPORT.value == "missing_report"
    assert ImportIssueReasonEnum.BROKEN_ARCHIVE.value == "broken_archive"
    assert ImportIssueReasonEnum.EXTRA_FILES.value == "extra_files"
    assert ImportIssueReasonEnum.EXIST_FILE.value == "exist_file"
    assert ImportIssueReasonEnum.MISSING_SOURCE.value == "missing_source"
    assert ImportIssueReasonEnum.OWNER_CONFLICT.value == "owner_conflict"
    assert ImportIssueReasonEnum.NAME_MISMATCH.value == "name_mismatch"
    assert ImportIssueReasonEnum.SYSTEM_ERROR.value == "system_error"
    assert StudentSourceEnum.BATCH.value == "batch"
    assert StudentSourceEnum.MANUAL.value == "manual"


def _engine():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine


def _teacher(db: Session, name: str = "老师") -> Teacher:
    teacher = Teacher(name=name, password_hash="hash")
    db.add(teacher)
    db.flush()
    return teacher


def _issue(teacher_id: int, dedupe_key: str = "2504310101",
           topic_id: int = 1) -> ImportIssue:
    return ImportIssue(
        teacher_id=teacher_id,
        topic_id=topic_id,
        category="A",
        reason="missing_report",
        student_id=dedupe_key,
        student_name="张三",
        source_name="2504310101-张三.zip",
        dedupe_key=dedupe_key,
        message="没有可用的 .docx 报告",
    )


def test_student_source_defaults_to_manual():
    engine = _engine()
    try:
        with Session(engine) as db:
            db.add(Student(student_id="2504310101", name="张三"))
            db.commit()

            assert db.scalars(select(Student)).one().source == "manual"
    finally:
        engine.dispose()


def test_import_issue_reason_code_property_returns_reason_column():
    issue = _issue(1)

    assert issue.reason_code == "missing_report"


def test_import_issue_is_unique_per_teacher_topic_and_dedupe_key():
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.add(_issue(teacher.id))
            db.commit()

            db.add(_issue(teacher.id))
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
    finally:
        engine.dispose()


def test_import_issue_allows_same_dedupe_key_for_another_teacher():
    engine = _engine()
    try:
        with Session(engine) as db:
            owner = _teacher(db, "owner")
            other = _teacher(db, "other")
            db.add_all([_issue(owner.id), _issue(other.id)])
            db.commit()

            assert db.scalar(
                select(ImportIssue).where(ImportIssue.teacher_id == other.id)
            ) is not None
    finally:
        engine.dispose()


def _zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buffer.getvalue()


def _student(student_id: str, name: str,
             entries: list[tuple[str, bytes]]) -> tuple[str, bytes]:
    return f"{student_id}-{name}.zip", _zip_bytes(entries)


def _normal_batch() -> bytes:
    return _zip_bytes([
        _student("2504310101", "郑智怀", [
            ("2504310101-郑智怀-专题一.docx", b"docx"),
            ("2504310101-郑智怀-专题一.cpp", b"cpp"),
        ]),
    ])


def _add_topic(db: Session, topic_id: int = 1) -> None:
    db.add(Topic(id=topic_id, name=f"topic{topic_id}", total_score=100))
    db.commit()


def _issues(db: Session) -> list[ImportIssue]:
    return list(db.scalars(select(ImportIssue)).all())


def test_upload_batch_records_unrecognized_unit(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)
            data = _zip_bytes([("说明.txt", b"hello")])

            result = marking_service.upload_batch(db, data, 1, teacher.id)

            assert result["skipped"] == 1
            assert result["items"][0]["category"] == "A"
            assert result["items"][0]["reason_code"] == "unrecognized_unit"
            assert result["issue_counts"]["A"] == 1
            db.expire_all()
            issue = _issues(db)[0]
            assert issue.dedupe_key == "file:说明.txt"
            assert issue.source_name == "说明.txt"
            assert issue.student_id is None
            assert issue.reason == "unrecognized_unit"
    finally:
        engine.dispose()


def test_upload_batch_records_missing_report(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)
            data = _zip_bytes([
                _student("2504310103", "范睿涵", [
                    ("2504310103-范睿涵-专题一.c", b"c"),
                    ("2504310103-范睿涵-专题一.doc", b"doc"),
                ]),
            ])

            result = marking_service.upload_batch(db, data, 1, teacher.id)

            assert result["skipped"] == 1
            assert result["items"][0]["reason_code"] == "missing_report"
            db.expire_all()
            issue = _issues(db)[0]
            assert issue.reason == "missing_report"
            assert issue.student_id == "2504310103"
            assert ".doc" in issue.message
            assert ".c" not in issue.message
    finally:
        engine.dispose()


def test_upload_batch_records_broken_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)
            data = _zip_bytes([("2504310101-郑智怀.zip", b"not a zip")])

            result = marking_service.upload_batch(db, data, 1, teacher.id)

            assert result["items"][0]["reason_code"] == "broken_archive"
            db.expire_all()
            issue = _issues(db)[0]
            assert issue.reason == "broken_archive"
            assert issue.student_id == "2504310101"
            assert issue.source_name == "2504310101-郑智怀.zip"
    finally:
        engine.dispose()


def test_upload_batch_records_extra_files(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)
            data = _zip_bytes([
                _student("2504310101", "郑智怀", [
                    ("a.docx", b"d1"),
                    ("b.docx", b"d2"),
                    ("m.cpp", b"cpp"),
                    ("n.cpp", b"cpp2"),
                ]),
            ])

            result = marking_service.upload_batch(db, data, 1, teacher.id)

            assert result["imported"] == 1
            assert result["items"][0]["reason_code"] == "extra_files"
            db.expire_all()
            issue = _issues(db)[0]
            assert issue.reason == "extra_files"
            assert "b.docx" in issue.message
            assert "n.cpp" in issue.message
    finally:
        engine.dispose()


def test_upload_batch_records_missing_source(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)
            data = _zip_bytes([
                _student("2504310101", "郑智怀", [
                    ("2504310101-郑智怀-专题一.docx", b"docx"),
                ]),
            ])

            result = marking_service.upload_batch(db, data, 1, teacher.id)

            assert result["imported"] == 1
            assert result["items"][0]["reason_code"] == "missing_source"
            db.expire_all()
            issue = _issues(db)[0]
            assert issue.reason == "missing_source"
            assert "没有可用的 .c/.cpp" in issue.message
    finally:
        engine.dispose()


def test_upload_batch_combined_degradation_keeps_one_row(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)
            data = _zip_bytes([
                _student("2504310101", "郑智怀", [
                    ("a.docx", b"d1"),
                    ("b.docx", b"d2"),
                ]),
            ])

            result = marking_service.upload_batch(db, data, 1, teacher.id)

            assert result["imported"] == 1
            db.expire_all()
            issues = _issues(db)
            assert len(issues) == 1
            assert issues[0].reason == "missing_source"
            assert "没有可用的 .c/.cpp" in issues[0].message
            assert "多余的报告" in issues[0].message
    finally:
        engine.dispose()


def test_exist_file_dedupes_and_moves_last_seen(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)

            first = marking_service.upload_batch(
                db, _normal_batch(), 1, teacher.id
            )
            assert first["imported"] == 1
            db.expire_all()
            assert _issues(db) == []

            second = marking_service.upload_batch(
                db, _normal_batch(), 1, teacher.id
            )
            assert second["skipped"] == 1
            assert second["items"][0]["reason_code"] == "exist_file"
            db.expire_all()
            issue = _issues(db)[0]
            issue_id = issue.id
            first_seen = issue.first_seen_at

            marking_service.upload_batch(db, _normal_batch(), 1, teacher.id)
            db.expire_all()
            issues = _issues(db)
            assert len(issues) == 1
            assert issues[0].id == issue_id
            assert issues[0].first_seen_at == first_seen
            assert issues[0].last_seen_at > first_seen
    finally:
        engine.dispose()


def test_ignored_issue_reactivates_on_recurrence(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)
            missing_report = _zip_bytes([
                _student("2504310103", "范睿涵", [
                    ("2504310103-范睿涵-专题一.doc", b"doc"),
                ]),
            ])

            marking_service.upload_batch(db, missing_report, 1, teacher.id)
            db.expire_all()
            issue = _issues(db)[0]
            issue_id = issue.id
            first_seen = issue.first_seen_at

            marking_service.ignore_import_issue(db, teacher.id, issue_id)
            db.expire_all()
            assert _issues(db)[0].resolved_at is not None
            assert marking_service.list_import_issues(
                db, teacher.id, topic_id=1
            )["total"] == 0
            assert marking_service.list_import_issues(
                db, teacher.id, topic_id=1, include_resolved=True
            )["total"] == 1

            marking_service.upload_batch(db, missing_report, 1, teacher.id)
            db.expire_all()
            issue = _issues(db)[0]
            assert issue.id == issue_id
            assert issue.resolved_at is None
            assert issue.first_seen_at == first_seen
            assert issue.last_seen_at > first_seen
    finally:
        engine.dispose()


def test_import_issues_are_teacher_scoped(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            owner = _teacher(db, "owner")
            other = _teacher(db, "other")
            _add_topic(db)
            data = _zip_bytes([("说明.txt", b"hello")])

            marking_service.upload_batch(db, data, 1, owner.id)
            db.expire_all()
            issue = _issues(db)[0]

            assert marking_service.list_import_issues(
                db, owner.id, topic_id=1
            )["total"] == 1
            assert marking_service.list_import_issues(
                db, other.id, topic_id=1
            )["total"] == 0
            with pytest.raises(ImportIssueNotFound):
                marking_service.ignore_import_issue(db, other.id, issue.id)
    finally:
        engine.dispose()


def test_owner_conflict_is_recorded_for_uploading_teacher(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            owner = _teacher(db, "owner")
            other = _teacher(db, "other")
            _add_topic(db)

            first = marking_service.upload_batch(
                db, _normal_batch(), 1, owner.id
            )
            assert first["imported"] == 1

            second = marking_service.upload_batch(
                db, _normal_batch(), 1, other.id
            )

            assert second["failed"] == 1
            assert second["items"][0]["reason_code"] == "owner_conflict"
            db.expire_all()
            issues = _issues(db)
            assert len(issues) == 1
            assert issues[0].teacher_id == other.id
            assert issues[0].reason == "owner_conflict"
            assert issues[0].student_id == "2504310101"
    finally:
        engine.dispose()


def test_name_mismatch_for_batch_sourced_student(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)
            db.add(Student(
                student_id="2504310101",
                name="旧名",
                teacher_id=teacher.id,
                source=StudentSourceEnum.BATCH.value,
            ))
            db.commit()

            result = marking_service.upload_batch(
                db, _normal_batch(), 1, teacher.id
            )

            assert result["failed"] == 1
            assert result["items"][0]["reason_code"] == "name_mismatch"
            db.expire_all()
            student = db.scalars(select(Student)).one()
            assert student.name == "旧名"
            assert student.source == "batch"
            assert _issues(db)[0].reason == "name_mismatch"
    finally:
        engine.dispose()


def test_manual_student_name_is_overwritten_silently(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)
            db.add(Student(
                student_id="2504310101",
                name="旧名",
                teacher_id=teacher.id,
                source=StudentSourceEnum.MANUAL.value,
            ))
            db.commit()

            result = marking_service.upload_batch(
                db, _normal_batch(), 1, teacher.id
            )

            assert result["imported"] == 1
            db.expire_all()
            student = db.scalars(select(Student)).one()
            assert student.name == "郑智怀"
            assert student.source == "batch"
            assert _issues(db) == []
    finally:
        engine.dispose()


def test_system_error_is_recorded_and_files_cleaned(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(marking_service, "_sha256", lambda _: "same-hash")
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)
            data = _zip_bytes([
                _student("2504310101", "郑智怀", [
                    ("2504310101-郑智怀-专题一.docx", b"docx1"),
                    ("2504310101-郑智怀-专题一.cpp", b"cpp1"),
                ]),
                _student("2504310107", "钟学杨", [
                    ("2504310107-钟学杨-专题一.docx", b"docx2"),
                    ("2504310107-钟学杨-专题一.cpp", b"cpp2"),
                ]),
            ])

            result = marking_service.upload_batch(db, data, 1, teacher.id)

            assert result["imported"] == 1
            assert result["failed"] == 1
            assert result["items"][1]["reason_code"] == "system_error"
            assert result["items"][1]["category"] == "D"
            db.expire_all()
            issue = _issues(db)[0]
            assert issue.reason == "system_error"
            assert issue.student_id == "2504310107"
            assert "IntegrityError" in issue.message
            assert len(list(tmp_path.iterdir())) == 2
    finally:
        engine.dispose()


def test_disk_permission_error_is_system_error(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))

    def fail_save(*args, **kwargs):
        raise PermissionError("upload dir is read-only")

    monkeypatch.setattr(marking_service, "save_bytes", fail_save)
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)

            result = marking_service.upload_batch(
                db, _normal_batch(), 1, teacher.id
            )

            assert result["failed"] == 1
            assert result["items"][0]["category"] == "D"
            assert result["items"][0]["reason_code"] == "system_error"
            db.expire_all()
            issue = _issues(db)[0]
            assert issue.reason == "system_error"
            assert "PermissionError" in issue.message
    finally:
        engine.dispose()


def test_batch_level_failures_are_not_persisted(tmp_path, monkeypatch):
    monkeypatch.setattr(save_upload_module, "UPLOAD_DIR", str(tmp_path))
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)

            with pytest.raises(ValueError):
                marking_service.upload_batch(db, b"not a zip", 1, teacher.id)
            with pytest.raises(TopicNotFound):
                marking_service.upload_batch(
                    db, _normal_batch(), 99, teacher.id
                )

            db.expire_all()
            assert _issues(db) == []
    finally:
        engine.dispose()


def test_list_import_issues_filters_and_pagination():
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.commit()
            for student_id, reason, topic_id in [
                ("1", ImportIssueReasonEnum.MISSING_REPORT, 1),
                ("2", ImportIssueReasonEnum.EXTRA_FILES, 1),
                ("3", ImportIssueReasonEnum.OWNER_CONFLICT, 2),
            ]:
                marking_service.record_issue(
                    db,
                    teacher_id=teacher.id,
                    topic_id=topic_id,
                    reason=reason,
                    student_id=student_id,
                    student_name=f"学生{student_id}",
                    source_name=f"{student_id}-学生{student_id}.zip",
                    message=f"msg-{student_id}",
                )
            db.commit()

            topic1 = marking_service.list_import_issues(
                db, teacher.id, topic_id=1
            )
            assert topic1["total"] == 2
            degraded = marking_service.list_import_issues(
                db,
                teacher.id,
                topic_id=1,
                category=ImportIssueCategoryEnum.DEGRADED,
            )
            assert degraded["total"] == 1
            by_reason = marking_service.list_import_issues(
                db,
                teacher.id,
                topic_id=1,
                reason_code=ImportIssueReasonEnum.MISSING_REPORT,
            )
            assert by_reason["total"] == 1
            page = marking_service.list_import_issues(
                db, teacher.id, topic_id=1, page=2, size=1
            )
            assert page["total"] == 2
            assert len(page["items"]) == 1
    finally:
        engine.dispose()


def test_record_issue_dedupe_key_prefix_avoids_collision():
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.commit()
            marking_service.record_issue(
                db,
                teacher_id=teacher.id,
                topic_id=1,
                reason=ImportIssueReasonEnum.MISSING_REPORT,
                student_id="123",
                student_name="A",
                source_name="123-A.zip",
                message="numeric",
            )
            marking_service.record_issue(
                db,
                teacher_id=teacher.id,
                topic_id=1,
                reason=ImportIssueReasonEnum.SYSTEM_ERROR,
                student_id=None,
                student_name=None,
                source_name="123",
                message="file",
            )
            db.commit()

            keys = {issue.dedupe_key for issue in _issues(db)}
            assert keys == {"123", "file:123"}
    finally:
        engine.dispose()


def test_record_issue_blank_source_name_falls_back_to_unknown():
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            db.commit()

            issue = marking_service.record_issue(
                db,
                teacher_id=teacher.id,
                topic_id=1,
                reason=ImportIssueReasonEnum.SYSTEM_ERROR,
                student_id=None,
                student_name=None,
                source_name="",
                message="file",
            )
            db.commit()

            assert issue.dedupe_key == "file:unknown"
            assert issue.source_name == "unknown"
    finally:
        engine.dispose()


def test_upload_batch_item_serializes_structured_fields():
    item = UploadBatchItem(
        student_id="1",
        student_name="A",
        status="skipped",
        reason="没有可用的 .docx 报告",
        category=ImportIssueCategoryEnum.BLOCKING,
        reason_code=ImportIssueReasonEnum.MISSING_REPORT,
    )

    data = item.model_dump(mode="json")

    assert data["category"] == "A"
    assert data["reason_code"] == "missing_report"
    assert data["reason"] == "没有可用的 .docx 报告"


def test_import_issue_out_reads_orm_attributes():
    issue = _issue(1)
    issue.id = 1

    out = ImportIssueOut.model_validate(issue)

    assert out.category is ImportIssueCategoryEnum.BLOCKING
    assert out.reason_code is ImportIssueReasonEnum.MISSING_REPORT
    assert out.source_name == "2504310101-张三.zip"


def test_import_issue_routes_are_registered():
    from automaticgradingagentproject.main import app

    paths = app.openapi()["paths"]

    assert "/marking/import_issues" in paths
    assert "/marking/import_issues/{issue_id}/ignore" in paths


def test_delete_topic_removes_import_issues():
    engine = _engine()
    try:
        with Session(engine) as db:
            teacher = _teacher(db)
            _add_topic(db)
            marking_service.record_issue(
                db,
                teacher_id=teacher.id,
                topic_id=1,
                reason=ImportIssueReasonEnum.MISSING_REPORT,
                student_id="1",
                student_name="A",
                source_name="1-A.zip",
                message="msg",
            )
            db.commit()
            assert db.query(ImportIssue).count() == 1

            marking_service.delete_topic(db, 1)

            assert db.query(ImportIssue).count() == 0
    finally:
        engine.dispose()
