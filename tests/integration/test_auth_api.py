"""Integration tests for login and user creation against a temporary SQLite DB."""

import asyncio
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import create_app
from app.api.v1 import auth
from app.core.config import settings
from app.models.base import Base
from app.models.user import User  # noqa: F401  (registers the table)
from app.schemas.user import UserCreate
from app.services.user_service import UserService

TENANT_ID = str(uuid4())


@pytest.fixture
def client(tmp_path, monkeypatch):
    # Fast hashing for tests
    monkeypatch.setattr(settings, "password_hash_iterations", 1000)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'auth.db'}")
    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(lambda c: User.__table__.create(c))
        async with session_factory() as session:
            await UserService().create_user(
                session, TENANT_ID,
                UserCreate(username="admin1", password="admin-pass", full_name="Admin", role="admin"),
            )

    asyncio.run(setup())

    async def override_get_db():
        async with session_factory() as session:
            yield session

    app = create_app()
    app.dependency_overrides[auth.get_db] = override_get_db
    yield TestClient(app)
    asyncio.run(engine.dispose())


def _login(client, username, password):
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_login_returns_token_and_user(client):
    response = _login(client, "admin1", "admin-pass")
    assert response.status_code == 200
    data = response.json()
    assert data["token_type"] == "bearer"
    assert data["user"]["role"] == "admin"
    assert data["user"]["tenant_id"] == TENANT_ID
    assert "password_hash" not in data["user"]


def test_login_rejects_bad_credentials(client):
    assert _login(client, "admin1", "wrong").status_code == 401
    assert _login(client, "nobody", "admin-pass").status_code == 401


def test_admin_creates_teacher_and_teacher_creates_student(client):
    admin_token = _login(client, "admin1", "admin-pass").json()["access_token"]

    response = client.post(
        "/api/v1/auth/users",
        headers=_auth(admin_token),
        json={"username": "teacher1", "password": "teacher-pass", "full_name": "T One", "role": "teacher"},
    )
    assert response.status_code == 201
    assert response.json()["tenant_id"] == TENANT_ID

    teacher_token = _login(client, "teacher1", "teacher-pass").json()["access_token"]
    response = client.post(
        "/api/v1/auth/users",
        headers=_auth(teacher_token),
        json={"username": "student1", "password": "student-pass", "full_name": "S One", "role": "student"},
    )
    assert response.status_code == 201

    me = client.get("/api/v1/auth/me", headers=_auth(_login(client, "student1", "student-pass").json()["access_token"]))
    assert me.status_code == 200
    assert me.json()["role"] == "student"


def test_teacher_cannot_create_teacher(client):
    admin_token = _login(client, "admin1", "admin-pass").json()["access_token"]
    client.post(
        "/api/v1/auth/users",
        headers=_auth(admin_token),
        json={"username": "teacher2", "password": "teacher-pass", "full_name": "T Two", "role": "teacher"},
    )
    teacher_token = _login(client, "teacher2", "teacher-pass").json()["access_token"]

    response = client.post(
        "/api/v1/auth/users",
        headers=_auth(teacher_token),
        json={"username": "teacher3", "password": "teacher-pass", "full_name": "T Three", "role": "teacher"},
    )
    assert response.status_code == 403


def test_student_cannot_create_users_and_duplicate_username_conflicts(client):
    admin_token = _login(client, "admin1", "admin-pass").json()["access_token"]
    body = {"username": "student9", "password": "student-pass", "full_name": "S Nine", "role": "student"}
    assert client.post("/api/v1/auth/users", headers=_auth(admin_token), json=body).status_code == 201
    assert client.post("/api/v1/auth/users", headers=_auth(admin_token), json=body).status_code == 409

    student_token = _login(client, "student9", "student-pass").json()["access_token"]
    body["username"] = "student10"
    assert client.post("/api/v1/auth/users", headers=_auth(student_token), json=body).status_code == 403
