"""Rebuild a book's chapters from its CONTENTS page and re-tag its chunks.

Dry run by default: prints the chapters found and how many chunks each gets.
With --apply, the chunks' chapter labels in the vector store are overwritten
and the book's chapters (and chapter ids) are replaced.

Usage (from qpg-generator/):
    python scripts/rebuild_chapters_from_toc.py --book-id <uuid>            # dry run
    python scripts/rebuild_chapters_from_toc.py --book-id <uuid> --apply
    python scripts/rebuild_chapters_from_toc.py --all [--apply]             # every READY book
"""

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db import async_session_factory, close_db  # noqa: E402
from app.models.book import Book, BookStatus  # noqa: E402
from app.services.chapter_service import ChapterService  # noqa: E402


async def run(book_id: str | None, all_books: bool, apply: bool) -> None:
    chapter_service = ChapterService()
    async with async_session_factory() as session:
        if all_books:
            result = await session.execute(select(Book).where(Book.status == BookStatus.READY))
            books = list(result.scalars().all())
        else:
            book = await session.get(Book, UUID(book_id))
            if not book:
                sys.exit(f"Book {book_id} not found")
            books = [book]

        for book in books:
            print(f"\n=== {book.title} ({book.subject}, grade {book.grade}) book_id={book.id}")
            result = await chapter_service.rebuild_from_toc(session, book, apply=apply)
            if not result.found_toc:
                print("  No contents page found; chapters left unchanged.")
                continue
            print(f"  {'#':>3}  {'chapter':<36}{'page':>5}{'chunks':>8}")
            for c in result.chapters:
                print(f"  {c['number']:>3}  {c['name']:<36}{c['page'] or '':>5}{c['chunks']:>8}")
            print(f"  front matter chunks: {result.front_matter_chunks}")
            for warning in result.warnings:
                print(f"  WARNING: {warning}")
            print("  Applied." if result.applied else "  Dry run: nothing changed (use --apply).")

    await close_db()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--book-id")
    target.add_argument("--all", action="store_true", help="Every READY book")
    parser.add_argument("--apply", action="store_true", help="Write the changes")
    args = parser.parse_args()
    asyncio.run(run(args.book_id, args.all, args.apply))


if __name__ == "__main__":
    main()
