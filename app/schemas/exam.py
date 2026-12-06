"""Schema definitions for MCQ exams.

Teacher request shape (subjects → chapters → difficulty):

{
  "title": "Unit Test 1", "grade": "Grade 11", "total_questions": 75,
  "requested_by": {"user_id": "...", "name": "..."},
  "subjects": [
    {"subject": "Physics", "question_count": 40,
     "difficulty": {"easy": 10, "medium": 20, "hard": 10},
     "chapters": [{"chapter_id": "...", "question_count": 20, "difficulty_level": "hard"},
                  {"chapter_id": "..."}]},
    {"subject": "Chemistry", "difficulty_level": "medium"}
  ]
}

Difficulty at any level is either per-level counts (`difficulty`) or a single
`difficulty_level`. Missing counts are spread evenly; see services/exam_planner.py.
"""

from datetime import datetime
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

DifficultyLevel = Literal["easy", "medium", "hard"]


class DifficultySplit(BaseModel):
    """Number of questions per difficulty level."""
    easy: int = Field(0, ge=0)
    medium: int = Field(0, ge=0)
    hard: int = Field(0, ge=0)

    @property
    def total(self) -> int:
        return self.easy + self.medium + self.hard

    def as_dict(self) -> Dict[str, int]:
        return {"easy": self.easy, "medium": self.medium, "hard": self.hard}

    @model_validator(mode="after")
    def _not_empty(self):
        if self.total == 0:
            raise ValueError("difficulty must contain at least one question")
        return self


class _DifficultyNode(BaseModel):
    """Common fields for a subject or chapter: count + difficulty."""
    question_count: Optional[int] = Field(None, ge=1, description="Questions for this item; spread evenly if omitted")
    difficulty: Optional[DifficultySplit] = Field(None, description="Per-level counts, e.g. {easy: 5, medium: 10, hard: 5}")
    difficulty_level: Optional[DifficultyLevel] = Field(None, description="Single level for all questions of this item")

    @model_validator(mode="after")
    def _check_difficulty(self):
        if self.difficulty and self.difficulty_level:
            raise ValueError("Use either 'difficulty' or 'difficulty_level', not both")
        if self.difficulty:
            if self.question_count is None:
                self.question_count = self.difficulty.total
            elif self.question_count != self.difficulty.total:
                raise ValueError(
                    f"difficulty adds up to {self.difficulty.total} but question_count is {self.question_count}"
                )
        return self


class ChapterRequest(_DifficultyNode):
    """A chapter to draw questions from (chapter_id from GET /catalog/books/{book_id}/chapters)."""
    chapter_id: str


class SubjectRequest(_DifficultyNode):
    """A subject; its book is book_id, or the tenant's single READY book for grade + subject."""
    subject: str = Field(..., min_length=1)
    book_id: Optional[str] = None
    chapters: Optional[List[ChapterRequest]] = Field(
        None, min_length=1, description="Chapters to use; all chapters of the book if omitted"
    )

    @model_validator(mode="after")
    def _unique_chapters(self):
        if self.chapters:
            ids = [c.chapter_id for c in self.chapters]
            if len(ids) != len(set(ids)):
                raise ValueError(f"Duplicate chapter_id in subject '{self.subject}'")
        return self


class TeacherDetails(BaseModel):
    """Teacher details sent by the UI; user_id must match the logged-in user."""
    model_config = ConfigDict(extra="allow")

    user_id: str
    name: str
    email: Optional[str] = None


class ExamCreate(BaseModel):
    """Teacher request to create an MCQ exam."""
    tenant_id: Optional[str] = Field(None, description="Tenant UUID; required unless taken from the token")
    title: str = Field(..., min_length=1, max_length=255)
    grade: str = Field(..., min_length=1, max_length=50)
    duration_minutes: Optional[int] = Field(None, ge=1)
    total_questions: Optional[int] = Field(None, ge=1, description="Defaults to the sum of subject counts")
    difficulty: Optional[DifficultySplit] = None
    difficulty_level: Optional[DifficultyLevel] = None
    subjects: List[SubjectRequest] = Field(..., min_length=1)
    requested_by: TeacherDetails

    @model_validator(mode="after")
    def _check_difficulty(self):
        if self.difficulty and self.difficulty_level:
            raise ValueError("Use either 'difficulty' or 'difficulty_level', not both")
        if self.difficulty:
            if self.total_questions is None:
                self.total_questions = self.difficulty.total
            elif self.total_questions != self.difficulty.total:
                raise ValueError(
                    f"difficulty adds up to {self.difficulty.total} but total_questions is {self.total_questions}"
                )
        return self


class ExamPublish(BaseModel):
    """Exam window and (optionally) which students may attend."""
    model_config = ConfigDict(extra="forbid")

    tenant_id: Optional[str] = Field(None, description="Tenant UUID; required unless taken from the token")
    start_at: datetime
    end_at: datetime
    allowed_student_ids: Optional[List[str]] = Field(
        None, description="User ids of students allowed to attend; any student of the tenant if omitted"
    )
    requested_by: TeacherDetails

    @model_validator(mode="after")
    def _check_window(self):
        if self.end_at <= self.start_at:
            raise ValueError("end_at must be after start_at")
        return self


class StudentDetails(BaseModel):
    """Student details sent by the UI; student_id must match the logged-in user."""
    model_config = ConfigDict(extra="allow")

    student_id: str
    name: str
    roll_number: Optional[str] = None
    class_section: Optional[str] = None


class PaperRequest(BaseModel):
    """Student request for their exam paper."""
    tenant_id: Optional[str] = Field(None, description="Tenant UUID; required unless taken from the token")
    student: StudentDetails


# ─── Responses ────────────────────────────────────────────────────────────────

class ExamCreated(BaseModel):
    exam_id: str
    status: str
    total_questions: int
    created_at: datetime


class OptionItem(BaseModel):
    key: str
    text: str


class AnswerItem(BaseModel):
    key: str
    text: str


class TeacherQuestion(BaseModel):
    """A question as the teacher sees it — includes the answer."""
    question_id: str
    question_number: int
    subject: str
    chapter_id: str
    chapter: str
    difficulty: str
    question_text: str
    options: List[OptionItem]
    answer: AnswerItem


class ExamSummary(BaseModel):
    exam_id: str
    title: str
    grade: str
    duration_minutes: Optional[int] = None
    status: str
    progress_percentage: int
    total_questions: int
    created_by: Dict[str, Optional[str]]
    start_at: Optional[datetime] = None
    end_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


class ExamDetail(ExamSummary):
    """Teacher view of an exam."""
    summary: Optional[dict] = None
    error_message: Optional[str] = None
    allowed_student_ids: Optional[List[str]] = None
    questions: List[TeacherQuestion] = Field(default_factory=list)


class StudentQuestion(BaseModel):
    """A question as the student sees it — never includes the answer."""
    question_id: str
    question_number: int
    subject: str
    chapter: str
    question_text: str
    options: List[OptionItem]


class StudentPaper(BaseModel):
    exam_id: str
    title: str
    grade: str
    duration_minutes: Optional[int] = None
    start_at: datetime
    end_at: datetime
    student: dict
    total_questions: int
    questions: List[StudentQuestion]


class AvailableExam(BaseModel):
    """A published exam a student can attend (or will be able to)."""
    exam_id: str
    title: str
    grade: str
    duration_minutes: Optional[int] = None
    total_questions: int
    start_at: datetime
    end_at: datetime
