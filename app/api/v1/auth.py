"""API router for login and user account management.

Roles:
- admin   — creates teacher/student/admin accounts in their tenant
- teacher — creates exams; can also create student accounts in their tenant
- student — attends exams
"""

import logging
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth.jwt_handler import create_access_token, require_role
from app.db import async_session_factory
from app.models.user import UserRole
from app.schemas.user import LoginRequest, LoginResponse, UserCreate, UserResponse
from app.services.user_service import UsernameTakenError, UserService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

ALL_ROLES = tuple(r.value for r in UserRole)


async def get_db():
    """Dependency to get a DB session."""
    async with async_session_factory() as session:
        yield session


@router.post("/login", response_model=LoginResponse, summary="User login")
async def login(request: LoginRequest, db: AsyncSession = Depends(get_db)) -> LoginResponse:
    """Authenticate a teacher, student or admin and return a JWT with their details."""
    user_service = UserService()
    user = await user_service.authenticate(db, request.username, request.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token = create_access_token(user_service.token_claims(user))
    return LoginResponse(access_token=access_token, user=user_service.to_response(user))


@router.get("/me", response_model=UserResponse, summary="Current user")
async def get_me(
    token_data: dict = Depends(require_role(*ALL_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    """Return the logged-in user's account details."""
    user_service = UserService()
    user = await user_service.get_user(db, token_data["sub"])
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    return user_service.to_response(user)


@router.get("/users", response_model=List[UserResponse], summary="List user accounts")
async def list_users(
    role: Optional[Literal["admin", "teacher", "student"]] = None,
    token_data: dict = Depends(require_role(UserRole.ADMIN.value, UserRole.TEACHER.value)),
    db: AsyncSession = Depends(get_db),
) -> List[UserResponse]:
    """Accounts in the caller's tenant, e.g. ?role=student to pick students for an exam.

    Teachers can only list students.
    """
    if token_data["role"] == UserRole.TEACHER.value:
        if role not in (None, UserRole.STUDENT.value):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Teachers can only list student accounts",
            )
        role = UserRole.STUDENT.value

    user_service = UserService()
    users = await user_service.list_users(db, token_data["tenant_id"], role)
    return [user_service.to_response(u) for u in users]


@router.post(
    "/users",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a user account",
)
async def create_user(
    request: UserCreate,
    token_data: dict = Depends(require_role(UserRole.ADMIN.value, UserRole.TEACHER.value)),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    """Create an account in the caller's tenant.

    Admins can create any role; teachers can only create students.
    """
    if token_data["role"] == UserRole.TEACHER.value and request.role != UserRole.STUDENT.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Teachers can only create student accounts",
        )

    user_service = UserService()
    try:
        user = await user_service.create_user(db, token_data["tenant_id"], request)
    except UsernameTakenError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Username '{request.username}' is already taken",
        )

    logger.info("User %s created %s account: %s", token_data["sub"], user.role, user.username)
    return user_service.to_response(user)
