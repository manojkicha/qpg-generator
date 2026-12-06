"""User Service — account creation, login and the bootstrap admin."""

import asyncio
import logging
from functools import lru_cache
from typing import List, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth.passwords import hash_password, verify_password
from app.core.config import settings
from app.models.user import User, UserRole
from app.schemas.user import UserCreate, UserResponse

logger = logging.getLogger(__name__)

@lru_cache()
def _dummy_hash() -> str:
    """Verified against when the username does not exist, so a failed login
    takes the same time whether or not the account exists."""
    return hash_password("dummy-password-for-timing")


class UsernameTakenError(Exception):
    """Raised when creating a user whose username already exists."""


class UserService:
    """Service for user accounts and authentication."""

    @staticmethod
    def to_response(user: User) -> UserResponse:
        return UserResponse(
            user_id=str(user.id),
            tenant_id=str(user.tenant_id),
            username=user.username,
            full_name=user.full_name,
            email=user.email,
            role=user.role,
        )

    @staticmethod
    def token_claims(user: User) -> dict:
        """Claims embedded in the JWT; checked by require_role()."""
        return {
            "sub": str(user.id),
            "tenant_id": str(user.tenant_id),
            "role": user.role,
            "username": user.username,
            "name": user.full_name,
        }

    async def authenticate(
        self, session: AsyncSession, username: str, password: str
    ) -> Optional[User]:
        """Return the active user for these credentials, or None."""
        result = await session.execute(select(User).where(User.username == username))
        user = result.scalar_one_or_none()

        # PBKDF2 is CPU-heavy; keep it off the event loop
        stored_hash = user.password_hash if user else _dummy_hash()
        valid = await asyncio.to_thread(verify_password, password, stored_hash)

        if not user or not valid or not user.is_active:
            return None
        return user

    async def get_user(self, session: AsyncSession, user_id: str) -> Optional[User]:
        try:
            return await session.get(User, UUID(user_id))
        except ValueError:
            return None

    async def list_users(
        self, session: AsyncSession, tenant_id: str, role: Optional[str] = None
    ) -> List[User]:
        """Active users of a tenant, optionally of one role, sorted by name."""
        query = select(User).where(User.tenant_id == UUID(tenant_id), User.is_active.is_(True))
        if role:
            query = query.where(User.role == role)
        result = await session.execute(query.order_by(User.full_name))
        return list(result.scalars().all())

    async def create_user(
        self, session: AsyncSession, tenant_id: str, data: UserCreate
    ) -> User:
        """Create an account in the given tenant."""
        password_hash = await asyncio.to_thread(hash_password, data.password)
        user = User(
            tenant_id=UUID(tenant_id),
            username=data.username,
            email=data.email,
            full_name=data.full_name,
            role=data.role,
            password_hash=password_hash,
        )
        session.add(user)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            raise UsernameTakenError(data.username)
        await session.refresh(user)
        return user

    async def ensure_bootstrap_admin(self, session: AsyncSession) -> None:
        """Create the first admin from BOOTSTRAP_ADMIN_* settings if it doesn't exist.

        Without an admin nobody could create teacher/student accounts.
        """
        username = settings.bootstrap_admin_username
        password = settings.bootstrap_admin_password
        tenant_id = settings.bootstrap_admin_tenant_id
        if not (username and password and tenant_id):
            return

        result = await session.execute(select(User.id).where(User.username == username))
        if result.scalar_one_or_none():
            return

        await self.create_user(
            session,
            tenant_id,
            UserCreate(
                username=username,
                password=password,
                full_name=settings.bootstrap_admin_full_name,
                role=UserRole.ADMIN.value,
            ),
        )
        logger.info("Created bootstrap admin user: %s", username)
