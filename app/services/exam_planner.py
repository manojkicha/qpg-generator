"""Exam Planner — turns an exam request into exact generation buckets.

A bucket is (subject, book, chapter, difficulty, count). Planning is plain code,
not the LLM, so the requested counts are always met exactly.

Count rules (exam → subjects → chapters):
- Items without question_count share what's left of the parent's count evenly
  (earlier items get the remainder).
- When chapters are listed explicitly, each must get at least one question.
  When they're omitted, all chapters of the book share the count and some may get 0.

Difficulty rules:
- `difficulty` (per-level counts) on a parent is binding: its children's
  questions must add up to exactly those counts. Children with their own
  difficulty use part of it; the rest is spread across the other children so
  each gets a balanced mix.
- `difficulty_level` on a parent is a default for children that don't set their own.
- Nothing set anywhere → "medium".
"""

from collections import Counter
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from app.schemas.exam import DifficultySplit, ExamCreate

LEVELS = ("easy", "medium", "hard")
DEFAULT_LEVEL = "medium"


class PlanError(ValueError):
    """The request can't be turned into a plan (bad counts, unknown chapters, ...)."""


@dataclass
class ResolvedSubject:
    """A request subject with its book and chapters looked up from the DB."""
    subject: str
    book_id: str
    source_document_id: str
    chapters: List[Tuple[str, str]]  # (chapter_id, chapter_name) in book order
    chapters_explicit: bool  # True when the request listed the chapters


@dataclass
class Bucket:
    subject: str
    book_id: str
    source_document_id: str
    chapter_id: str
    chapter_name: str
    difficulty: str
    count: int

    def to_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class _Difficulty:
    counts: Dict[str, int]
    binding: bool  # children must add up to these counts
    default_level: str = DEFAULT_LEVEL


def spread(total: int, fixed: List[Optional[int]], label: str, allow_zero: bool = False) -> List[int]:
    """Fill the None entries so the list adds up to `total`."""
    known = sum(f for f in fixed if f is not None)
    free = [i for i, f in enumerate(fixed) if f is None]
    remaining = total - known

    if remaining < 0:
        raise PlanError(f"{label}: counts add up to {known}, more than the {total} available")
    if not free:
        if remaining != 0:
            raise PlanError(f"{label}: counts add up to {known}, expected {total}")
        return list(fixed)

    if not allow_zero and remaining < len(free):
        raise PlanError(
            f"{label}: only {remaining} question(s) left for {len(free)} item(s) without a count"
        )

    base, extra = divmod(remaining, len(free))
    result = list(fixed)
    for k, i in enumerate(free):
        result[i] = base + (1 if k < extra else 0)
    return result


def interleave(pool: Dict[str, int]) -> List[str]:
    """Evenly interleave difficulty labels, e.g. {easy: 2, hard: 4} → h e h h e h.

    Slicing the result gives each child a mix proportional to the pool.
    """
    items = []
    for level in LEVELS:
        n = pool.get(level, 0)
        items.extend(((k + 0.5) / n, LEVELS.index(level), level) for k in range(n))
    return [level for _, _, level in sorted(items)]


def _own(count: int, split: Optional[DifficultySplit], level: Optional[str], inherited_default: str) -> Optional[_Difficulty]:
    if split:
        return _Difficulty(split.as_dict(), binding=True, default_level=inherited_default)
    if level:
        return _Difficulty({level: count}, binding=False, default_level=level)
    return None


def allocate(
    parent: _Difficulty,
    children: List[Tuple[int, Optional[DifficultySplit], Optional[str]]],
    label: str,
) -> List[_Difficulty]:
    """Resolve each child's difficulty counts from its own setting and the parent's."""
    resolved: List[Optional[_Difficulty]] = [
        _own(count, split, level, parent.default_level) for count, split, level in children
    ]

    rest = [i for i, r in enumerate(resolved) if r is None]
    if not parent.binding:
        for i in rest:
            resolved[i] = _Difficulty({parent.default_level: children[i][0]}, binding=False,
                                      default_level=parent.default_level)
        return resolved

    used = Counter()
    for r in resolved:
        if r is not None:
            used.update(r.counts)
    pool = {level: parent.counts.get(level, 0) - used.get(level, 0) for level in LEVELS}
    over = [level for level, n in pool.items() if n < 0]
    if over:
        raise PlanError(
            f"{label}: items ask for more '{over[0]}' questions than the {parent.counts.get(over[0], 0)} specified"
        )

    sequence = interleave(pool)
    if len(sequence) != sum(children[i][0] for i in rest):
        raise PlanError(f"{label}: per-item difficulty doesn't add up to the specified difficulty counts")

    pos = 0
    for i in rest:
        count = children[i][0]
        resolved[i] = _Difficulty(dict(Counter(sequence[pos:pos + count])), binding=True,
                                  default_level=parent.default_level)
        pos += count
    return resolved


def build_plan(request: ExamCreate, subjects: List[ResolvedSubject], max_questions: int) -> List[Bucket]:
    """Turn a validated request and its resolved books/chapters into buckets."""
    # ── Exam total
    subject_counts_given = [s.question_count for s in request.subjects]
    total = request.total_questions
    if total is None:
        if any(c is None for c in subject_counts_given):
            raise PlanError("total_questions is required unless every subject has a question_count")
        total = sum(subject_counts_given)
    if total > max_questions:
        raise PlanError(f"An exam can have at most {max_questions} questions (requested {total})")

    exam_diff = _own(total, request.difficulty, request.difficulty_level, DEFAULT_LEVEL) or \
        _Difficulty({DEFAULT_LEVEL: total}, binding=False)

    # ── Subjects
    subject_counts = spread(total, subject_counts_given, "Subjects")
    subject_diffs = allocate(
        exam_diff,
        [(c, s.difficulty, s.difficulty_level) for c, s in zip(subject_counts, request.subjects)],
        "Subjects",
    )

    buckets: List[Bucket] = []
    for subject_req, resolved, subject_count, subject_diff in zip(
        request.subjects, subjects, subject_counts, subject_diffs
    ):
        label = f"Subject '{subject_req.subject}'"
        if not resolved.chapters:
            raise PlanError(f"{label}: the book has no chapters to generate questions from")

        # ── Chapters
        if resolved.chapters_explicit:
            chapter_reqs = subject_req.chapters
            chapter_counts = spread(subject_count, [c.question_count for c in chapter_reqs], f"{label} chapters")
            chapter_specs = [(n, c.difficulty, c.difficulty_level) for n, c in zip(chapter_counts, chapter_reqs)]
        else:
            chapter_counts = spread(subject_count, [None] * len(resolved.chapters), f"{label} chapters",
                                    allow_zero=True)
            chapter_specs = [(n, None, None) for n in chapter_counts]

        chapter_diffs = allocate(subject_diff, chapter_specs, f"{label} chapters")

        for (chapter_id, chapter_name), chapter_diff in zip(resolved.chapters, chapter_diffs):
            for level in LEVELS:
                count = chapter_diff.counts.get(level, 0)
                if count > 0:
                    buckets.append(Bucket(
                        subject=subject_req.subject,
                        book_id=resolved.book_id,
                        source_document_id=resolved.source_document_id,
                        chapter_id=chapter_id,
                        chapter_name=chapter_name,
                        difficulty=level,
                        count=count,
                    ))

    planned = sum(b.count for b in buckets)
    if planned != total:  # guard: the rules above should make this impossible
        raise PlanError(f"Planned {planned} questions but {total} were requested")
    return buckets
