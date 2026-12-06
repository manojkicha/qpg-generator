"""Exam Service — exam lifecycle and per-student papers.

Teacher:  create (plan + queue generation) → generation worker → ready → publish
Student:  get_or_create_paper — no LLM; every student gets the same questions,
          with question order and option order shuffled by a seed derived from
          (exam_id, student_id), so a refresh always returns the same paper.
"""

import hashlib
import logging
import random
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Dict, List, Optional
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.book import Book, BookStatus
from app.models.exam import Exam, ExamQuestion, ExamStatus, ExamStudentPaper
from app.schemas.exam import (
    AnswerItem, AvailableExam, ExamCreate, ExamDetail, ExamPublish, ExamSummary,
    OptionItem, StudentDetails, StudentPaper, StudentQuestion, TeacherQuestion,
)
from app.services.chapter_service import ChapterService
from app.services.exam_planner import Bucket, PlanError, ResolvedSubject, build_plan

logger = logging.getLogger(__name__)

KEYS = "ABCD"

# Questions never change once an exam is ready, so they're cached per process
# to keep exam start (many students at once) to a couple of small queries.
_QUESTION_CACHE_SIZE = 256
_question_cache: "OrderedDict[str, Dict[int, ExamQuestion]]" = OrderedDict()


class ExamAccessError(Exception):
    """A student can't get the paper right now. status_code is the HTTP status to return."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Treat naive datetimes as UTC (SQLite returns them naive)."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def paper_layout(exam_id: str, student_id: str, seqs: List[int]) -> tuple[str, List[int], Dict[str, List[int]]]:
    """Deterministic question order and option orders for one student."""
    seed = hashlib.sha256(f"{exam_id}:{student_id}".encode("utf-8")).hexdigest()
    rng = random.Random(seed)
    question_order = list(seqs)
    rng.shuffle(question_order)
    option_orders = {str(seq): rng.sample(range(4), 4) for seq in sorted(seqs)}
    return seed, question_order, option_orders


class ExamService:
    """Service for MCQ exams."""

    # ─── Teacher: create ──────────────────────────────────────────────────────

    async def resolve_subjects(
        self, session: AsyncSession, tenant_id: str, request: ExamCreate
    ) -> List[ResolvedSubject]:
        """Look up each subject's book and chapters. Raises PlanError if anything is missing."""
        chapter_service = ChapterService()
        resolved = []

        for subject in request.subjects:
            label = f"Subject '{subject.subject}'"
            if subject.book_id:
                book = await chapter_service.get_ready_book(session, tenant_id, subject.book_id)
                if not book:
                    raise PlanError(f"{label}: ready book {subject.book_id} not found")
            else:
                result = await session.execute(select(Book).where(
                    Book.tenant_id == UUID(tenant_id),
                    Book.grade == request.grade,
                    Book.subject == subject.subject,
                    Book.status == BookStatus.READY,
                ))
                books = result.scalars().all()
                if not books:
                    raise PlanError(f"{label}: no ready book for grade '{request.grade}'")
                if len(books) > 1:
                    raise PlanError(f"{label}: {len(books)} books found for grade '{request.grade}'; pass book_id")
                book = books[0]

            chapters = await chapter_service.list_chapters(session, book)
            by_id = {str(c.id): c for c in chapters}

            if subject.chapters:
                unknown = [c.chapter_id for c in subject.chapters if c.chapter_id not in by_id]
                if unknown:
                    raise PlanError(f"{label}: unknown chapter_id(s) for this book: {', '.join(unknown)}")
                selected = [(c.chapter_id, by_id[c.chapter_id].name) for c in subject.chapters]
            else:
                selected = [(str(c.id), c.name) for c in chapters]

            resolved.append(ResolvedSubject(
                subject=subject.subject,
                book_id=str(book.id),
                source_document_id=str(book.source_document_id),
                chapters=selected,
                chapters_explicit=bool(subject.chapters),
            ))
        return resolved

    async def create_exam(
        self, session: AsyncSession, tenant_id: str, request: ExamCreate
    ) -> Exam:
        """Validate and plan the request, then store the exam as GENERATING."""
        subjects = await self.resolve_subjects(session, tenant_id, request)
        buckets = build_plan(request, subjects, settings.mcq_max_questions)

        exam = Exam(
            tenant_id=UUID(tenant_id),
            title=request.title,
            grade=request.grade,
            duration_minutes=request.duration_minutes,
            status=ExamStatus.GENERATING.value,
            progress_percentage=0,
            request_json=request.model_dump(mode="json"),
            plan_json=[b.to_dict() for b in buckets],
            created_by_user_id=request.requested_by.user_id,
            created_by_name=request.requested_by.name,
            created_by_email=request.requested_by.email,
        )
        session.add(exam)
        await session.commit()
        await session.refresh(exam)
        return exam

    # ─── Teacher: view / publish ──────────────────────────────────────────────

    async def get_exam(self, session: AsyncSession, tenant_id: str, exam_id: str) -> Optional[Exam]:
        try:
            exam = await session.get(Exam, UUID(exam_id))
        except ValueError:
            return None
        if not exam or exam.tenant_id != UUID(tenant_id):
            return None
        return exam

    async def list_teacher_exams(self, session: AsyncSession, tenant_id: str, user_id: str) -> List[ExamSummary]:
        result = await session.execute(
            select(Exam)
            .where(Exam.tenant_id == UUID(tenant_id), Exam.created_by_user_id == user_id)
            .order_by(Exam.created_at.desc())
        )
        exams = result.scalars().all()
        counts = await self._question_counts(session, [e.id for e in exams])
        return [self._summary(e, counts.get(e.id, 0)) for e in exams]

    async def exam_detail(self, session: AsyncSession, exam: Exam) -> ExamDetail:
        """Teacher view: all questions with answers, in canonical order."""
        questions = await self._load_questions(session, exam.id)
        teacher_questions = [
            TeacherQuestion(
                question_id=str(q.id),
                question_number=q.seq,
                subject=q.subject,
                chapter_id=q.chapter_id,
                chapter=q.chapter_name,
                difficulty=q.difficulty,
                question_text=q.question_text,
                options=[OptionItem(key=KEYS[i], text=t) for i, t in enumerate(q.options)],
                answer=AnswerItem(key=KEYS[q.answer_index], text=q.options[q.answer_index]),
            )
            for q in questions
        ]
        return ExamDetail(
            **self._summary(exam, len(questions)).model_dump(),
            summary=exam.summary_json,
            error_message=exam.error_message,
            allowed_student_ids=exam.allowed_student_ids,
            questions=teacher_questions,
        )

    async def publish(self, session: AsyncSession, exam: Exam, request: ExamPublish) -> Exam:
        if exam.status not in (ExamStatus.READY.value, ExamStatus.PUBLISHED.value):
            raise ExamAccessError(409, f"Exam is '{exam.status}'; only a ready exam can be published")
        if exam.status == ExamStatus.PUBLISHED.value and _as_utc(exam.start_at) <= datetime.now(timezone.utc):
            raise ExamAccessError(409, "Exam has already started; its window can no longer be changed")

        exam.start_at = _as_utc(request.start_at)
        exam.end_at = _as_utc(request.end_at)
        exam.allowed_student_ids = request.allowed_student_ids
        exam.status = ExamStatus.PUBLISHED.value
        exam.published_at = datetime.now(timezone.utc)
        await session.commit()
        await session.refresh(exam)
        return exam

    # ─── Student ──────────────────────────────────────────────────────────────

    async def list_available_exams(
        self, session: AsyncSession, tenant_id: str, student_id: str
    ) -> List[AvailableExam]:
        """Published exams the student may attend that haven't ended yet."""
        result = await session.execute(
            select(Exam)
            .where(Exam.tenant_id == UUID(tenant_id), Exam.status == ExamStatus.PUBLISHED.value)
            .order_by(Exam.start_at)
        )
        now = datetime.now(timezone.utc)
        exams = [
            e for e in result.scalars().all()
            if _as_utc(e.end_at) > now
            and (e.allowed_student_ids is None or student_id in e.allowed_student_ids)
        ]
        counts = await self._question_counts(session, [e.id for e in exams])
        return [
            AvailableExam(
                exam_id=str(e.id),
                title=e.title,
                grade=e.grade,
                duration_minutes=e.duration_minutes,
                total_questions=counts.get(e.id, 0),
                start_at=_as_utc(e.start_at),
                end_at=_as_utc(e.end_at),
            )
            for e in exams
        ]

    async def get_student_paper(
        self, session: AsyncSession, exam: Exam, student: StudentDetails
    ) -> StudentPaper:
        """The student's shuffled paper (created on first request). Never includes answers."""
        if exam.status != ExamStatus.PUBLISHED.value:
            raise ExamAccessError(409, "Exam is not published")
        now = datetime.now(timezone.utc)
        start_at, end_at = _as_utc(exam.start_at), _as_utc(exam.end_at)
        if now < start_at:
            raise ExamAccessError(403, f"Exam starts at {start_at.isoformat()}")
        if now >= end_at:
            raise ExamAccessError(403, "Exam has ended")
        if exam.allowed_student_ids is not None and student.student_id not in exam.allowed_student_ids:
            raise ExamAccessError(403, "You are not registered for this exam")

        questions = await self._cached_questions(session, exam.id)
        paper = await self._get_or_create_paper(session, exam, student, sorted(questions))

        student_questions = []
        for number, seq in enumerate(paper.question_order, start=1):
            q = questions[seq]
            order = paper.option_orders[str(seq)]
            student_questions.append(StudentQuestion(
                question_id=str(q.id),
                question_number=number,
                subject=q.subject,
                chapter=q.chapter_name,
                question_text=q.question_text,
                options=[OptionItem(key=KEYS[k], text=q.options[i]) for k, i in enumerate(order)],
            ))

        return StudentPaper(
            exam_id=str(exam.id),
            title=exam.title,
            grade=exam.grade,
            duration_minutes=exam.duration_minutes,
            start_at=start_at,
            end_at=end_at,
            student=paper.student_details,
            total_questions=len(student_questions),
            questions=student_questions,
        )

    async def _get_or_create_paper(
        self, session: AsyncSession, exam: Exam, student: StudentDetails, seqs: List[int]
    ) -> ExamStudentPaper:
        existing = await self._find_paper(session, exam.id, student.student_id)
        if existing:
            return existing

        seed, question_order, option_orders = paper_layout(str(exam.id), student.student_id, seqs)
        session.add(ExamStudentPaper(
            exam_id=exam.id,
            student_id=student.student_id,
            student_details=student.model_dump(mode="json"),
            seed=seed,
            question_order=question_order,
            option_orders=option_orders,
        ))
        try:
            await session.commit()
        except IntegrityError:
            # The same student's other request (e.g. a second tab) created it first
            await session.rollback()
        return await self._find_paper(session, exam.id, student.student_id)

    async def _find_paper(self, session: AsyncSession, exam_id: UUID, student_id: str) -> Optional[ExamStudentPaper]:
        result = await session.execute(select(ExamStudentPaper).where(
            ExamStudentPaper.exam_id == exam_id,
            ExamStudentPaper.student_id == student_id,
        ))
        return result.scalar_one_or_none()

    # ─── Generation worker ────────────────────────────────────────────────────

    async def run_generation(self, exam_id: str, generation_service=None) -> None:
        """Background task: generate the exam's questions and mark it READY or FAILED."""
        from app.db import async_session_factory
        from app.services.mcq_generation_service import MCQGenerationService

        async with async_session_factory() as session:
            exam = await session.get(Exam, UUID(exam_id))
            if not exam:
                logger.error("Exam %s not found for generation", exam_id)
                return
            buckets = [Bucket(**b) for b in exam.plan_json]
            grade = exam.grade

        async def on_progress(done: int, total: int) -> None:
            await self._set_fields(exam_id, progress_percentage=min(95, 5 + int(90 * done / total)))

        generator = generation_service or MCQGenerationService()
        try:
            result = await generator.generate(buckets, grade, on_progress=on_progress)
            if not result.questions:
                raise RuntimeError("No valid questions could be generated: " + "; ".join(result.summary["flags"]))

            async with async_session_factory() as session:
                for seq, q in enumerate(result.questions, start=1):
                    session.add(ExamQuestion(
                        exam_id=UUID(exam_id),
                        seq=seq,
                        subject=q.bucket.subject,
                        book_id=q.bucket.book_id,
                        chapter_id=q.bucket.chapter_id,
                        chapter_name=q.bucket.chapter_name,
                        difficulty=q.bucket.difficulty,
                        question_text=q.question_text,
                        options=q.options,
                        answer_index=q.answer_index,
                    ))
                await session.execute(update(Exam).where(Exam.id == UUID(exam_id)).values(
                    status=ExamStatus.READY.value,
                    progress_percentage=100,
                    summary_json=result.summary,
                    completed_at=datetime.now(timezone.utc),
                ))
                await session.commit()
            logger.info("Exam %s ready: %d/%d questions", exam_id,
                        result.summary["generated"], result.summary["requested"])
        except Exception as e:
            logger.error("Exam %s generation failed: %s", exam_id, e, exc_info=True)
            await self._set_fields(
                exam_id,
                status=ExamStatus.FAILED.value,
                error_message=str(e),
                completed_at=datetime.now(timezone.utc),
            )
        finally:
            if generation_service is None:
                await generator.close()

    async def _set_fields(self, exam_id: str, **values) -> None:
        from app.db import async_session_factory

        async with async_session_factory() as session:
            await session.execute(update(Exam).where(Exam.id == UUID(exam_id)).values(**values))
            await session.commit()

    # ─── Helpers ──────────────────────────────────────────────────────────────

    async def _load_questions(self, session: AsyncSession, exam_id: UUID) -> List[ExamQuestion]:
        result = await session.execute(
            select(ExamQuestion).where(ExamQuestion.exam_id == exam_id).order_by(ExamQuestion.seq)
        )
        return list(result.scalars().all())

    async def _cached_questions(self, session: AsyncSession, exam_id: UUID) -> Dict[int, ExamQuestion]:
        key = str(exam_id)
        cached = _question_cache.get(key)
        if cached is not None:
            _question_cache.move_to_end(key)
            return cached

        questions = {q.seq: q for q in await self._load_questions(session, exam_id)}
        for q in questions.values():
            session.expunge(q)  # detach so the cached objects outlive this session
        _question_cache[key] = questions
        if len(_question_cache) > _QUESTION_CACHE_SIZE:
            _question_cache.popitem(last=False)
        return questions

    async def _question_counts(self, session: AsyncSession, exam_ids: List[UUID]) -> Dict[UUID, int]:
        if not exam_ids:
            return {}
        result = await session.execute(
            select(ExamQuestion.exam_id, func.count())
            .where(ExamQuestion.exam_id.in_(exam_ids))
            .group_by(ExamQuestion.exam_id)
        )
        return {exam_id: count for exam_id, count in result.all()}

    @staticmethod
    def _summary(exam: Exam, question_count: int) -> ExamSummary:
        return ExamSummary(
            exam_id=str(exam.id),
            title=exam.title,
            grade=exam.grade,
            duration_minutes=exam.duration_minutes,
            status=exam.status,
            progress_percentage=exam.progress_percentage,
            total_questions=question_count,
            created_by={
                "user_id": exam.created_by_user_id,
                "name": exam.created_by_name,
                "email": exam.created_by_email,
            },
            start_at=_as_utc(exam.start_at),
            end_at=_as_utc(exam.end_at),
            created_at=_as_utc(exam.created_at),
        )
