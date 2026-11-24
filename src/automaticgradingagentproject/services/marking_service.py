import logging
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from automaticgradingagentproject.core.enums.rule_type_enum import RuleTypeEnum
from automaticgradingagentproject.core.exception import RuleNotFound, TopicNotFound
from automaticgradingagentproject.core.hash import _sha256
from automaticgradingagentproject.core.rule_types import (
    ALLOWED_RULE_TYPE_VALUES,
    RULE_TYPE_META,
    SYSTEM_RULE_NAMES,
    normalize_rule_type,
    validate_rule_weights,
)
from automaticgradingagentproject.core.save_upload_file import SavedUpload, save_bytes
from automaticgradingagentproject.core.zip_importer import StudentUnit, parse_batch
from automaticgradingagentproject.models import marking, user
from automaticgradingagentproject.repositories import markingdao

logger = logging.getLogger(__name__)


def resolve_upload_target_user(current_user_id: str,
                               requested_student_id: str | None,
                               allowed_user_ids: set[str]) -> str:
    """学生只能上传自己的作业；白名单老师可代传指定学号。"""
    if not requested_student_id or requested_student_id == current_user_id:
        return current_user_id
    if current_user_id not in allowed_user_ids:
        raise PermissionError("无权限为其他学生上传作业")
    return requested_student_id


def _latest_row(db: Session, model, user_id: str, topic_id: int):
    return db.execute(
        select(model)
        .where(model.user_id == user_id, model.topic_id == topic_id)
        .order_by(model.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def upload_document_and_code(document: SavedUpload, source_code: SavedUpload,
                             user_id: str, topic_id: int, db: Session):
    """上传word文档和源代码；同一学生同一专题再次上传时覆盖原记录。

    Args:
        document (SavedUpload): word文档的落盘结果（绝对路径 + 原始文件名）
        source_code (SavedUpload): 源代码的落盘结果（绝对路径 + 原始文件名）
        user_id (str): 使用者id/学号
        topic_id (int): 对应的专题
        db (Session): 数据库会话

    Returns:
        {"doc_id": int, "code_id": int, "overwritten": bool}
    """
    # 姓名只查一次，供 LLMComment 使用；用户不存在优先于专题校验。
    stmt = select(user.User.name).where(user.User.user_id == user_id)
    student_name = db.execute(stmt).scalar()
    if student_name is None:
        raise ValueError(f"用户 {user_id} 不存在，无法确定学生姓名")

    if markingdao.TopicDao(db).get(topic_id) is None:
        raise TopicNotFound(topic_id)

    # 优先复用最新一条关联完整的批阅记录；找不到时再分别找可复用的作业行，
    # 以便修复“评论行还在但作业行被删”的残缺数据。
    comment_row = db.execute(
        select(marking.LLMComment)
        .where(
            marking.LLMComment.student_id == user_id,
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
                marking.LLMComment.student_id == user_id,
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
        doc_row = _latest_row(db, marking.Document, user_id, topic_id)
    if code_row is None:
        code_row = _latest_row(db, marking.Code, user_id, topic_id)

    overwritten = any(
        row is not None for row in (comment_row, doc_row, code_row)
    )
    old_paths: list[str] = []

    # 一次事务：作业行与评论行要么全部落库，要么全部回滚
    try:
        if doc_row is None:
            doc_row = marking.Document(
                word_doc=document.path,
                file_name=document.file_name,
                content_hash=_sha256(document.path),
                user_id=user_id,
                topic_id=topic_id,
            )
            db.add(doc_row)
            db.flush()
        else:
            old_paths.append(doc_row.word_doc)
            doc_row.word_doc = document.path
            doc_row.file_name = document.file_name
            doc_row.content_hash = _sha256(document.path)
            doc_row.user_id = user_id
            doc_row.topic_id = topic_id

        if code_row is None:
            code_row = marking.Code(
                source_code=source_code.path,
                file_name=source_code.file_name,
                content_hash=_sha256(source_code.path),
                user_id=user_id,
                topic_id=topic_id,
            )
            db.add(code_row)
            db.flush()
        else:
            old_paths.append(code_row.source_code)
            code_row.source_code = source_code.path
            code_row.file_name = source_code.file_name
            code_row.content_hash = _sha256(source_code.path)
            code_row.user_id = user_id
            code_row.topic_id = topic_id

        doc_id, code_id = doc_row.id, code_row.id

        if comment_row is None:
            db.add(marking.LLMComment(
                student_name=student_name,
                student_id=user_id,
                document_id=doc_id,
                code_id=code_id,
                topic_id=topic_id,
                comment="",
            ))
        else:
            comment_row.student_name = student_name
            comment_row.student_id = user_id
            comment_row.document_id = doc_id
            comment_row.code_id = code_id
            comment_row.topic_id = topic_id
            # 重新上交后旧结果全部作废（包括 AI 快照），等待重新批阅。
            comment_row.comment = ""
            comment_row.score = None
            comment_row.ai_comment = None
            comment_row.ai_score = None
            comment_row.error_message = None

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


def upload_batch(db: Session, zip_bytes: bytes, topic_id: int) -> dict:
    """批量导入一个专题下的学生作业 zip。

    每个学生独立事务：某个学生失败只回滚该生并清理已落盘文件，不影响其他人。
    """
    if markingdao.TopicDao(db).get(topic_id) is None:
        raise TopicNotFound(topic_id)

    units = parse_batch(zip_bytes)
    items: list[dict] = []
    imported = skipped = failed = 0

    for unit in units:
        if unit.skip_reason:
            skipped += 1
            items.append(_batch_item(unit, "skipped", unit.skip_reason))
            continue
        try:
            item = _import_unit(db, unit, topic_id)
        except Exception as exc:
            db.rollback()
            failed += 1
            items.append(
                _batch_item(unit, "failed", f"{type(exc).__name__}: {exc}")
            )
            continue

        if item["status"] == "failed":
            failed += 1
        elif item["status"] == "skipped":
            skipped += 1
        else:
            imported += 1
        items.append(item)

    return {
        "total": len(units),
        "imported": imported,
        "skipped": skipped,
        "failed": failed,
        "items": items,
    }


def _import_unit(db: Session, unit: StudentUnit, topic_id: int) -> dict:
    """导入单个学生；返回 item 字典，失败时抛异常由 upload_batch 统一处理。"""
    docx = unit.docx
    if docx is None:
        return _batch_item(unit, "skipped", "没有可用的 .docx 报告")

    already = db.execute(
        select(marking.Document.id).where(
            marking.Document.user_id == unit.student_id,
            marking.Document.topic_id == topic_id,
        )
    ).first()
    if already is not None:
        return _batch_item(unit, "skipped", "该生该专题已导入")

    student = db.execute(
        select(user.User).where(user.User.user_id == unit.student_id)
    ).scalar_one_or_none()

    if student is None:
        name_taken = db.execute(
            select(user.User.id).where(user.User.name == unit.student_name)
        ).scalar_one_or_none()
        if name_taken is not None:
            return _batch_item(
                unit, "failed",
                f"姓名“{unit.student_name}”已被其他学号占用",
            )
        student = user.User(name=unit.student_name, user_id=unit.student_id)
        db.add(student)
        db.flush()
    elif student.name != unit.student_name:
        unit.notes.append(f"姓名与库中记录不一致（库中：{student.name}）")

    saved_paths: list[str] = []
    try:
        doc_saved = save_bytes(docx.data, docx.original_name)
        saved_paths.append(doc_saved.path)

        if unit.source is not None:
            src_saved = save_bytes(unit.source.data, unit.source.original_name)
        else:
            # 只交报告的学生：逐生生成空源码占位，保证仍可批阅。
            stem = Path(docx.original_name).stem
            src_saved = save_bytes(b"", f"{stem}.cpp")
        saved_paths.append(src_saved.path)

        document = marking.Document(
            word_doc=doc_saved.path,
            file_name=doc_saved.file_name,
            content_hash=_sha256(doc_saved.path),
            user_id=unit.student_id,
            topic_id=topic_id,
        )
        code = marking.Code(
            source_code=src_saved.path,
            file_name=src_saved.file_name,
            content_hash=_sha256(src_saved.path),
            user_id=unit.student_id,
            topic_id=topic_id,
        )
        db.add_all([document, code])
        db.flush()  # 拿到 doc.id / code.id
        db.add(marking.LLMComment(
            student_name=student.name,
            student_id=unit.student_id,
            document_id=document.id,
            code_id=code.id,
            topic_id=topic_id,
            comment="",
        ))
        db.commit()
    except Exception:
        db.rollback()
        for path in saved_paths:
            Path(path).unlink(missing_ok=True)
        raise

    return _batch_item(unit, "imported", None, document.id, code.id)


def _batch_item(unit: StudentUnit, status: str, reason: str | None,
                doc_id: int | None = None, code_id: int | None = None) -> dict:
    parts = [part for part in (reason, "；".join(unit.notes)) if part]
    return {
        "student_id": unit.student_id,
        "student_name": unit.student_name,
        "status": status,
        "reason": "；".join(parts) or None,
        "doc_id": doc_id,
        "code_id": code_id,
    }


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
        for rule_type in RuleTypeEnum:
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

def _student_names(db: Session, user_ids: set[str]) -> dict[str, str]:
    """按 user_id 批量查姓名；列表分页只需要一次查询。"""
    if not user_ids:
        return {}
    rows = db.execute(
        select(user.User.user_id, user.User.name).where(user.User.user_id.in_(user_ids))
    ).all()
    return dict(rows)


def get_page_doc(db:Session,page:int = 1,size:int =20):
     doc_repo = markingdao.DocumentDao(db)
     total = doc_repo.count()
     docs = doc_repo.list_all(page,size,order_by=marking.Document.id.desc())
     names = _student_names(db, {d.user_id for d in docs})
     items = [{
          "id": d.id,
          # 历史行没有原始文件名，回退为磁盘 basename
          "file_name": d.file_name or Path(d.word_doc).name,
          "user_id": d.user_id,
          "student_name": names.get(d.user_id),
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
     names = _student_names(db, {c.user_id for c in codes})
     items = [{
          "id": c.id,
          "file_name": c.file_name or Path(c.source_code).name,
          "user_id": c.user_id,
          "student_name": names.get(c.user_id),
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

    # 同样显式清理该专题下的批阅结果。
    db.execute(
        delete(marking.LLMComment).where(marking.LLMComment.topic_id == topic_id)
    )

    topic_repo.delete(topic)
    try:
         db.commit()
    except IntegrityError:
         db.rollback()
         raise
    return {"ok":"true"}

