"""End-to-end tests for the exam flow: teacher creates → generation → publish → students fetch papers.

Uses a temporary SQLite DB and a fake LLM/search, so no external services are needed.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db
import app.services.mcq_generation_service as mcq_module
from app.api import create_app
from app.api.v1 import auth, exams
from app.core.auth.jwt_handler import create_access_token
from app.core.config import settings
from app.models.base import Base
from app.models.book import Book, BookStatus
from app.models.book_chapter import BookChapter
from app.models.exam import Exam  # noqa: F401  (registers the tables)
from app.models.user import User  # noqa: F401
from app.schemas.user import UserCreate
from app.services.user_service import UserService
from tests.unit.test_mcq_generation import FakeLLM, FakeSearch

TENANT = str(uuid4())
OTHER_TENANT = str(uuid4())
PASSWORD = "password-123"

RealMCQGenerationService = mcq_module.MCQGenerationService


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "password_hash_iterations", 1000)
    monkeypatch.setattr(settings, "exam_require_user_claims", True)  # strict mode; lenient tests switch it off

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'exams.db'}")
    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    users = {}

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with session_factory() as session:
            service = UserService()
            for username, role, tenant in [
                ("teacher", "teacher", TENANT), ("stu1", "student", TENANT), ("stu2", "student", TENANT),
                ("stu3", "student", TENANT), ("other_teacher", "teacher", OTHER_TENANT),
            ]:
                user = await service.create_user(session, tenant, UserCreate(
                    username=username, password=PASSWORD, full_name=username.title(), role=role))
                users[username] = str(user.id)

            book = Book(tenant_id=UUID(TENANT), grade="Grade 11", subject="Physics", title="Physics Part 1",
                        source_document_id=uuid4(), status=BookStatus.READY)
            session.add(book)
            await session.flush()
            chapters = [BookChapter(book_id=book.id, source_document_id=book.source_document_id,
                                    chapter_number=i, name=name)
                        for i, name in enumerate(["Laws of Motion", "Work and Energy"], start=1)]
            session.add_all(chapters)
            await session.commit()
            return str(book.id), [str(c.id) for c in chapters]

    book_id, chapter_ids = asyncio.run(setup())

    async def override_get_db():
        async with session_factory() as session:
            yield session

    # The generation worker opens its own sessions and builds its own generator
    monkeypatch.setattr(app.db, "async_session_factory", session_factory)
    monkeypatch.setattr(mcq_module, "MCQGenerationService",
                        lambda: RealMCQGenerationService(llm=FakeLLM(), search=FakeSearch()))

    application = create_app()
    application.dependency_overrides[auth.get_db] = override_get_db
    application.dependency_overrides[exams.get_db] = override_get_db
    client = TestClient(application)

    tokens = {
        name: client.post("/api/v1/auth/login", json={"username": name, "password": PASSWORD}).json()["access_token"]
        for name in users
    }
    yield {"client": client, "users": users, "tokens": tokens, "book_id": book_id, "chapter_ids": chapter_ids}
    asyncio.run(engine.dispose())


def _h(env, name):
    return {"Authorization": f"Bearer {env['tokens'][name]}"}


def _create_body(env, teacher="teacher"):
    return {
        "title": "Unit Test 1",
        "grade": "Grade 11",
        "duration_minutes": 30,
        "total_questions": 10,
        "requested_by": {"user_id": env["users"][teacher], "name": "Teacher"},
        "subjects": [{
            "subject": "Physics",
            "difficulty": {"easy": 4, "medium": 4, "hard": 2},
            "chapters": [{"chapter_id": cid} for cid in env["chapter_ids"]],
        }],
    }


def _publish(env, exam_id, allowed=None, start_offset=-1):
    now = datetime.now(timezone.utc)
    return env["client"].post(f"/api/v1/exams/{exam_id}/publish", headers=_h(env, "teacher"), json={
        "start_at": (now + timedelta(minutes=start_offset)).isoformat(),
        "end_at": (now + timedelta(hours=1)).isoformat(),
        "allowed_student_ids": allowed,
        "requested_by": {"user_id": env["users"]["teacher"], "name": "Teacher"},
    })


def _paper(env, exam_id, student, as_student_id=None):
    return env["client"].post(f"/api/v1/exams/{exam_id}/paper", headers=_h(env, student), json={
        "student": {"student_id": as_student_id or env["users"][student], "name": student, "roll_number": "7"},
    })


def _create_ready_exam(env):
    response = env["client"].post("/api/v1/exams", headers=_h(env, "teacher"), json=_create_body(env))
    assert response.status_code == 201, response.text
    return response.json()["exam_id"]


def test_teacher_creates_exam_and_sees_answers(env):
    exam_id = _create_ready_exam(env)
    detail = env["client"].get(f"/api/v1/exams/{exam_id}", headers=_h(env, "teacher")).json()

    assert detail["status"] == "ready"
    assert detail["total_questions"] == 10
    assert detail["summary"]["by_difficulty"] == {"easy": 4, "medium": 4, "hard": 2}
    q = detail["questions"][0]
    assert len(q["options"]) == 4
    assert q["answer"]["text"] == next(o["text"] for o in q["options"] if o["key"] == q["answer"]["key"])

    listed = env["client"].get("/api/v1/exams", headers=_h(env, "teacher")).json()
    assert [e["exam_id"] for e in listed] == [exam_id]


def test_create_returns_questions_directly(env):
    response = env["client"].post("/api/v1/exams", headers=_h(env, "teacher"), json=_create_body(env))
    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "ready" and data["total_questions"] == 10
    q = data["questions"][0]
    assert len(q["options"]) == 4 and q["answer"]["key"] in "ABCD"


def test_create_in_background_returns_exam_id(env):
    response = env["client"].post("/api/v1/exams?background=true", headers=_h(env, "teacher"), json=_create_body(env))
    assert response.status_code == 202
    assert response.json()["status"] == "generating" and "questions" not in response.json()


def test_create_exam_validation(env):
    client = env["client"]
    body = _create_body(env)

    # body user id must be the logged-in teacher
    wrong = {**body, "requested_by": {"user_id": env["users"]["stu1"], "name": "x"}}
    assert client.post("/api/v1/exams", headers=_h(env, "teacher"), json=wrong).status_code == 403
    # students can't create exams
    as_student = {**body, "requested_by": {"user_id": env["users"]["stu1"], "name": "x"}}
    assert client.post("/api/v1/exams", headers=_h(env, "stu1"), json=as_student).status_code == 403
    # unknown chapter
    bad = _create_body(env)
    bad["subjects"][0]["chapters"] = [{"chapter_id": str(uuid4())}]
    response = client.post("/api/v1/exams", headers=_h(env, "teacher"), json=bad)
    assert response.status_code == 422 and "unknown chapter_id" in response.text
    # teacher of another tenant can't see the exam
    exam_id = _create_ready_exam(env)
    assert client.get(f"/api/v1/exams/{exam_id}", headers=_h(env, "other_teacher")).status_code == 404


def test_students_get_same_questions_in_different_order_without_answers(env):
    exam_id = _create_ready_exam(env)
    assert _paper(env, exam_id, "stu1").status_code == 409  # not published yet

    allowed = [env["users"]["stu1"], env["users"]["stu2"]]
    assert _publish(env, exam_id, allowed=allowed).status_code == 200

    p1 = _paper(env, exam_id, "stu1")
    assert p1.status_code == 200, p1.text
    p1 = p1.json()
    p2 = _paper(env, exam_id, "stu2").json()

    assert "answer" not in p1["questions"][0]
    assert p1["total_questions"] == 10
    assert p1["student"]["roll_number"] == "7"

    ids1 = [q["question_id"] for q in p1["questions"]]
    ids2 = [q["question_id"] for q in p2["questions"]]
    assert sorted(ids1) == sorted(ids2) and ids1 != ids2

    # Refresh returns the identical paper
    assert _paper(env, exam_id, "stu1").json() == p1

    # Every student's options still contain the teacher's answer text
    teacher = env["client"].get(f"/api/v1/exams/{exam_id}", headers=_h(env, "teacher")).json()
    answers = {q["question_id"]: q["answer"]["text"] for q in teacher["questions"]}
    for q in p1["questions"]:
        assert answers[q["question_id"]] in [o["text"] for o in q["options"]]


def test_student_access_rules(env):
    exam_id = _create_ready_exam(env)
    _publish(env, exam_id, allowed=[env["users"]["stu1"]])

    # pretending to be another student
    assert _paper(env, exam_id, "stu1", as_student_id=env["users"]["stu2"]).status_code == 403
    # not on the allowed list
    assert _paper(env, exam_id, "stu3").status_code == 403
    # teachers can't use the student endpoint
    response = env["client"].post(f"/api/v1/exams/{exam_id}/paper", headers=_h(env, "teacher"),
                                  json={"student": {"student_id": env["users"]["teacher"], "name": "t"}})
    assert response.status_code == 403
    # window has started, so it can't be changed any more
    assert _publish(env, exam_id).status_code == 409

    available = env["client"].get("/api/v1/exams/available", headers=_h(env, "stu1")).json()
    assert [e["exam_id"] for e in available] == [exam_id]
    assert env["client"].get("/api/v1/exams/available", headers=_h(env, "stu3")).json() == []


def test_paper_not_available_before_start(env):
    exam_id = _create_ready_exam(env)
    assert _publish(env, exam_id, start_offset=30).status_code == 200
    response = _paper(env, exam_id, "stu1")
    assert response.status_code == 403 and "starts at" in response.text


# ─── Default mode: token validity only, tenant + user details from the request ──

def test_token_only_mode_uses_request_details(env, monkeypatch):
    monkeypatch.setattr(settings, "exam_require_user_claims", False)
    client = env["client"]
    bare = {"Authorization": f"Bearer {create_access_token({'sub': 'admin'})}"}  # no role / tenant claims

    body = {**_create_body(env), "tenant_id": TENANT}
    response = client.post("/api/v1/exams", headers=bare, json=body)
    assert response.status_code == 201, response.text
    exam_id = response.json()["exam_id"]
    assert len(response.json()["questions"]) == 10  # questions come back in the create response

    detail = client.get(f"/api/v1/exams/{exam_id}", headers=bare, params={"tenant_id": TENANT}).json()
    assert detail["status"] == "ready" and "answer" in detail["questions"][0]

    listed = client.get("/api/v1/exams", headers=bare,
                        params={"tenant_id": TENANT, "user_id": env["users"]["teacher"]}).json()
    assert [e["exam_id"] for e in listed] == [exam_id]

    now = datetime.now(timezone.utc)
    response = client.post(f"/api/v1/exams/{exam_id}/publish", headers=bare, json={
        "tenant_id": TENANT,
        "start_at": (now - timedelta(minutes=1)).isoformat(),
        "end_at": (now + timedelta(hours=1)).isoformat(),
        "requested_by": {"user_id": env["users"]["teacher"], "name": "Teacher"},
    })
    assert response.status_code == 200, response.text

    paper = client.post(f"/api/v1/exams/{exam_id}/paper", headers=bare, json={
        "tenant_id": TENANT, "student": {"student_id": "any-student", "name": "Any"},
    })
    assert paper.status_code == 200, paper.text
    assert paper.json()["total_questions"] == 10 and "answer" not in paper.json()["questions"][0]

    available = client.get("/api/v1/exams/available", headers=bare,
                           params={"tenant_id": TENANT, "student_id": "any-student"}).json()
    assert [e["exam_id"] for e in available] == [exam_id]


def test_token_only_mode_still_rejects_bad_requests(env, monkeypatch):
    monkeypatch.setattr(settings, "exam_require_user_claims", False)
    client = env["client"]
    bare = {"Authorization": f"Bearer {create_access_token({'sub': 'admin'})}"}

    # missing / malformed tenant
    assert client.post("/api/v1/exams", headers=bare, json=_create_body(env)).status_code == 422
    assert client.post("/api/v1/exams", headers=bare,
                       json={**_create_body(env), "tenant_id": "demo-tenant-123"}).status_code == 422
    # wrong tenant → exam not found
    exam_id = client.post("/api/v1/exams", headers=bare, json={**_create_body(env), "tenant_id": TENANT}).json()["exam_id"]
    assert client.get(f"/api/v1/exams/{exam_id}", headers=bare,
                      params={"tenant_id": OTHER_TENANT}).status_code == 404
    # invalid or missing token
    assert client.get(f"/api/v1/exams/{exam_id}", params={"tenant_id": TENANT},
                      headers={"Authorization": "Bearer not-a-token"}).status_code == 401
    assert client.get(f"/api/v1/exams/{exam_id}", params={"tenant_id": TENANT}).status_code in (401, 403)
