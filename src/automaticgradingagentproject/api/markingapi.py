from io import BytesIO
from pathlib import Path
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
)
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session

from automaticgradingagentproject.core import auth
from automaticgradingagentproject.core.database import get_db
from automaticgradingagentproject.core.enums.import_issue_enum import (
    ImportIssueCategoryEnum,
    ImportIssueReasonEnum,
)
from automaticgradingagentproject.core.exception import (
    ImportIssueNotFound,
    TopicNotFound,
)
from automaticgradingagentproject.core.save_upload_file import save_upload_file
from automaticgradingagentproject.core.score.rule_types import rule_type_items
from automaticgradingagentproject.core.student_filename import parse_student_identity
from automaticgradingagentproject.core.zip_importer import MAX_UPLOAD_BYTES
from automaticgradingagentproject.models.teacher import Teacher
from automaticgradingagentproject.schemas import markingschemas
from automaticgradingagentproject.services import marking_service

marking_router = APIRouter(prefix="/marking")

_XLSX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)


def _cleanup_uploads(*saved) -> None:
    for item in saved:
        if item is not None:
            Path(item.path).unlink(missing_ok=True)


@marking_router.post("/upload", response_model=markingschemas.UploadResponse)
def upload(db: Annotated[Session, Depends(get_db)],
           current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)],
           document: Annotated[UploadFile, File()],
           source_code: Annotated[UploadFile, File()],
           topic_id: int = Form(...),
           student_class: str | None = Form(None, alias="class")):
    """老师上传单个学生的报告与源码；姓名/学号从文件名解析，新学生自动建档。"""
    document_saved = save_upload_file(document)
    source_saved = None
    try:
        # 报告文件名优先，失败再由源码文件名兜底；解析失败尚未落盘源码。
        # identity 需要向 service 传递两个字段，直接从结构体读取，避免更多临时变量。
        identity = parse_student_identity(document.filename, source_code.filename)
        source_saved = save_upload_file(source_code)
        return marking_service.upload_document_and_code(
            document_saved,
            source_saved,
            current_teacher.id,
            identity.student_id,
            identity.name,
            topic_id,
            db,
            class_name=student_class,
        )
    except PermissionError as exc:
        _cleanup_uploads(document_saved, source_saved)
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (TopicNotFound, ValueError) as exc:
        # 录入失败时清理刚落盘的文件，避免留下无主文件
        _cleanup_uploads(document_saved, source_saved)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        # 数据库写入失败时清理刚落盘的文件，避免留下无主文件
        _cleanup_uploads(document_saved, source_saved)
        raise


@marking_router.post("/upload_batch", response_model=markingschemas.UploadBatchResponse)
def upload_batch(db: Annotated[Session, Depends(get_db)],
                 current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)],
                 file: Annotated[UploadFile, File()],
                 topic_id: int = Form(...),
                 student_class: str | None = Form(None, alias="class")):
    """老师一次导入一个专题下所有学生的作业 zip。"""
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="zip 文件过大")
    try:
        return marking_service.upload_batch(
            db, data, topic_id, current_teacher.id, class_name=student_class
        )
    except TopicNotFound as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        # 损坏/非法 zip（ZipImportError 是 ValueError 子类）
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@marking_router.get(
    "/import_issues",
    response_model=markingschemas.ImportIssueListResponse,
)
def list_import_issues(
        db: Annotated[Session, Depends(get_db)],
        current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)],
        topic_id: int | None = Query(None, ge=1, description="按专题过滤"),
        category: ImportIssueCategoryEnum | None = Query(
            None, description="按类别过滤"
        ),
        reason_code: ImportIssueReasonEnum | None = Query(
            None, description="按原因码过滤"
        ),
        include_resolved: bool = Query(
            False, description="是否包含已忽略的问题"
        ),
        page: int = Query(1, ge=1, description="页码，从1开始"),
        size: int = Query(20, ge=1, le=100, description="每页数量")):
    """老师查看自己班级的导入问题清单。"""
    return marking_service.list_import_issues(
        db,
        current_teacher.id,
        topic_id=topic_id,
        category=category,
        reason_code=reason_code,
        include_resolved=include_resolved,
        page=page,
        size=size,
    )


@marking_router.post(
    "/import_issues/{issue_id}/ignore",
    response_model=markingschemas.ImportIssueOut,
)
def ignore_import_issue(
        issue_id: int,
        db: Annotated[Session, Depends(get_db)],
        current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    """忽略一条导入问题；问题再次出现时会自动重新激活。"""
    try:
        return marking_service.ignore_import_issue(
            db, current_teacher.id, issue_id
        )
    except ImportIssueNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@marking_router.post("/insert_topic", response_model=markingschemas.InsertTopicResponse)
def insert_topic(insert_topic_request: markingschemas.InsertTopicRequest,
                 db: Annotated[Session, Depends(get_db)],
                 current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    name = insert_topic_request.name
    description = insert_topic_request.description
    total_score = insert_topic_request.total_score
    return marking_service.insert_topic(db, name, description, total_score)


@marking_router.post("/insert_rule", response_model=markingschemas.InsertTopicRuleResponse)
def insert_rule(insert_rule_request: markingschemas.InsertTopicRuleRequest,
                db: Annotated[Session, Depends(get_db)],
                current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    name = insert_rule_request.name
    description = insert_rule_request.description
    weight = insert_rule_request.weight
    topic_id = insert_rule_request.topic_id
    try:
        return marking_service.insert_topic_rule(
            name, description, weight, topic_id, db
        )
    except TopicNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@marking_router.get("/rule_types", response_model=markingschemas.RuleTypeListResponse)
def get_rule_types(
        current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    """返回教师可配置的固定评分规则类型，供前端渲染固定行。"""
    return markingschemas.RuleTypeListResponse(items=rule_type_items())


@marking_router.post("/update_topic/{topic_id}", response_model=markingschemas.TopicResponse)
def update_topic(topic_id: int,
                 update_topic_request: markingschemas.UpdateTopicRequest,
                 db: Annotated[Session, Depends(get_db)],
                 current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    data = update_topic_request.model_dump(exclude_none=True)
    return marking_service.update_topic(db, topic_id, **data)


@marking_router.post("/update_rule/{rule_id}", response_model=markingschemas.RuleResponse)
def update_rule(rule_id: int,
                update_rule_request: markingschemas.UpdateRuleRequest,
                db: Annotated[Session, Depends(get_db)],
                current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    data = update_rule_request.model_dump(exclude_none=True)
    return marking_service.update_rule(db, rule_id, **data)


@marking_router.post("/get_page_topic", response_model=markingschemas.TopicListResponse)
def get_page_topic(get_page_topic_request: markingschemas.PaginationRequest,
                   db: Annotated[Session, Depends(get_db)],
                   current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    page = get_page_topic_request.page
    size = get_page_topic_request.size
    return marking_service.get_topics(db, page, size)


@marking_router.post("/get_page_rule", response_model=markingschemas.RuleListResponse)
def get_page_rule(get_page_rule_request: markingschemas.GetPageRuleRequest,
                  db: Annotated[Session, Depends(get_db)],
                  current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    page = get_page_rule_request.page
    size = get_page_rule_request.size
    topic_id = get_page_rule_request.topic_id
    return marking_service.get_topic_all_rule(db, page, size, topic_id)


@marking_router.get("/download_doc/{doc_id}")
def get_doc(doc_id: int,
            db: Annotated[Session, Depends(get_db)],
            current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    doc = marking_service.get_document(db, doc_id)
    file_path = Path(doc.word_doc)  # pyright: ignore[reportArgumentType]
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(
        path=file_path,
        filename=doc.file_name or file_path.name,
        media_type="application/octet-stream",
    )


@marking_router.get("/download_code/{code_id}")
def get_code(code_id: int,
             db: Annotated[Session, Depends(get_db)],
             current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    code = marking_service.get_code(db, code_id)
    file_path = Path(code.source_code)  # pyright: ignore[reportArgumentType]
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(
        path=file_path,
        filename=code.file_name or file_path.name,
        media_type="application/octet-stream",
    )


@marking_router.get("/export_results")
def export_results(
        db: Annotated[Session, Depends(get_db)],
        current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)],
        topic_id: int = Query(..., ge=1, description="要导出的专题ID")):
    """把一个专题下所有学生的批阅结果导出为 xlsx 文件下载。"""
    try:
        content = marking_service.export_marking_results(db, topic_id)
    except TopicNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return StreamingResponse(
        BytesIO(content),
        media_type=_XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition":
                f'attachment; filename="marking_results_topic{topic_id}.xlsx"'
        },
    )


@marking_router.post("/list_doc", response_model=markingschemas.DocListResponse)
def list_doc(list_doc_request: markingschemas.PaginationRequest,
             db: Annotated[Session, Depends(get_db)],
             current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    page = list_doc_request.page
    size = list_doc_request.size
    return marking_service.get_page_doc(db, page, size)


@marking_router.post("/list_code", response_model=markingschemas.CodeListResponse)
def list_code(list_code_request: markingschemas.PaginationRequest,
              db: Annotated[Session, Depends(get_db)],
              current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    page = list_code_request.page
    size = list_code_request.size
    return marking_service.get_page_code(db, page, size)


@marking_router.post("/delete_doc", response_model=markingschemas.DeleteDocResponse)
def delete_doc(delete_doc_request: markingschemas.DeleteDocRequest,
               db: Annotated[Session, Depends(get_db)],
               current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    return marking_service.delete_document(db, delete_doc_request.doc_id)


@marking_router.post("/delete_code", response_model=markingschemas.DeleteCodeResponse)
def delete_code(delete_code_request: markingschemas.DeleteCodeRequest,
                db: Annotated[Session, Depends(get_db)],
                current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    return marking_service.delete_code(db, delete_code_request.code_id)


@marking_router.post("/delete_rule", response_model=markingschemas.DeleteTopicRuleResponse)
def delete_rule(delete_rule_request: markingschemas.DeleteTopicRuleRequest,
                db: Annotated[Session, Depends(get_db)],
                current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    return marking_service.delete_topic_rule(delete_rule_request.rule_id, db)


@marking_router.post("/delete_topic", response_model=markingschemas.DeleteTopicResponse)
def delete_topic(delete_topic_request: markingschemas.DeleteTopicRequest,
                 db: Annotated[Session, Depends(get_db)],
                 current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    return marking_service.delete_topic(db, delete_topic_request.topic_id)
