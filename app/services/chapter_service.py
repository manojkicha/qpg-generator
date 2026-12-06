"""Chapter Service — keeps book_chapters in sync with the book's indexed chunks.

Preferred source is the book's CONTENTS page (see toc_service): chapters are
taken from it and every chunk is re-tagged with its real chapter. Without a
contents page, the chapter labels set during ingestion are used as-is.

Chapters are recorded right after ingestion. Books ingested before this table
existed are handled the first time their chapters are requested.
"""

import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.book import Book, BookStatus
from app.models.book_chapter import BookChapter
from app.schemas.book import ChapterResponse

logger = logging.getLogger(__name__)


@dataclass
class TocRebuildResult:
    """Outcome of rebuilding a book's chapters from its contents page."""
    found_toc: bool
    applied: bool = False
    chapters: List[dict] = field(default_factory=list)  # {number, name, page, chunks}
    front_matter_chunks: int = 0
    warnings: List[str] = field(default_factory=list)


class ChapterService:
    """Service for listing and syncing a book's chapters."""

    @staticmethod
    def to_response(chapter: BookChapter) -> ChapterResponse:
        return ChapterResponse(
            chapter_id=str(chapter.id),
            book_id=str(chapter.book_id),
            chapter_number=chapter.chapter_number,
            name=chapter.name,
        )

    async def get_ready_book(
        self, session: AsyncSession, tenant_id: str, book_id: str
    ) -> Optional[Book]:
        """A READY book belonging to the tenant, or None."""
        try:
            book = await session.get(Book, UUID(book_id))
            t_id = UUID(tenant_id)
        except ValueError:
            return None
        if not book or book.tenant_id != t_id or book.status != BookStatus.READY:
            return None
        return book

    async def sync_chapters(self, session: AsyncSession, book: Book) -> List[BookChapter]:
        """Add any chapters found in the vector store that aren't recorded yet."""
        from app.services.search_service import SearchService

        search = SearchService()
        try:
            names = await search.list_chapters(str(book.source_document_id))
        finally:
            await search.close()

        existing = await self._chapters(session, book.id)
        known = {c.name for c in existing}
        next_number = max((c.chapter_number for c in existing), default=0) + 1

        added = 0
        for name in names:
            if name in known:
                continue
            session.add(BookChapter(
                book_id=book.id,
                source_document_id=book.source_document_id,
                chapter_number=next_number,
                name=name,
            ))
            next_number += 1
            added += 1

        if added:
            await session.commit()
            logger.info("Recorded %d chapters for book %s", added, book.id)
        return await self._chapters(session, book.id)

    async def rebuild_from_toc(
        self, session: AsyncSession, book: Book, apply: bool = True
    ) -> TocRebuildResult:
        """Take chapters from the book's contents page and re-tag its chunks.

        With apply=False nothing is changed (dry run). With apply=True the
        chunks' chapter labels are overwritten and the book's recorded chapters
        are replaced by the contents-page chapters.
        """
        from app.services.search_service import SearchService
        from app.services.toc_service import assign_chapters, find_toc

        document_id = str(book.source_document_id)
        search = SearchService()
        try:
            chunks = await search.get_document_chunks(document_id)
            toc = find_toc(chunks)
            if not toc:
                return TocRebuildResult(found_toc=False)

            mapping, warnings = assign_chapters(chunks, toc)
            counts: Dict[Optional[str], int] = Counter(mapping.values())
            result = TocRebuildResult(
                found_toc=True,
                chapters=[
                    {"number": e.number, "name": e.title, "page": e.page, "chunks": counts.get(e.title, 0)}
                    for e in toc
                ],
                front_matter_chunks=counts.get(None, 0),
                warnings=warnings + [
                    f"Chapter {e.number} '{e.title}' has no chunks" for e in toc if not counts.get(e.title)
                ],
            )
            if not apply:
                return result

            await search.set_chunk_chapters(document_id, mapping)
        finally:
            await search.close()

        await session.execute(delete(BookChapter).where(BookChapter.book_id == book.id))
        for entry in toc:
            session.add(BookChapter(
                book_id=book.id,
                source_document_id=book.source_document_id,
                chapter_number=entry.number,
                name=entry.title,
            ))
        await session.commit()
        result.applied = True
        logger.info("Rebuilt %d chapters for book %s from its contents page", len(toc), book.id)
        return result

    async def ensure_chapters(self, session: AsyncSession, book: Book) -> List[BookChapter]:
        """Record chapters from the contents page if possible, otherwise from chunk labels."""
        try:
            result = await self.rebuild_from_toc(session, book, apply=True)
            if result.applied:
                for warning in result.warnings:
                    logger.warning("Book %s: %s", book.id, warning)
                return await self._chapters(session, book.id)
        except NotImplementedError:
            pass  # this vector store can't re-tag chunks
        return await self.sync_chapters(session, book)

    async def list_chapters(self, session: AsyncSession, book: Book) -> List[BookChapter]:
        """Recorded chapters for a book, recording them first if none are recorded."""
        chapters = await self._chapters(session, book.id)
        if not chapters:
            chapters = await self.ensure_chapters(session, book)
        return chapters

    async def _chapters(self, session: AsyncSession, book_id: UUID) -> List[BookChapter]:
        result = await session.execute(
            select(BookChapter)
            .where(BookChapter.book_id == book_id)
            .order_by(BookChapter.chapter_number)
        )
        return list(result.scalars().all())
