from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from automaticgradingagentproject.core import auth
from automaticgradingagentproject.core.database import get_db
from automaticgradingagentproject.core.exception import (
    MarkingResultNotFound,
    TopicNotFound,
)
from automaticgradingagentproject.models.teacher import Teacher
from automaticgradingagentproject.schemas import markingschemas
from automaticgradingagentproject.services import agent_service

agent_router = APIRouter(prefix="/agent")


@agent_router.post("/one_click_marking", response_model=markingschemas.OneClickMarkingResponse)
async def one_click_marking(one_click_marking_request: markingschemas.OneClickMarkingRequest,
                            db: Annotated[Session, Depends(get_db)],
                            current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    try:
        return await agent_service.marking_batch(
            db,
            one_click_marking_request.topic_id,
            force=one_click_marking_request.force,
        )
    except (TopicNotFound, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@agent_router.post("/marking_single", response_model=markingschemas.MarkingSingleResponse)
async def marking_single(marking_single_request: markingschemas.MarkingSingleRequest,
                         db: Annotated[Session, Depends(get_db)],
                         current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    try:
        return await agent_service.marking_single(db, marking_single_request.id)
    except MarkingResultNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TopicNotFound, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@agent_router.post("/update_marking_result", response_model=markingschemas.MarkingResult)
def update_marking_result(update_request: markingschemas.UpdateMarkingResultRequest,
                          db: Annotated[Session, Depends(get_db)],
                          current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    fields = update_request.model_dump(exclude_unset=True)
    fields.pop("id", None)
    try:
        return agent_service.update_marking_result(
            db, update_request.id, **fields
        )
    except MarkingResultNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@agent_router.post("/restore_ai_result", response_model=markingschemas.MarkingResult)
def restore_ai_result(restore_request: markingschemas.RestoreAIResultRequest,
                      db: Annotated[Session, Depends(get_db)],
                      current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)]):
    try:
        return agent_service.restore_ai_result(db, restore_request.id)
    except MarkingResultNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@agent_router.get("/get_marking_result", response_model=markingschemas.GetMarkingResultsResponse)
def get_marking_result(db: Annotated[Session, Depends(get_db)],
                       current_teacher: Annotated[Teacher, Depends(auth.get_current_teacher)],
                       page: int = Query(1, ge=1, description="页码，从1开始"),
                       size: int = Query(20, ge=1, le=100, description="每页数量"),
                       topic_id: int | None = Query(None, ge=1, description="按专题过滤")):
    return agent_service.get_marking_result(db, page, size, topic_id)
