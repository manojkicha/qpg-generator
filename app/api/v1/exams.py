"""FastAPI router for MCQ exams.

Teacher (role teacher/admin):
- POST /api/v1/exams                    — create exam; returns the generated questions (or ?background=true)
- GET  /api/v1/exams                    — exams created by the logged-in teacher
- GET  /api/v1/exams/{exam_id}          — status + questions WITH answers
- POST /api/v1/exams/{exam_id}/publish  — set exam window and allowed students

Student (role student):
- GET  /api/v1/exams/available          — published exams the student can attend
- POST /api/v1/exams/{exam_id}/paper    — the student's shuffled paper, WITHOUT answers

Auth (EXAM_REQUIRE_USER_CLAIMS):
- False (default): only the token's validity is checked; tenant_id and user
  details come from the request (body, or query string for GET).
- True: the token's role must fit the endpoint, and the request's user details
  and tenant must match the token's sub / tenant_id.
"""

import logging
from typing import List, Optional, Union
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth.jwt_handler import require_role, validate_token
from app.core.config import settings
from app.db import async_session_factory
from app.models.user import UserRole
from app.schemas.exam import (
    AvailableExam, ExamCreate, ExamCreated, ExamDetail, ExamPublish, ExamSummary,
    PaperRequest, StudentPaper,
)
from app.services.exam_planner import PlanError
from app.services.exam_service import ExamAccessError, ExamService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/exams", tags=["exams"])

def _exam_auth(*roles: str):
    """Valid token always; role and user claims only when EXAM_REQUIRE_USER_CLAIMS is on."""
    check_role = require_role(*roles)

    async def dependency(token_data: dict = Depends(validate_token)) -> dict:
        if settings.exam_require_user_claims:
            return await check_role(token_data=token_data)
        return token_data

    return dependency


teacher_only = _exam_auth(UserRole.TEACHER.value, UserRole.ADMIN.value)
student_only = _exam_auth(UserRole.STUDENT.value)


async def get_db():
    """Dependency to get a DB session."""
    async with async_session_factory() as session:
        yield session


def _check_identity(body_user_id: Optional[str], token_data: dict) -> str:
    """The user id from the request; must be the logged-in user in strict mode."""
    if settings.exam_require_user_claims:
        if body_user_id is not None and body_user_id != token_data["sub"]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User details in the request do not match the logged-in user",
            )
        return token_data["sub"]
    if not body_user_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="User id is required in the request",
        )
    return body_user_id


def _tenant(request_tenant_id: Optional[str], token_data: dict) -> str:
    """The tenant from the request; must match the token's tenant in strict mode."""
    if settings.exam_require_user_claims:
        if request_tenant_id is not None and request_tenant_id != token_data["tenant_id"]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="tenant_id in the request does not match the logged-in user",
            )
        return token_data["tenant_id"]
    if not request_tenant_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="tenant_id is required in the request",
        )
    try:
        UUID(request_tenant_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"tenant_id must be a UUID, got '{request_tenant_id}'",
        )
    return request_tenant_id


async def _get_exam_or_404(db: AsyncSession, tenant_id: str, exam_id: str):
    exam = await ExamService().get_exam(db, tenant_id, exam_id)
    if not exam:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Exam {exam_id} not found")
    return exam


@router.post(
    "",
    response_model=Union[ExamDetail, ExamCreated],
    status_code=status.HTTP_201_CREATED,
    summary="Create an MCQ exam and return its questions",
    responses={202: {"model": ExamCreated, "description": "Accepted (background=true)"}},
)
async def create_exam(
    request: ExamCreate,
    background_tasks: BackgroundTasks,
    response: Response,
    background: bool = Query(
        False, description="Return immediately and generate in the background; fetch with GET /exams/{exam_id}"
    ),
    token_data: dict = Depends(teacher_only),
    db: AsyncSession = Depends(get_db),
) -> Union[ExamDetail, ExamCreated]:
    """Validate and plan the exam, generate its questions, and return them with answers (201).

    Generation takes roughly 15–60 seconds depending on the number of questions.
    With ?background=true it returns 202 with just the exam_id instead.
    """
    teacher_id = _check_identity(request.requested_by.user_id, token_data)
    tenant_id = _tenant(request.tenant_id, token_data)

    exam_service = ExamService()
    try:
        exam = await exam_service.create_exam(db, tenant_id, request)
    except PlanError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e))
    logger.info("Teacher %s created exam %s", teacher_id, exam.id)

    if background:
        background_tasks.add_task(exam_service.run_generation, str(exam.id))
        response.status_code = status.HTTP_202_ACCEPTED
        return ExamCreated(
            exam_id=str(exam.id),
            status=exam.status,
            total_questions=sum(b["count"] for b in exam.plan_json),
            created_at=exam.created_at,
        )

    await exam_service.run_generation(str(exam.id))
    await db.refresh(exam)  # generation updated the exam in its own session
    if exam.status == "failed":
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Question generation failed: {exam.error_message}",
        )
    return await exam_service.exam_detail(db, exam)


@router.get("", response_model=List[ExamSummary], summary="List my exams")
async def list_my_exams(
    tenant_id: Optional[str] = Query(None),
    user_id: Optional[str] = Query(None, description="Teacher's user id"),
    token_data: dict = Depends(teacher_only),
    db: AsyncSession = Depends(get_db),
) -> List[ExamSummary]:
    """Exams created by the teacher, newest first."""
    return await ExamService().list_teacher_exams(
        db, _tenant(tenant_id, token_data), _check_identity(user_id, token_data)
    )


@router.get("/available", response_model=List[AvailableExam], summary="Exams I can attend")
async def list_available_exams(
    tenant_id: Optional[str] = Query(None),
    student_id: Optional[str] = Query(None),
    token_data: dict = Depends(student_only),
    db: AsyncSession = Depends(get_db),
) -> List[AvailableExam]:
    """Published exams the student is allowed to attend and that haven't ended."""
    return await ExamService().list_available_exams(
        db, _tenant(tenant_id, token_data), _check_identity(student_id, token_data)
    )


@router.get("/{exam_id}", response_model=ExamDetail, summary="Get exam with answers")
async def get_exam(
    exam_id: str,
    tenant_id: Optional[str] = Query(None),
    token_data: dict = Depends(teacher_only),
    db: AsyncSession = Depends(get_db),
) -> ExamDetail:
    """Teacher view: status, generation summary and every question with its answer."""
    exam = await _get_exam_or_404(db, _tenant(tenant_id, token_data), exam_id)
    return await ExamService().exam_detail(db, exam)


@router.post("/{exam_id}/publish", response_model=ExamDetail, summary="Publish an exam")
async def publish_exam(
    exam_id: str,
    request: ExamPublish,
    token_data: dict = Depends(teacher_only),
    db: AsyncSession = Depends(get_db),
) -> ExamDetail:
    """Open a ready exam to students between start_at and end_at.

    Can be called again to change the window until the exam starts.
    """
    teacher_id = _check_identity(request.requested_by.user_id, token_data)
    exam_service = ExamService()
    exam = await _get_exam_or_404(db, _tenant(request.tenant_id, token_data), exam_id)
    try:
        exam = await exam_service.publish(db, exam, request)
    except ExamAccessError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    logger.info("Teacher %s published exam %s", teacher_id, exam_id)
    return await exam_service.exam_detail(db, exam)


@router.post("/{exam_id}/paper", response_model=StudentPaper, summary="Get my exam paper")
async def get_my_paper(
    exam_id: str,
    request: PaperRequest,
    token_data: dict = Depends(student_only),
    db: AsyncSession = Depends(get_db),
) -> StudentPaper:
    """The student's paper: same questions as everyone, in a shuffled order with
    shuffled options. Calling again returns the same paper. Answers are never included."""
    _check_identity(request.student.student_id, token_data)
    exam = await _get_exam_or_404(db, _tenant(request.tenant_id, token_data), exam_id)
    try:
        return await ExamService().get_student_paper(db, exam, request.student)
    except ExamAccessError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
