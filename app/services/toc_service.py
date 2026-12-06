"""Table-of-contents chapter detection.

Heading detection during ingestion is unreliable for workbooks (numbered
exercise lines look like headings). Most books, though, have a CONTENTS page
listing every chapter. This module:

1. parses that list (number, title, page) from the book's first chunks, and
2. finds where each chapter starts in the book's chunks (reading order), so
   every chunk can be tagged with its real chapter.
"""

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

_TOC_HEADER = re.compile(r"^(table of )?contents$", re.IGNORECASE)
_INT = re.compile(r"^\d{1,3}$")
_INTRO_MARKERS = ("i will learn about", "learning objectives", "in this chapter", "we will learn")
_TOC_SEARCH_CHUNKS = 15  # the contents page is near the start of the book


@dataclass
class TocEntry:
    number: int
    title: str
    page: Optional[int]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().rstrip(".:").strip()).lower()


def parse_toc(text: str) -> List[TocEntry]:
    """Parse "N / Title / Page" entries following a CONTENTS heading.

    Handles one value per line (OCR output) and "N Title .... Page" on one line.
    Returns [] if no contents list with at least 2 chapters is found.
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    start = next((i for i, line in enumerate(lines) if _TOC_HEADER.match(line)), None)
    if start is None:
        return []

    entries: List[TocEntry] = []
    i = start + 1
    # Skip column headers ("S. No", "Topic", "Page No." ...) up to the first "1"
    while i < len(lines) and lines[i] != "1" and not re.match(r"^1[\s.)]", lines[i]):
        i += 1
        if i - start > 10:
            return []

    expected = 1
    while i < len(lines):
        line = lines[i]
        one_line = re.match(rf"^{expected}[\s.)]+(.+?)[\s.]+(\d{{1,3}})$", line)
        if one_line:
            entries.append(TocEntry(expected, one_line.group(1).strip().rstrip("."), int(one_line.group(2))))
            i += 1
        elif line == str(expected) and i + 1 < len(lines) and not _INT.match(lines[i + 1]):
            title_parts, j = [], i + 1
            while j < len(lines) and not _INT.match(lines[j]) and len(title_parts) < 3:
                title_parts.append(lines[j])
                j += 1
            page = int(lines[j]) if j < len(lines) and _INT.match(lines[j]) else None
            if page is None:
                break
            entries.append(TocEntry(expected, " ".join(title_parts).strip().rstrip("."), page))
            i = j + 1
        else:
            break
        # A repeated "1" means we've reached chapter 1 itself, not the next entry
        expected += 1

    return entries if len(entries) >= 2 else []


def find_toc(chunks: List[Tuple[str, str]]) -> List[TocEntry]:
    """Parse the contents list from the first chunks of a book (chunk_id, content) in reading order."""
    return parse_toc("\n".join(content for _, content in chunks[:_TOC_SEARCH_CHUNKS]))


def assign_chapters(
    chunks: List[Tuple[str, str]], toc: List[TocEntry]
) -> Tuple[Dict[str, Optional[str]], List[str]]:
    """Map every chunk_id to its chapter title (None for front matter).

    Each chapter's start is the first line equal to its title — preferring one
    followed by an intro marker like "I will learn about" — after the previous
    chapter's start. A chunk spanning a boundary goes to the chapter holding
    most of its lines. Returns (mapping, warnings).
    """
    lines: List[Tuple[int, str]] = []  # (chunk index, normalised line)
    for idx, (_, content) in enumerate(chunks):
        lines.extend((idx, _norm(line)) for line in content.splitlines() if line.strip())

    # Start searching after the contents list itself
    pos = 0
    header = next((k for k, (_, text) in enumerate(lines) if _TOC_HEADER.match(text)), None)
    if header is not None:
        last_title = _norm(toc[-1].title)
        pos = next((k for k in range(header, len(lines)) if lines[k][1] == last_title), header) + 1

    starts: List[Tuple[int, str]] = []  # (line position, title)
    warnings: List[str] = []
    def title_end(k: int, title: str) -> Optional[int]:
        """Index of the last line if the title starts at line k (titles may wrap over 3 lines)."""
        joined = ""
        for m in range(k, min(k + 3, len(lines))):
            joined = f"{joined} {lines[m][1]}".strip()
            if joined == title:
                return m
            if not title.startswith(joined):
                return None
        return None

    for entry in toc:
        title = _norm(entry.title)
        candidates = [(k, end) for k in range(pos, len(lines)) if (end := title_end(k, title)) is not None]
        with_intro = [
            (k, end) for k, end in candidates
            if any(m in text for _, text in lines[end + 1:end + 4] for m in _INTRO_MARKERS)
        ]
        found = (with_intro or candidates or [(None, None)])[0][0]
        if found is None:
            warnings.append(f"Chapter {entry.number} '{entry.title}' not found in the text")
            continue
        # The chapter number usually sits on the line just above the title
        if found > 0 and lines[found - 1][1] == str(entry.number):
            found -= 1
        starts.append((found, entry.title))
        pos = found + 1

    # Chapter of every line, then majority chapter per chunk
    votes: Dict[int, Dict[Optional[str], int]] = {}
    current: Optional[str] = None
    next_start = 0
    for k, (chunk_idx, _) in enumerate(lines):
        while next_start < len(starts) and starts[next_start][0] <= k:
            current = starts[next_start][1]
            next_start += 1
        chunk_votes = votes.setdefault(chunk_idx, {})
        chunk_votes[current] = chunk_votes.get(current, 0) + 1

    mapping: Dict[str, Optional[str]] = {}
    for idx, (chunk_id, _) in enumerate(chunks):
        chunk_votes = votes.get(idx)
        mapping[chunk_id] = max(chunk_votes, key=chunk_votes.get) if chunk_votes else None
    return mapping, warnings
