"""Book chapter model — the chapters teachers can pick questions from."""

from uuid import uuid4

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from app.models.base import Base


class BookChapter(Base):
    """A chapter of a READY book.

    `name` is exactly the chapter label stored on the book's indexed chunks,
    so it can be used as the retrieval filter.
    """
    __tablename__ = "book_chapters"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    book_id = Column(UUID(as_uuid=True), ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True)
    source_document_id = Column(UUID(as_uuid=True), nullable=False)
    chapter_number = Column(Integer, nullable=False)
    name = Column(String(500), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint('book_id', 'name', name='uq_book_chapters_book_name'),
    )
