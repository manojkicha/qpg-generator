"""Schema definitions for authentication and user accounts."""

from typing import Literal, Optional
from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    """Credentials submitted from the UI login form."""
    username: str
    password: str


class UserResponse(BaseModel):
    """Public view of a user account (never includes the password hash)."""
    user_id: str
    tenant_id: str
    username: str
    full_name: str
    email: Optional[str] = None
    role: str


class LoginResponse(BaseModel):
    """JWT plus the logged-in user's details, so the UI can route by role."""
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


class UserCreate(BaseModel):
    """Create a teacher/student/admin account inside the caller's tenant."""
    username: str = Field(..., min_length=3, max_length=100)
    password: str = Field(..., min_length=8, max_length=128)
    full_name: str = Field(..., min_length=1, max_length=255)
    email: Optional[str] = Field(None, max_length=255)
    role: Literal["admin", "teacher", "student"]
