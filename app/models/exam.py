"""Exam models — MCQ exams created by teachers and attended by students.

- Exam               — the teacher's request, status and exam window
- ExamQuestion       — the generated MCQs (with answers); every student gets this same set
- ExamStudentPaper   — one row per student: their question order and option order
"""

from enum import Enum
from uuid import uuid4

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from app.models.base import Base


class ExamStatus(str, Enum):
    GENERATING = "generating"
    READY = "ready"
    FAILED = "failed"
    PUBLISHED = "published"


class Exam(Base):
    """An MCQ exam created by a teacher."""
    __tablename__ = "exams"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=False)
    title = Column(String(255), nullable=False)
    grade = Column(String(50), nullable=False)
    duration_minutes = Column(Integer, nullable=True)
    status = Column(String(20), nullable=False, default=ExamStatus.GENERATING.value)
    progress_percentage = Column(Integer, nullable=False, default=0)

    # Original request and the resolved generation plan (buckets)
    request_json = Column(JSON, nullable=False)
    plan_json = Column(JSON, nullable=True)
    summary_json = Column(JSON, nullable=True)
    error_message = Column(Text, nullable=True)

    # Teacher details, as sent in the request (verified against the token)
    created_by_user_id = Column(String(64), nullable=False, index=True)
    created_by_name = Column(String(255), nullable=False)
    created_by_email = Column(String(255), nullable=True)

    # Exam window and access, set at publish time
    start_at = Column(DateTime(timezone=True), nullable=True)
    end_at = Column(DateTime(timezone=True), nullable=True)
    allowed_student_ids = Column(JSON, nullable=True)  # null = any student in the tenant
    published_at = Column(DateTime(timezone=True), nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    completed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index('ix_exams_tenant_status', 'tenant_id', 'status'),
    )


class ExamQuestion(Base):
    """One generated MCQ. `options` is the canonical order; `answer_index` points into it."""
    __tablename__ = "exam_questions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    exam_id = Column(UUID(as_uuid=True), ForeignKey("exams.id", ondelete="CASCADE"), nullable=False, index=True)
    seq = Column(Integer, nullable=False)
    subject = Column(String(100), nullable=False)
    book_id = Column(String(64), nullable=False)
    chapter_id = Column(String(64), nullable=False)
    chapter_name = Column(String(500), nullable=False)
    difficulty = Column(String(10), nullable=False)
    question_text = Column(Text, nullable=False)
    options = Column(JSON, nullable=False)  # list of 4 strings
    answer_index = Column(Integer, nullable=False)

    __table_args__ = (
        UniqueConstraint('exam_id', 'seq', name='uq_exam_questions_exam_seq'),
    )


class ExamStudentPaper(Base):
    """A student's copy of the exam: same questions, shuffled order and options.

    question_order: list of ExamQuestion.seq in the order shown to the student
    option_orders:  {seq: [canonical option index shown as A, B, C, D]}
    """
    __tablename__ = "exam_student_papers"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    exam_id = Column(UUID(as_uuid=True), ForeignKey("exams.id", ondelete="CASCADE"), nullable=False)
    student_id = Column(String(64), nullable=False)
    student_details = Column(JSON, nullable=False)
    seed = Column(String(64), nullable=False)
    question_order = Column(JSON, nullable=False)
    option_orders = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint('exam_id', 'student_id', name='uq_exam_student_papers_exam_student'),
    )
