from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from automaticgradingagentproject.core.enums.import_issue_enum import (
    ImportIssueCategoryEnum,
    ImportIssueReasonEnum,
)
from automaticgradingagentproject.core.enums.rule_type_enum import RuleTypeEnum
from automaticgradingagentproject.core.score import GUARANTEED_SCORE


class InsertTopicRuleRequest(BaseModel):
    model_config = ConfigDict(use_enum_values=True)

    name: RuleTypeEnum = Field(..., description="规则类型（只能是系统预设的 RuleTypeEnum）")
    description: str = Field(..., description="规则描述")
    weight: int = Field(..., ge=0, le=100, description="规则权重（百分数，0-100）")
    topic_id: int = Field(..., description="主题ID")

class UpdateRuleRequest(BaseModel):
    # 规则类型和所属专题创建后不可修改，只允许调整权重/描述。
    description: str | None = Field(None, description="规则描述")
    weight: int | None = Field(None, ge=0, le=100, description="规则权重（百分数，0-100）")
    model_config = ConfigDict(extra="forbid")

class DeleteTopicRuleRequest(BaseModel):
    rule_id:int = Field(...,description="将会删除的规则ID")

class InsertTopicRequest(BaseModel):
    name: str = Field(..., description="主题名称")
    description: str | None = Field(None, description="主题描述")
    total_score: int = Field(
        ..., gt=GUARANTEED_SCORE,
        description=f"主题总分（必须大于保底分 {GUARANTEED_SCORE}）",
    )

class UpdateTopicRequest(BaseModel):
    name: str | None = Field(None, description="主题名称")
    description: str | None = Field(None, description="主题描述")
    total_score: int | None = Field(
        None, gt=GUARANTEED_SCORE,
        description=f"主题总分（必须大于保底分 {GUARANTEED_SCORE}）",
    )
    
class PaginationRequest(BaseModel):
    page: int = Field(1, ge=1, description="页码，从1开始")
    size: int = Field(20, ge=1, le=100, description="每页数量")

class GetPageRuleRequest(PaginationRequest):
    topic_id: int | None = Field(
        None, ge=1, description="按专题过滤；为空时返回全部专题的评分规则"
    )

class DeleteTopicRequest(BaseModel):
    topic_id:int = Field(...)
    
class DeleteDocRequest(BaseModel):
    doc_id:int

class DeleteCodeRequest(BaseModel):
    code_id:int




class InsertTopicRuleResponse(BaseModel):
    id: int = Field(..., description="新创建的规则ID")
    model_config = ConfigDict(from_attributes=True)

class UploadResponse(BaseModel):
    doc_id: int
    code_id: int
    overwritten: bool = Field(False, description="是否覆盖了该生该专题的既有作业")

class DeleteTopicRuleResponse(BaseModel):
    ok:str = Field(..., description="是否被成功删除")
    model_config = ConfigDict(from_attributes=True)

class RuleResponse(BaseModel):
    id: int = Field(..., description="规则ID")
    name: str = Field(..., description="规则名称")
    description: str | None = Field(None, description="规则描述")
    weight: int = Field(..., description="规则权重")
    topic_id: int = Field(..., description="主题ID")
    model_config = ConfigDict(from_attributes=True)

class RuleTypeInfo(BaseModel):
    value: str = Field(..., description="规则类型枚举值")
    label: str = Field(..., description="规则中文名")
    description: str = Field(..., description="规则说明")
    default_weight: int = Field(0, ge=0, le=100, description="默认权重（百分数）")

class RuleTypeListResponse(BaseModel):
    items: list[RuleTypeInfo] = Field(
        default_factory=list, description="固定评分规则类型"
    )

class InsertTopicResponse(BaseModel):
    id: int = Field(..., description="新创建的主题ID")
    model_config = ConfigDict(from_attributes=True) 

class TopicResponse(BaseModel):
    id: int = Field(..., description="主题ID")
    name: str = Field(..., description="主题名称")
    description: str | None = Field(None, description="主题描述")
    total_score: int = Field(..., description="主题总分")
    model_config = ConfigDict(from_attributes=True)

class TopicListResponse(BaseModel):
    total: int = Field(..., description="总数量")
    page: int = Field(..., description="当前页码")
    size: int = Field(..., description="每页数量")
    items: list[TopicResponse] = Field(default_factory=list, description="主题列表")
    model_config = ConfigDict(from_attributes=True)

class RuleListResponse(BaseModel):
    total: int = Field(..., description="总数量")
    page: int = Field(..., description="当前页码")
    size: int = Field(..., description="每页数量")
    items: list[RuleResponse] = Field(default_factory=list, description="规则列表")
    model_config = ConfigDict(from_attributes=True)

class DeleteTopicResponse(BaseModel):
    ok:str = Field(...)
    model_config = ConfigDict(from_attributes=True)
    
class GetDocResponse(BaseModel):
    id:int
    file_name: str | None = Field(None, description="上传时的原始文件名")
    student_id:str
    student_name: str | None = Field(None, description="学生姓名（按学号查 Student）")
    topic_id:int
    created_at: datetime | None = None

    @computed_field
    @property
    def download_url(self) -> str:
        return f"/marking/download_doc/{self.id}"

    model_config = ConfigDict(from_attributes=True)

class GetCodeResponse(BaseModel):
     id:int
     file_name: str | None = Field(None, description="上传时的原始文件名")
     student_id:str
     student_name: str | None = Field(None, description="学生姓名（按学号查 Student）")
     topic_id:int
     created_at: datetime | None = None

     @computed_field
     @property
     def download_url(self) -> str:
          return f"/marking/download_code/{self.id}"

     model_config = ConfigDict(from_attributes=True)

class DeleteDocResponse(BaseModel):
    ok:str
    model_config = ConfigDict(from_attributes=True)
    
class DeleteCodeResponse(BaseModel):
    ok:str
    model_config = ConfigDict(from_attributes=True)


class DocListResponse(BaseModel):
    total: int = Field(..., description="总数量")
    page: int = Field(..., description="当前页码")
    size: int = Field(..., description="每页数量")
    items: list[GetDocResponse] = Field(default_factory=list, description="规则列表")
    model_config = ConfigDict(from_attributes=True)

class CodeListResponse(BaseModel):
    total: int = Field(..., description="总数量")
    page: int = Field(..., description="当前页码")
    size: int = Field(..., description="每页数量")
    items: list[GetCodeResponse] = Field(default_factory=list, description="规则列表")
    model_config = ConfigDict(from_attributes=True)


class MarkingResult(BaseModel):
    id: int = Field(...,description="批阅ID")
    student_name: str = Field(...,description="学生姓名")
    student_id: str = Field(...,description="学生学号")
    document_id: int = Field(...,description="报告ID")
    code_id: int=Field(...,description="源代码ID")
    topic_id: int=Field(...,description="专题ID")
    llm_comment: str=Field(...,description="LLM评价")
    score: float | None = Field(None, description="当前生效分数；历史数据可能为空")
    ai_comment: str | None = Field(None, description="最后一次 AI 批阅的评语快照")
    ai_score: float | None = Field(None, description="最后一次 AI 批阅的分数快照")
    error_message: str | None = Field(None, description="最近一次批阅失败原因；为空表示没有失败记录")
    model_config = ConfigDict(from_attributes=True)
class OneClickMarkingResponse(BaseModel):
    ok:str = Field(...,description="批阅完成与否")
    error_count:int = Field(...,description="批阅过程中失败的次数")

class OneClickMarkingRequest(BaseModel):
    topic_id: int = Field(..., ge=1, description="要批阅的专题ID")
    force: bool = Field(
        False, description="先回滚该专题所有批阅结果，再重新批阅全部学生"
    )

class MarkingSingleRequest(BaseModel):
    id: int = Field(..., ge=1, description="llm_comment.id")
    model_config = ConfigDict(extra="forbid")

class MarkingSingleResponse(BaseModel):
    id: int
    ok: str = Field(..., description="批阅完成与否")
    error_count: int = Field(..., description="本次重试失败次数（0 或 1）")
    score: float | None = Field(None, description="本次批阅分数")
    llm_comment: str = Field("", description="本次批阅评语")
    error_message: str | None = Field(None, description="失败原因")

class UpdateMarkingResultRequest(BaseModel):
    id: int = Field(..., ge=1, description="llm_comment.id")
    score: float | None = Field(None, ge=0, allow_inf_nan=False)
    comment: str | None = None
    model_config = ConfigDict(extra="forbid")

class RestoreAIResultRequest(BaseModel):
    id: int = Field(..., ge=1, description="llm_comment.id")
    model_config = ConfigDict(extra="forbid")

class GetMarkingResultsResponse(BaseModel):
    total:int = Field(...,description="总数量")
    page:int = Field(...,description = "当前页码")
    size:int = Field(...,description="每页数量")
    items:list[MarkingResult] = Field(default_factory=list,description="批阅结果列表")
    model_config = ConfigDict(from_attributes=True)


class UploadBatchItem(BaseModel):
    student_id: str = Field("", description="学号（无法识别时为空）")
    student_name: str = Field("", description="学生姓名（无法识别时为空）")
    status: Literal["imported", "skipped", "failed"] = Field(..., description="导入结果")
    reason: str | None = Field(None, description="人类可读的跳过/失败原因或备注")
    category: ImportIssueCategoryEnum | None = Field(
        None, description="问题类别 A/B/C/D；无问题时为空"
    )
    reason_code: ImportIssueReasonEnum | None = Field(
        None, description="问题原因枚举码；无问题时为空"
    )
    doc_id: int | None = Field(None, description="报告ID")
    code_id: int | None = Field(None, description="源代码ID")


class UploadBatchResponse(BaseModel):
    total: int = Field(..., description="学生单元总数")
    imported: int = Field(..., description="成功导入数量")
    skipped: int = Field(..., description="跳过数量")
    failed: int = Field(..., description="失败数量")
    issue_counts: dict[str, int] = Field(
        default_factory=dict,
        description="本批按类别 A/B/C/D 汇总的问题处理次数",
    )
    items: list[UploadBatchItem] = Field(default_factory=list, description="逐学生结果")


class ImportIssueOut(BaseModel):
    id: int
    topic_id: int
    category: ImportIssueCategoryEnum
    reason_code: ImportIssueReasonEnum
    student_id: str | None = None
    student_name: str | None = None
    source_name: str
    message: str
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None
    resolved_at: datetime | None = None
    model_config = ConfigDict(from_attributes=True)


class ImportIssueListResponse(BaseModel):
    total: int = Field(..., description="问题总数")
    page: int = Field(..., description="当前页码")
    size: int = Field(..., description="每页数量")
    items: list[ImportIssueOut] = Field(default_factory=list, description="问题列表")