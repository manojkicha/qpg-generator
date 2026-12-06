"""Integration test: chapters are synced from the vector store and listed for a book."""

import asyncio
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.services.search_service as search_module
from app.api import create_app
from app.api.v1 import catalog
from app.models.base import Base
from app.models.book import Book, BookStatus
from app.models.book_chapter import BookChapter  # noqa: F401  (registers the table)
from app.services.vector_store.base import VectorRecord
from app.services.vector_store.local_store import LocalVectorStore


def test_chapters_are_synced_from_indexed_chunks(tmp_path, monkeypatch):
    tenant_id = str(uuid4())
    doc_id = str(uuid4())
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'catalog.db'}")
    session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with session_factory() as session:
            book = Book(tenant_id=UUID(tenant_id), grade="Grade 11", subject="Physics", title="Physics",
                        source_document_id=UUID(doc_id), status=BookStatus.READY)
            session.add(book)
            await session.commit()
            return str(book.id)

    book_id = asyncio.run(setup())

    # Chunks as ingestion would have indexed them (reading order, chapter repeated)
    LocalVectorStore._chunks_by_document[doc_id] = [
        VectorRecord(id=f"c{i}", content="...", embedding=[0.0], source_document_id=doc_id, chapter=chapter)
        for i, chapter in enumerate(["Units", "Units", "Motion", None, "Motion", "Energy"])
    ]
    monkeypatch.setattr(search_module, "get_vector_store", LocalVectorStore)

    async def override_get_db():
        async with session_factory() as session:
            yield session

    application = create_app()
    application.dependency_overrides[catalog.get_db] = override_get_db
    client = TestClient(application)

    try:
        url = f"/api/v1/catalog/books/{book_id}/chapters"
        response = client.get(url, params={"tenant_id": tenant_id})
        assert response.status_code == 200, response.text
        chapters = response.json()
        assert [(c["chapter_number"], c["name"]) for c in chapters] == [(1, "Units"), (2, "Motion"), (3, "Energy")]

        # Second call returns the stored rows with the same ids
        assert client.get(url, params={"tenant_id": tenant_id}).json() == chapters

        # Another tenant can't see the book
        assert client.get(url, params={"tenant_id": str(uuid4())}).status_code == 404
    finally:
        LocalVectorStore._chunks_by_document.pop(doc_id, None)
        asyncio.run(engine.dispose())
