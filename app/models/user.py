"""User model for teacher, student and admin accounts."""

from enum import Enum
from uuid import uuid4

from sqlalchemy import Boolean, Column, DateTime, String, func, Index
from sqlalchemy.dialects.postgresql import UUID
from app.models.base import Base


class UserRole(str, Enum):
    ADMIN = "admin"
    TEACHER = "teacher"
    STUDENT = "student"


class User(Base):
    """An account that can log in from the UI."""
    __tablename__ = "users"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    username = Column(String(100), nullable=False, unique=True)
    email = Column(String(255), nullable=True)
    full_name = Column(String(255), nullable=False)
    role = Column(String(20), nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index('ix_users_tenant_role', 'tenant_id', 'role'),
    )
