from datetime import datetime, timedelta, timezone

import jwt
from fastapi import HTTPException, status, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from app.core.config import settings

# Retrieve the secret key from settings (which loads from environment variables)
SECRET_KEY = settings.secret_key
ALGORITHM = "HS256"

# Claims every role-checked request needs (set by /auth/login)
REQUIRED_CLAIMS = ("sub", "role", "tenant_id")

# This creates the "Authorize" button in Swagger UI
security = HTTPBearer()


def create_access_token(claims: dict) -> str:
    """Sign a JWT with the configured secret and expiry."""
    to_encode = claims.copy()
    to_encode["exp"] = datetime.now(timezone.utc) + timedelta(
        minutes=settings.access_token_expire_minutes
    )
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


async def validate_token(credentials: HTTPAuthorizationCredentials = Depends(security)):
    """
    FastAPI dependency to validate JWT token.
    This will automatically appear in Swagger docs as a security requirement.
    """
    token = credentials.credentials
    try:
        # Decrypt/Verify the token
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Token: Token has expired"
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Token"
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid Token: {str(e)}"
        )


def require_role(*roles: str):
    """FastAPI dependency factory: valid token whose 'role' claim is one of `roles`.

    Returns the token claims (sub = user id, role, tenant_id, username, name).
    """
    async def dependency(token_data: dict = Depends(validate_token)) -> dict:
        missing = [claim for claim in REQUIRED_CLAIMS if not token_data.get(claim)]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=(
                    f"Invalid Token: missing claim(s) {', '.join(missing)}. "
                    "Log in again via POST /api/v1/auth/login with a teacher/student account"
                ),
            )
        if token_data["role"] not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"This action requires role: {', '.join(roles)}",
            )
        return token_data

    return dependency
