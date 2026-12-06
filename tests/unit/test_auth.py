"""Unit tests for password hashing and role-checked tokens."""

import asyncio

import jwt
import pytest
from fastapi import HTTPException

from app.core.auth.jwt_handler import ALGORITHM, SECRET_KEY, create_access_token, require_role
from app.core.auth.passwords import hash_password, verify_password


def test_hash_and_verify_password():
    stored = hash_password("s3cret-pass", iterations=1000)
    assert stored.startswith("pbkdf2_sha256$1000$")
    assert verify_password("s3cret-pass", stored)
    assert not verify_password("wrong-pass", stored)


def test_same_password_hashes_differently():
    assert hash_password("same", iterations=1000) != hash_password("same", iterations=1000)


def test_verify_rejects_malformed_hash():
    assert not verify_password("x", "not-a-hash")
    assert not verify_password("x", "bcrypt$1$a$b")


def test_access_token_round_trip():
    token = create_access_token({"sub": "u1", "role": "teacher", "tenant_id": "t1"})
    payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    assert payload["sub"] == "u1"
    assert "exp" in payload


def _run(dependency, claims):
    return asyncio.run(dependency(token_data=claims))


def test_require_role_allows_matching_role():
    claims = {"sub": "u1", "role": "teacher", "tenant_id": "t1"}
    assert _run(require_role("teacher"), claims) == claims


def test_require_role_rejects_other_role():
    with pytest.raises(HTTPException) as exc:
        _run(require_role("teacher"), {"sub": "u1", "role": "student", "tenant_id": "t1"})
    assert exc.value.status_code == 403


def test_require_role_rejects_token_without_user_claims():
    # e.g. a token issued by the old demo login
    with pytest.raises(HTTPException) as exc:
        _run(require_role("teacher"), {"sub": "admin", "tenant_id": "demo"})
    assert exc.value.status_code == 401
