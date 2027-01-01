import logging
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from automaticgradingagentproject.core.enums.import_issue_enum import (
    ImportIssueCategoryEnum,
    ImportIssueReasonEnum,
)
from automaticgradingagentproject.core.enums.rule_type_enum import RuleTypeEnum
from automaticgradingagentproject.core.enums.student_source_enum import (
    StudentSourceEnum,
)
from automaticgradingagentproject.core.exception import (
    ImportIssueNotFound,
    RuleNotFound,
    StudentNameMismatch,
    StudentOwnedByOtherTeacher,
    TopicNotFound,
)
from automaticgradingagentproject.core.hash import _sha256
from automaticgradingagentproject.core.save_upload_file import SavedUpload, save_bytes
from automaticgradingagentproject.core.score.rule_types import (
    ALLOWED_RULE_TYPE_VALUES,
    RULE_TYPE_META,
    SCORING_RULE_TYPES,
    SYSTEM_RULE_NAMES,
    normalize_rule_type,
    validate_rule_weights,
)
from automaticgradingagentproject.core.score.score import GUARANTEED_SCORE
from automaticgradingagentproject.core.xlsx import (
    MarkingResultRow,
    build_results_workbook,
    marking_status,
)
from automaticgradingagentproject.core.zip_importer import StudentUnit, parse_batch
from automaticgradingagentproject.models import marking
from automaticgradingagentproject.models.import_issue import ImportIssue
from automaticgradingagentproject.models.student import Student
from automaticgradingagentproject.repositories import markingdao
from automaticgradingagentproject.repositories.importissuedao import ImportIssueDao

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    """naive UTC，保留微秒；与 SQLite CURRENT_TIMESTAMP 同一时间基准。"""
    return datetime.now(UTC).replace(tzinfo=None)


def _get_or_create_student(
    db: Session,
    teacher_id: int,
    student_id: str,
    student_name: str,
    *,
    source: StudentSourceEnum = StudentSourceEnum.MANUAL,
    class_name: str | None = None,
) -> Student:
    """按学号查学生档案；不存在则挂到当前老师名下。

    学号全局唯一。已被其他老师建档时拒绝，避免静默抢占；
    teacher_id 为空（迁移遗留）时由当前老师认领。

    source=BATCH 时批量导入的包名视为系统权威：库中来源为 manual 的档案
    静默更新姓名并升级为 batch；来源已是 batch 且姓名不同，才判姓名冲突。
    单份上传保持 source=MANUAL，不覆盖库中姓名。

    class_name 仅在新建档案或库中班级为空时写入，不覆盖已有班级。
    """
    student_id = (student_id or "").strip()
    student_name = (student_name or "").strip()
    if not student_id or not student_name:
        raise ValueError("学号和姓名不能为空")
    normalized_class = (class_name or "").strip() or None

    student = db.execute(
        select(Student).where(Student.student_id == student_id)
    ).scalar_one_or_none()
    if student is None:
        student = Student(
            student_id=student_id,
            name=student_name,
            teacher_id=teacher_id,
            source=source.value,
            class_name=normalized_class,
        )
        db.add(student)
        db.flush()
        return student

    if student.teacher_id is not None and student.teacher_id != teacher_id:
        raise StudentOwnedByOtherTeacher(student_id)
    if student.teacher_id is None:
        student.teacher_id = teacher_id
    if normalized_class and not (student.class_name or "").strip():
        student.class_name = normalized_class

    if source is StudentSourceEnum.BATCH:
        current = student.source or StudentSourceEnum.MANUAL.value
        if current == StudentSourceEnum.BATCH.value:
            if student.name.strip() != student_name:
                raise StudentNameMismatch(
                    student.student_id, student.name, student_name
                )
        else:
            student.name = student_name
            student.source = StudentSourceEnum.BATCH.value
    return student


def record_issue(
    db: Session,
    *,
    teacher_id: int,
    topic_id: int,
    reason: ImportIssueReasonEnum,
    student_id: str | None,
    student_name: str | None,
    source_name: str,
    message: str,
) -> ImportIssue:
    """按 (teacher_id, topic_id, dedupe_key) 原子 upsert 一条导入问题。

    重复出现时更新类别/原因/说明与 last_seen_at，并清空 resolved_at
    重新激活；first_seen_at 只在首次插入时写。
    """
    reason = ImportIssueReasonEnum(reason)
    sid = (student_id or "").strip() or None
    sname = (student_name or "").strip() or None
    src = (source_name or "").strip() or "unknown"
    dedupe_key = sid if sid else f"file:{src}"
    now = _utcnow()

    values = {
        "teacher_id": teacher_id,
        "topic_id": topic_id,
        "category": reason.category.value,
        "reason": reason.value,
        "student_id": sid,
        "student_name": sname,
        "source_name": src,
        "dedupe_key": dedupe_key,
        "message": message or reason.value,
        "first_seen_at": now,
        "last_seen_at": now,
    }
    stmt = (
        sqlite_insert(ImportIssue)
        .values(**values)
        .on_conflict_do_update(
            index_elements=["teacher_id", "topic_id", "dedupe_key"],
            set_={
                "category": values["category"],
                "reason": values["reason"],
                "student_name": values["student_name"],
                "source_name": values["source_name"],
                "message": values["message"],
                "last_seen_at": now,
                "resolved_at": None,
            },
        )
    )
    db.execute(stmt)
    db.flush()
    return db.execute(
        select(ImportIssue)
        .where(
            ImportIssue.teacher_id == teacher_id,
            ImportIssue.topic_id == topic_id,
            ImportIssue.dedupe_key == dedupe_key,
        )
        .execution_options(populate_existing=True)
    ).scalar_one()


def _persist_issue(
    db: Session,
    *,
    teacher_id: int,
    topic_id: int,
    unit: StudentUnit,
    reason: ImportIssueReasonEnum | None,
    message: str | None,
) -> ImportIssue | None:
    """尽力而为地落库问题：写失败只记日志，不影响批量整体返回。"""
    if reason is None:
        return None
    try:
        issue = record_issue(
            db,
            teacher_id=teacher_id,
            topic_id=topic_id,
            reason=reason,
            student_id=unit.student_id or None,
            student_name=unit.student_name or None,
            source_name=unit.source_name,
            message=message or reason.value,
        )
        db.commit()
        return issue
    except Exception:
        db.rollback()
        logger.exception(
            "导入问题落库失败 student_id=%s source_name=%s reason=%s",
            unit.student_id,
            unit.source_name,
            reason.value,
        )
        return None


def _latest_row(db: Session, model, student_id: str, topic_id: int):
    return db.execute(
        select(model)
        .where(model.student_id == student_id, model.topic_id == topic_id)
        .order_by(model.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def _upsert_submission(
    db: Session,
    student: Student,
    document: SavedUpload,
    source_code: SavedUpload,
    topic_id: int,
    *,
    is_placeholder: bool = False,
) -> tuple[int, int, bool, list[str]]:
    """在调用方事务内 upsert 该生该专题的作业行与评论行。

    返回 (doc_id, code_id, overwritten, 旧文件路径)；不提交事务，
    旧文件由调用方在 commit 成功后删除。

    ``is_placeholder`` 标识本次源码是否为系统生成的空占位：无论新建还是
    复用旧 code_row，占位标记都跟随本次上传刷新，补交真实源码时置 False。
    """
    canonical_id = student.student_id
    canonical_name = student.name
    old_paths: list[str] = []

    try:
        # 优先复用最新一条关联完整的批阅记录；找不到时再分别找可复用的作业行，
        # 以便修复“评论行还在但作业行被删”的残缺数据。
        comment_row = db.execute(
            select(marking.LLMComment)
            .where(
                marking.LLMComment.student_id == canonical_id,
                marking.LLMComment.topic_id == topic_id,
                marking.LLMComment.document_id.in_(select(marking.Document.id)),
                marking.LLMComment.code_id.in_(select(marking.Code.id)),
            )
            .order_by(marking.LLMComment.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if comment_row is None:
            comment_row = db.execute(
                select(marking.LLMComment)
                .where(
                    marking.LLMComment.student_id == canonical_id,
                    marking.LLMComment.topic_id == topic_id,
                )
                .order_by(marking.LLMComment.id.desc())
                .limit(1)
            ).scalar_one_or_none()

        doc_row = (
            db.get(marking.Document, comment_row.document_id)
            if comment_row is not None else None
        )
        code_row = (
            db.get(marking.Code, comment_row.code_id)
            if comment_row is not None else None
        )
        if doc_row is None:
            doc_row = _latest_row(db, marking.Document, canonical_id, topic_id)
        if code_row is None:
            code_row = _latest_row(db, marking.Code, canonical_id, topic_id)

        overwritten = any(
            row is not None for row in (comment_row, doc_row, code_row)
        )

        if doc_row is None:
            doc_row = marking.Document(
                word_doc=document.path,
                file_name=document.file_name,
                content_hash=_sha256(document.path),
                student_id=canonical_id,
                topic_id=topic_id,
            )
            db.add(doc_row)
            db.flush()
        else:
            old_paths.append(doc_row.word_doc)
            doc_row.word_doc = document.path
            doc_row.file_name = document.file_name
            doc_row.content_hash = _sha256(document.path)
            doc_row.student_id = canonical_id
            doc_row.topic_id = topic_id

        if code_row is None:
            code_row = marking.Code(
                source_code=source_code.path,
                file_name=source_code.file_name,
                content_hash=_sha256(source_code.path),
                student_id=canonical_id,
                topic_id=topic_id,
                is_placeholder=is_placeholder,
            )
            db.add(code_row)
            db.flush()
        else:
            old_paths.append(code_row.source_code)
            code_row.source_code = source_code.path
            code_row.file_name = source_code.file_name
            code_row.content_hash = _sha256(source_code.path)
            code_row.student_id = canonical_id
            code_row.topic_id = topic_id
            # 占位标记跟随本次上传刷新：补交真实源码时覆盖旧占位标记。
            code_row.is_placeholder = is_placeholder

        doc_id, code_id = doc_row.id, code_row.id

        if comment_row is None:
            db.add(marking.LLMComment(
                student_name=canonical_name,
                student_id=canonical_id,
                document_id=doc_id,
                code_id=code_id,
                topic_id=topic_id,
                comment="",
            ))
        else:
            comment_row.student_name = canonical_name
            comment_row.student_id = canonical_id
            comment_row.document_id = doc_id
            comment_row.code_id = code_id
            comment_row.topic_id = topic_id
            # 重新上交后旧结果全部作废（包括 AI 快照），等待重新批阅。
            comment_row.comment = ""
            comment_row.score = None
            comment_row.ai_comment = None
            comment_row.ai_score = None
            comment_row.error_message = None

    except Exception:
        db.rollback()
        raise

    return doc_id, code_id, overwritten, old_paths


def upload_document_and_code(document: SavedUpload, source_code: SavedUpload,
                             teacher_id: int, student_id: str,
                             student_name: str, topic_id: int, db: Session,
                             class_name: str | None = None):
    """上传word文档和源代码；同一学生同一专题再次上传时覆盖原记录。

    Args:
        document (SavedUpload): word文档的落盘结果（绝对路径 + 原始文件名）
        source_code (SavedUpload): 源代码的落盘结果（绝对路径 + 原始文件名）
        teacher_id (int): 当前老师，用于学生档案归属
        student_id (str): 学号
        student_name (str): 学生姓名（仅建档时使用）
        topic_id (int): 对应的专题
        db (Session): 数据库会话
        class_name (str | None): 班级；仅新建或库中班级为空时写入

    Returns:
        {"doc_id": int, "code_id": int, "overwritten": bool}
    """
    if markingdao.TopicDao(db).get(topic_id) is None:
        raise TopicNotFound(topic_id)

    old_paths: list[str] = []

    # 一次事务：学生档案、作业行与评论行要么全部落库，要么全部回滚
    try:
        student = _get_or_create_student(
            db, teacher_id, student_id, student_name, class_name=class_name
        )
        doc_id, code_id, overwritten, old_paths = _upsert_submission(
            db, student, document, source_code, topic_id,
            # 单个上传一定有真实源码文件；即使内容为 0 字节也算学生真交，
            # 不是系统生成的占位。
            is_placeholder=False,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    # 提交成功后才删旧文件，避免回滚后数据指向不存在的路径。
    new_paths = {document.path, source_code.path}
    for path in old_paths:
        if not path or path in new_paths:
            continue
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            logger.warning("旧作业文件删除失败: %s", path)

    return {"doc_id": doc_id, "code_id": code_id, "overwritten": overwritten}


def upload_batch(db: Session, zip_bytes: bytes, topic_id: int,
                 teacher_id: int, class_name: str | None = None) -> dict:
    """批量导入一个专题下的学生作业 zip。

    每个学生独立事务：某个学生失败只回滚该生并清理已落盘文件，不影响其他人。
    学生档案归属当前老师；已被其他老师建档的学号该生失败。同一学生同一专题
    重复导入时覆盖旧作业并清空已有批阅结果，不记为导入问题。

    逐项问题按 A/B/C/D 落库到 import_issue。问题写在学生事务结束之后
    并立即提交，避免后一个学生的 rollback 抹掉前面的问题记录；整批级
    失败（坏 zip、条目/体积超限、专题不存在）在循环前抛出，不落库。
    """
    if markingdao.TopicDao(db).get(topic_id) is None:
        raise TopicNotFound(topic_id)

    units = parse_batch(zip_bytes)
    items: list[dict] = []
    imported = skipped = failed = 0
    issue_counts = {"A": 0, "B": 0, "C": 0, "D": 0}

    def persist(unit: StudentUnit,
                reason: ImportIssueReasonEnum | None,
                message: str | None) -> None:
        issue = _persist_issue(
            db,
            teacher_id=teacher_id,
            topic_id=topic_id,
            unit=unit,
            reason=reason,
            message=message,
        )
        if issue is not None and reason is not None:
            issue_counts[reason.category.value] += 1

    for unit in units:
        if unit.skip_reason:
            reason = unit.issue_reason or ImportIssueReasonEnum.SYSTEM_ERROR
            item = _batch_item(
                unit, "skipped", unit.skip_reason, reason_enum=reason
            )
            skipped += 1
            items.append(item)
            persist(unit, reason, item["reason"])
            continue

        try:
            item, reason = _import_unit(
                db, unit, topic_id, teacher_id, class_name=class_name
            )
        except StudentNameMismatch as exc:
            db.rollback()
            reason = ImportIssueReasonEnum.NAME_MISMATCH
            item = _batch_item(unit, "failed", str(exc), reason_enum=reason)
            failed += 1
            items.append(item)
            persist(unit, reason, item["reason"])
            continue
        except StudentOwnedByOtherTeacher as exc:
            db.rollback()
            reason = ImportIssueReasonEnum.OWNER_CONFLICT
            item = _batch_item(unit, "failed", str(exc), reason_enum=reason)
            failed += 1
            items.append(item)
            persist(unit, reason, item["reason"])
            continue
        except Exception as exc:
            db.rollback()
            logger.exception(
                "批量导入单生失败 student_id=%s source_name=%s",
                unit.student_id,
                unit.source_name,
            )
            reason = ImportIssueReasonEnum.SYSTEM_ERROR
            item = _batch_item(
                unit,
                "failed",
                f"{type(exc).__name__}: {exc}",
                reason_enum=reason,
            )
            failed += 1
            items.append(item)
            persist(unit, reason, item["reason"])
            continue

        if item["status"] == "failed":
            failed += 1
        elif item["status"] == "skipped":
            skipped += 1
        else:
            imported += 1
        items.append(item)
        persist(unit, reason, item["reason"])

    return {
        "total": len(units),
        "imported": imported,
        "skipped": skipped,
        "failed": failed,
        "issue_counts": issue_counts,
        "items": items,
    }


def _import_unit(db: Session, unit: StudentUnit, topic_id: int,
                 teacher_id: int,
                 class_name: str | None = None,
                 ) -> tuple[dict, ImportIssueReasonEnum | None]:
    """导入单个学生；返回 (item, 需要落库的问题原因)。

    失败时抛异常由 upload_batch 统一处理。问题行不在本函数的事务内写，
    以免 rollback 时被一起抹掉。
    """
    docx = unit.docx
    if docx is None:
        reason = ImportIssueReasonEnum.MISSING_REPORT
        return (
            _batch_item(
                unit, "skipped", "没有可用的 .docx 报告", reason_enum=reason
            ),
            reason,
        )

    saved_paths: list[str] = []
    old_paths: list[str] = []
    try:
        # 先做归属校验：学号已被其他老师建档时该生失败，不允许跨老师覆盖。
        student = _get_or_create_student(
            db,
            teacher_id,
            unit.student_id,
            unit.student_name,
            source=StudentSourceEnum.BATCH,
            class_name=class_name,
        )

        doc_saved = save_bytes(docx.data, docx.original_name)
        saved_paths.append(doc_saved.path)

        is_placeholder = unit.source is None
        if unit.source is not None:
            src_saved = save_bytes(unit.source.data, unit.source.original_name)
        else:
            unit.notes.append("没有可用的 .c/.cpp 源码，已生成空源码占位")
            # 只交报告的学生：逐生生成空源码占位，保证仍可批阅。
            stem = Path(docx.original_name).stem
            src_saved = save_bytes(b"", f"{stem}.cpp")
        saved_paths.append(src_saved.path)

        # 同一学生同一专题重复导入时覆盖原记录，并清空已有批阅结果。
        doc_id, code_id, _overwritten, old_paths = _upsert_submission(
            db, student, doc_saved, src_saved, topic_id,
            is_placeholder=is_placeholder,
        )
        db.commit()
    except Exception:
        db.rollback()
        for path in saved_paths:
            Path(path).unlink(missing_ok=True)
        raise

    # 提交成功后才删旧文件，避免回滚后数据指向不存在的路径。
    new_paths = {doc_saved.path, src_saved.path}
    for path in old_paths:
        if not path or path in new_paths:
            continue
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            logger.warning("旧作业文件删除失败: %s", path)

    if unit.source is None:
        reason = ImportIssueReasonEnum.MISSING_SOURCE
    elif unit.extra_files:
        reason = ImportIssueReasonEnum.EXTRA_FILES
    else:
        reason = None
    return (
        _batch_item(
            unit, "imported", None, doc_id, code_id, reason_enum=reason
        ),
        reason,
    )


def _batch_item(unit: StudentUnit, status: str, reason: str | None,
                doc_id: int | None = None, code_id: int | None = None,
                reason_enum: ImportIssueReasonEnum | None = None) -> dict:
    parts = [part for part in (reason, "；".join(unit.notes)) if part]
    return {
        "student_id": unit.student_id,
        "student_name": unit.student_name,
        "status": status,
        "reason": "；".join(parts) or None,
        "category": reason_enum.category.value if reason_enum else None,
        "reason_code": reason_enum.value if reason_enum else None,
        "doc_id": doc_id,
        "code_id": code_id,
    }


def list_import_issues(
    db: Session,
    teacher_id: int,
    *,
    topic_id: int | None = None,
    category: ImportIssueCategoryEnum | None = None,
    reason_code: ImportIssueReasonEnum | None = None,
    include_resolved: bool = False,
    page: int = 1,
    size: int = 20,
) -> dict:
    """按老师隔离地分页查询导入问题清单。"""
    filters = [ImportIssue.teacher_id == teacher_id]
    if topic_id is not None:
        filters.append(ImportIssue.topic_id == topic_id)
    if category is not None:
        filters.append(ImportIssue.category == category.value)
    if reason_code is not None:
        filters.append(ImportIssue.reason == reason_code.value)
    if not include_resolved:
        filters.append(ImportIssue.resolved_at.is_(None))

    stmt = select(ImportIssue).where(*filters)
    count_stmt = select(func.count()).select_from(ImportIssue).where(*filters)
    total = db.scalar(count_stmt) or 0
    items = list(
        db.scalars(
            stmt.order_by(
                ImportIssue.last_seen_at.desc(), ImportIssue.id.desc()
            )
            .offset((page - 1) * size)
            .limit(size)
        ).all()
    )
    return {"total": total, "page": page, "size": size, "items": items}


def ignore_import_issue(
    db: Session, teacher_id: int, issue_id: int
) -> ImportIssue:
    """忽略一条导入问题；非本人或不存在时抛出 ImportIssueNotFound。"""
    issue = ImportIssueDao(db).get(issue_id)
    if issue is None or issue.teacher_id != teacher_id:
        raise ImportIssueNotFound(issue_id)
    if issue.resolved_at is None:
        issue.resolved_at = _utcnow()
        db.commit()
        db.refresh(issue)
    return issue


def insert_topic(db:Session,name:str,description:str|None=None,total_score:int|None=None):
    """添加一个专题

    Args:
        db (Session): 数据库会话
        name (str): 专题名称_
        description (str | None, optional): 专题描述. Defaults to None.
        total_score (int | None, optional): 专题总分. Defaults to None.

    Returns:
        topic.id(int): 创建的专题的id
    """
    if total_score is None or total_score <= GUARANTEED_SCORE:
        raise ValueError(f"专题总分必须大于保底分 {GUARANTEED_SCORE}")
    topic_repo = markingdao.TopicDao(db)
    topic = marking.Topic(
        name=name,
        description=description,
        total_score=total_score,
    )
    try:
        # add() 会 flush，因此可以拿到自增 id，并在同一事务里生成 6 行固定规则。
        topic = topic_repo.add(topic)
        rule_repo = markingdao.RuleDao(db)
        for rule_type in SCORING_RULE_TYPES:
            rule_repo.add(
                marking.Rule(
                    name=rule_type.value,
                    description=str(RULE_TYPE_META[rule_type]["description"]),
                    weight=0,
                    topic_id=topic.id,
                )
            )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise
    return topic

def insert_topic_rule(name:str,description:str,weight:int,topic_id:int,db:Session):
    """在一个专题下创建一条规则

    Args:
        name (str): 规则名
        description (str): 规则描述
        weight (int): 权重
        topic_id (int): 对应的专题id
        db (Session): 数据库会话

    Returns:
        rule_id(int): 规则id
    """
    rule_name = normalize_rule_type(name)
    if not 0 <= weight <= 100:
        raise ValueError("规则权重必须是 0-100 的百分数")

    if markingdao.TopicDao(db).get(topic_id) is None:
        raise TopicNotFound(topic_id)

    existing_rule_id = db.scalar(
        select(marking.Rule.id).where(
            marking.Rule.topic_id == topic_id,
            marking.Rule.name == rule_name,
        )
    )
    if existing_rule_id is not None:
        raise ValueError(f"专题{topic_id}已存在规则 {rule_name}，不能重复配置")

    rule_repo = markingdao.RuleDao(db)
    rule = marking.Rule(
        name=rule_name,
        description=description,
        weight=weight,
        topic_id=topic_id,
    )

    rule_repo.add(rule)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise
    return rule




def update_topic(db:Session, topic_id: int, **fields) -> marking.Topic:
    """更新专题的某个字段

    Args:
        db (Session): 数据库会话
        topic_id (int): 专题id

    Raises:
        TopicNotFound: 异常（专题没有找到）

    Returns:
        marking.Topic: 返回整个专题对象
    """
    total_score = fields.get("total_score")
    if total_score is not None and total_score <= GUARANTEED_SCORE:
        raise ValueError(f"专题总分必须大于保底分 {GUARANTEED_SCORE}")
    topic_repo = markingdao.TopicDao(db)
    topic = topic_repo.update(topic_id, **fields)
    if topic is None:
        raise TopicNotFound(topic_id)
    db.commit()
    return topic



def update_rule( db:Session,rule_id: int, **fields) -> marking.Rule:
    """更新一条规则（根据rule_id）

    Args:
        db (Session): 数据库会话
        rule_id (int): 规则id

    Raises:
        RuleNotFound: 异常（数据库内没有对应规则）

    Returns:
        marking.Rule: 返回创建好的规则对象
    """
    if fields.get("weight") is not None and not 0 <= fields["weight"] <= 100:
        raise ValueError("规则权重必须是 0-100 的百分数")

    rule_repo = markingdao.RuleDao(db)
    rule = rule_repo.update(rule_id, **fields)
    if rule is None:
        raise RuleNotFound(rule_id)

    if fields.get("weight") is not None:
        topic_total = db.scalar(
            select(func.coalesce(func.sum(marking.Rule.weight), 0)).where(
                marking.Rule.topic_id == rule.topic_id,
                marking.Rule.name.in_(ALLOWED_RULE_TYPE_VALUES),
            )
        )
        if topic_total is not None and topic_total > 100:
            db.rollback()
            raise ValueError(
                f"专题{rule.topic_id}的评分规则权重合计不能超过 100，当前为 {topic_total}"
            )

    db.commit()
    return rule


def validate_topic_weights(db: Session, topic_id: int) -> dict[RuleTypeEnum, int]:
    """校验专题的 6 项评分权重是否完整且合计为 100。

    返回以 RuleTypeEnum 为 key 的权重字典，供评分阶段使用。
    编辑过程中允许合计小于 100，但开始批阅前必须通过本校验。
    """
    if markingdao.TopicDao(db).get(topic_id) is None:
        raise TopicNotFound(topic_id)

    rows = db.execute(
        select(marking.Rule.name, marking.Rule.weight).where(
            marking.Rule.topic_id == topic_id,
            marking.Rule.name.in_(ALLOWED_RULE_TYPE_VALUES),
        )
    ).all()

    weights: dict[RuleTypeEnum, int] = {}
    for name, weight in rows:
        weights[RuleTypeEnum(name)] = weight

    try:
        validate_rule_weights(weights)
    except ValueError as exc:
        raise ValueError(f"专题{topic_id}：{exc}") from exc
    return weights



def get_document(db:Session,doc_id:int):
    """获取数据库内的文档和源代码（根据id）

    Args:
        db (Session): 数据库会话
        doc_id (int): 文档id

    Raises:
        ValueError: 文档没有找到

    Returns:
        doc(ORM对象): 数据库里面找到的实体 
    """
    doc_repo = markingdao.DocumentDao(db)

    doc = doc_repo.get(doc_id)

    if doc is None :
       raise ValueError(f"文档{doc_id}  没有找到")
    return doc



def get_code(db:Session,code_id:int):
     code_repo = markingdao.CodeDao(db)

     code=code_repo.get(code_id)
     if code is None:
          raise ValueError(f"源码{code_id} 没有找到")
     return code


def get_topics(db:Session,page: int = 1, size: int = 20):
    """获取专题列表（分页）

    Args:
        db (Session): 数据库会话
        page (int, optional): 页数. Defaults to 1.
        size (int, optional): 每页条数. Defaults to 20.

    Returns:
        topics(list): 专题列表 
    """
    topic_repo = markingdao.TopicDao(db)
    total = topic_repo.count()
    topics = topic_repo.list_all(page,size,order_by=marking.Topic.id.desc())
    return {
         "total": total,
         "page":page,
         "size":size,
         "items":topics
    }

def _student_names(db: Session, student_ids: set[str]) -> dict[str, str]:
    """按学号批量查姓名；列表分页只需要一次查询。"""
    if not student_ids:
        return {}
    rows = db.execute(
        select(Student.student_id, Student.name).where(
            Student.student_id.in_(student_ids)
        )
    ).all()
    return dict(rows)


def get_page_doc(db:Session,page:int = 1,size:int =20):
     doc_repo = markingdao.DocumentDao(db)
     total = doc_repo.count()
     docs = doc_repo.list_all(page,size,order_by=marking.Document.id.desc())
     names = _student_names(db, {d.student_id for d in docs})
     items = [{
          "id": d.id,
          # 历史行没有原始文件名，回退为磁盘 basename
          "file_name": d.file_name or Path(d.word_doc).name,
          "student_id": d.student_id,
          "student_name": names.get(d.student_id),
          "topic_id": d.topic_id,
          "created_at": d.created_at,
     } for d in docs]
     return {
            "total": total,
            "page":page,
            "size":size,
            "items":items
            }
def get_page_code(db:Session,page:int = 1,size:int =20):
     code_repo = markingdao.CodeDao(db)
     total = code_repo.count()
     codes = code_repo.list_all(page,size,order_by=marking.Code.id.desc())
     names = _student_names(db, {c.student_id for c in codes})
     items = [{
          "id": c.id,
          "file_name": c.file_name or Path(c.source_code).name,
          "student_id": c.student_id,
          "student_name": names.get(c.student_id),
          "topic_id": c.topic_id,
          "created_at": c.created_at,
     } for c in codes]
     return {
            "total": total,
            "page":page,
            "size":size,
            "items":items
            }
def get_topic_all_rule(db: Session, page: int = 1, size: int = 20,
                       topic_id: int | None = None):
    """获取教师可配置的评分规则列表（分页）。

    只返回 RuleTypeEnum 的 6 个顶层类型；系统 AST 行不暴露给教师。
    指定 topic_id 时只返回该专题的配置。

    Args:
        db (Session): 数据库会话
        page (int, optional): 页数. Defaults to 1.
        size (int, optional): 每页条数. Defaults to 20.
        topic_id (int | None, optional): 专题 id；为空时返回全部专题的评分规则.

    Returns:
        dict: total/page/size/items
    """
    stmt = select(marking.Rule).where(
        marking.Rule.name.in_(ALLOWED_RULE_TYPE_VALUES)
    )
    if topic_id is not None:
        stmt = stmt.where(marking.Rule.topic_id == topic_id)

    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rules = list(
        db.scalars(
            stmt.order_by(marking.Rule.topic_id, marking.Rule.id)
            .offset((page - 1) * size)
            .limit(size)
        ).all()
    )
    return {
        "total": total,
        "page": page,
        "size": size,
        "items": rules,
    }

def delete_document(db:Session,doc_id:int)->dict:
    """删除一个文档（根据id）

    Args:
        db (Session): 数据库会话
        doc_id (int): 要删除的文档的id

    Raises:
        ValueError: 数据库里没有找打对应文档

    Returns:
        (dict): 删除是否成功
    """
    doc_repo = markingdao.DocumentDao(db)
    doc = doc_repo.get(doc_id)
    if doc is  None:
        raise ValueError(f"文档{doc_id} 没有找到")
    doc_repo.delete(doc)
    # 当前模型没有外键级联，显式清理引用该文档的批阅结果。
    db.execute(
        delete(marking.LLMComment).where(marking.LLMComment.document_id == doc_id)
    )
    db.commit()
    return {"ok":"true"}




def delete_code(db:Session,code_id:int)->dict:
    """删除一个源代码文件

    Args:
        db (Session): 数据库会话
        code_id (int): 源码文件id

    Raises:
        ValueError: 数据库没有找到对应源码文件

    Returns:
        (dict): 删除的源码文件是否成功
    """
    code_repo = markingdao.CodeDao(db)
    code = code_repo.get(code_id)
    if code is None:
        raise ValueError(f"源码{code_id} 没有找打")
    code_repo.delete(code)
    # 当前模型没有外键级联，显式清理引用该源码的批阅结果。
    db.execute(
        delete(marking.LLMComment).where(marking.LLMComment.code_id == code_id)
    )
    db.commit()
    return {"ok":"true"}




def delete_topic_rule(rule_id:int,db:Session):
    """删除一个专题下的规则（需要完整的规则对象）

    Args:
        rule_id(int): 要删除的规则id
        db (Session): 数据库会话

    Returns:
        rule.id: 
    """
    rule_repo = markingdao.RuleDao(db)
    
    rule = rule_repo.get(rule_id)
    if rule is None:
          raise ValueError(f"rule{rule_id} not found")
    if rule.name in SYSTEM_RULE_NAMES:
        raise ValueError(f"规则 {rule.name} 是系统固定规则，不能删除")
    rule_repo.delete(rule)
    try:
             db.commit()
    except IntegrityError:
             db.rollback()
             raise
    return {"ok":"true"}




def delete_topic(db:Session,topic_id:int)->dict:
    """删除一个专题（根据id）

    Args:
        db (Session): 数据库会话
        topic_id (int): 删除的专题的id

    Raises:
        ValueError: 数据库内没有找到这个专题

    Returns:
        dict: 表示删除成功
    """
    topic_repo=markingdao.TopicDao(db)
    topic = topic_repo.get(topic_id)
    if topic is None:
        raise ValueError(f"topic {topic_id} not found")

    # 当前模型没有外键级联，显式清理该专题下的全部规则（含系统 AST 行）。
    rule_repo = markingdao.RuleDao(db)
    rules = list(
        db.scalars(
            select(marking.Rule).where(marking.Rule.topic_id == topic_id)
        ).all()
    )
    for rule in rules:
        rule_repo.delete(rule)

    # 同样显式清理该专题下的批阅结果与导入问题清单。
    db.execute(
        delete(marking.LLMComment).where(marking.LLMComment.topic_id == topic_id)
    )
    db.execute(
        delete(ImportIssue).where(ImportIssue.topic_id == topic_id)
    )

    topic_repo.delete(topic)
    try:
         db.commit()
    except IntegrityError:
         db.rollback()
         raise
    return {"ok":"true"}


def export_marking_results(db: Session, topic_id: int) -> bytes:
    """把一个专题下所有学生的批阅结果导出为 xlsx 字节流。

    Args:
        db (Session): 数据库会话
        topic_id (int): 要导出的专题id

    Raises:
        TopicNotFound: 专题不存在

    Returns:
        bytes: xlsx 文件内容；该专题没有结果时是仅含表头的文件
    """
    topic = markingdao.TopicDao(db).get(topic_id)
    if topic is None:
        raise TopicNotFound(topic_id)

    # 与 get_marking_result 一致：只导出关联作业仍存在的行，排除孤儿记录。
    rows = db.scalars(
        select(marking.LLMComment)
        .where(
            marking.LLMComment.topic_id == topic_id,
            marking.LLMComment.document_id.in_(select(marking.Document.id)),
            marking.LLMComment.code_id.in_(select(marking.Code.id)),
        )
        .order_by(marking.LLMComment.student_id, marking.LLMComment.id)
    ).all()

    return build_results_workbook(
        MarkingResultRow(
            student_name=row.student_name,
            student_id=row.student_id,
            topic_name=topic.name,
            score=row.score,
            comment=row.comment or "",
            status=marking_status(row.comment, row.error_message),
        )
        for row in rows
    )


