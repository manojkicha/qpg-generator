"""Schema definitions for the Book Catalog."""

from datetime import datetime
from enum import Enum
from uuid import UUID
from typing import Optional, List
from pydantic import BaseModel, Field, field_validator

class BookStatus(str, Enum):
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"

class BookBase(BaseModel):
    """Base book schema."""
    tenant_id: str
    grade: str
    subject: str
    title: str
    source_document_id: str

class BookCreate(BookBase):
    """Schema for internal book creation."""
    pass

class BulkBookItem(BaseModel):
    """Item for bulk ingestion request."""
    blob_url: str
    title: str
    subject: str
    grade: str

class BulkBookIngestRequest(BaseModel):
    """Schema for bulk ingestion of books."""
    tenant_id: str
    books: List[BulkBookItem]

class ChapterResponse(BaseModel):
    """A chapter teachers can select when creating an exam."""
    chapter_id: str
    book_id: str
    chapter_number: int
    name: str

class BookResponse(BookBase):
    """Schema for returning a book record."""
    id: str
    status: BookStatus
    created_at: datetime

    class Config:
        from_attributes = True

    @field_validator("id", "tenant_id", "source_document_id", mode="before")
    @classmethod
    def _uuid_to_str(cls, value):
        # PostgreSQL returns UUID objects for these columns
        return str(value) if isinstance(value, UUID) else value

class BookStatusResponse(BaseModel):
    """Ingestion status of a book, whatever its state (processing, ready or failed)."""
    book_id: str
    title: str
    grade: str
    subject: str
    source_document_id: str
    status: BookStatus
    error_message: Optional[str] = None
    chunk_count: Optional[int] = Field(
        None, description="Chunks stored in the vector store; null if it could not be read"
    )
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

class BookUploadResponse(BaseModel):
    """Schema for the initial upload response."""
    book_id: str
    status: BookStatus
    source_document_id: str
