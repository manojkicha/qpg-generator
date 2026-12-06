"""Integration test: book ingestion status endpoints (GET /books, GET /books/{id})."""

import asyncio
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import create_app
from app.api.v1 import books as books_module
from app.models.base import Base
from app.models.book import Book, BookStatus
from app.services.vector_store.base import VectorRecord
from app.services.vector_store.local_store import LocalVectorStore


def test_book_status_endpoints(tmp_path, monkeypatch):
    tenant_id = str(uuid4())
    ready_doc, failed_doc = str(uuid4()), str(uuid4())
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'books.db'}")
    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with session_factory() as session:
            ready = Book(tenant_id=UUID(tenant_id), grade="1", subject="EVS", title="EVS",
                         source_document_id=UUID(ready_doc), status=BookStatus.READY)
            failed = Book(tenant_id=UUID(tenant_id), grade="1", subject="Maths", title="Maths",
                          source_document_id=UUID(failed_doc), status=BookStatus.FAILED,
                          error_message="download failed")
            session.add_all([ready, failed])
            await session.commit()
            return str(ready.id), str(failed.id)

    ready_id, failed_id = asyncio.run(setup())

    LocalVectorStore._chunks_by_document[ready_doc] = [
        VectorRecord(id=f"c{i}", content="...", embedding=[0.0], source_document_id=ready_doc)
        for i in range(3)
    ]
    monkeypatch.setattr(books_module, "get_vector_store", LocalVectorStore)

    async def override_get_db():
        async with session_factory() as session:
            yield session

    application = create_app()
    application.dependency_overrides[books_module.get_db] = override_get_db
    client = TestClient(application)

    try:
        # One book, ready, with its chunk count
        r = client.get(f"/api/v1/books/{ready_id}", params={"tenant_id": tenant_id})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "ready"
        assert body["chunk_count"] == 3
        assert body["source_document_id"] == ready_doc

        # A failed book exposes its error message
        body = client.get(f"/api/v1/books/{failed_id}", params={"tenant_id": tenant_id}).json()
        assert body["status"] == "failed"
        assert body["error_message"] == "download failed"
        assert body["chunk_count"] == 0

        # List all, and filter by status
        all_books = client.get("/api/v1/books", params={"tenant_id": tenant_id}).json()
        assert {b["book_id"] for b in all_books} == {ready_id, failed_id}
        failed_only = client.get("/api/v1/books", params={"tenant_id": tenant_id, "status": "failed"}).json()
        assert [b["book_id"] for b in failed_only] == [failed_id]

        # Another tenant, an unknown id and a malformed id are all 404
        assert client.get(f"/api/v1/books/{ready_id}", params={"tenant_id": str(uuid4())}).status_code == 404
        assert client.get(f"/api/v1/books/{uuid4()}", params={"tenant_id": tenant_id}).status_code == 404
        assert client.get("/api/v1/books/not-a-uuid", params={"tenant_id": tenant_id}).status_code == 404
    finally:
        LocalVectorStore._chunks_by_document.pop(ready_doc, None)
        asyncio.run(engine.dispose())
