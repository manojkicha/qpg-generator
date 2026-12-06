"""Unit tests for the exam planner (counts and difficulty allocation) and paper layout."""

from collections import Counter

import pytest
from pydantic import ValidationError

from app.schemas.exam import ExamCreate
from app.services.exam_planner import PlanError, ResolvedSubject, build_plan, interleave, spread
from app.services.exam_service import paper_layout

TEACHER = {"user_id": "t1", "name": "Teacher"}


def _subject(name, n_chapters, explicit=False):
    return ResolvedSubject(
        subject=name,
        book_id=f"book-{name}",
        source_document_id=f"doc-{name}",
        chapters=[(f"{name}-ch{i}", f"{name} Chapter {i}") for i in range(1, n_chapters + 1)],
        chapters_explicit=explicit,
    )


def _request(**body):
    return ExamCreate(title="Test", grade="Grade 11", requested_by=TEACHER, **body)


def _totals(buckets, key):
    totals = Counter()
    for b in buckets:
        totals[key(b)] += b.count
    return totals


def test_spread_fills_missing_counts_evenly():
    assert spread(10, [None, None, None], "x") == [4, 3, 3]
    assert spread(10, [6, None, None], "x") == [6, 2, 2]


def test_spread_rejects_bad_counts():
    with pytest.raises(PlanError):
        spread(10, [6, 6], "x")
    with pytest.raises(PlanError):
        spread(2, [None, None, None], "x")
    assert spread(2, [None, None, None], "x", allow_zero=True) == [1, 1, 0]


def test_interleave_is_proportional():
    seq = interleave({"easy": 2, "medium": 0, "hard": 4})
    assert Counter(seq) == {"easy": 2, "hard": 4}
    assert Counter(seq[:3]) == {"easy": 1, "hard": 2}


def test_chapter_wise_with_per_level_counts():
    request = _request(total_questions=30, subjects=[{
        "subject": "Physics",
        "chapters": [
            {"chapter_id": "Physics-ch1", "difficulty": {"easy": 5, "medium": 10, "hard": 5}},
            {"chapter_id": "Physics-ch2", "question_count": 10, "difficulty_level": "hard"},
        ],
    }])
    buckets = build_plan(request, [_subject("Physics", 2, explicit=True)], max_questions=200)

    assert sum(b.count for b in buckets) == 30
    assert _totals([b for b in buckets if b.chapter_id == "Physics-ch1"], lambda b: b.difficulty) == \
        {"easy": 5, "medium": 10, "hard": 5}
    assert _totals([b for b in buckets if b.chapter_id == "Physics-ch2"], lambda b: b.difficulty) == {"hard": 10}


def test_subject_wise_with_all_chapters_and_levels():
    request = _request(subjects=[
        {"subject": "Physics", "question_count": 20, "difficulty_level": "hard"},
        {"subject": "Chemistry", "question_count": 20, "difficulty_level": "easy"},
    ])
    buckets = build_plan(request, [_subject("Physics", 5), _subject("Chemistry", 3)], max_questions=200)

    assert _totals(buckets, lambda b: b.subject) == {"Physics": 20, "Chemistry": 20}
    assert {b.difficulty for b in buckets if b.subject == "Physics"} == {"hard"}
    assert {b.difficulty for b in buckets if b.subject == "Chemistry"} == {"easy"}
    # 20 over 5 chapters → 4 each
    assert set(_totals([b for b in buckets if b.subject == "Physics"], lambda b: b.chapter_id).values()) == {4}


def test_subject_difficulty_counts_are_spread_across_chapters():
    request = _request(total_questions=40, subjects=[{
        "subject": "Physics",
        "difficulty": {"easy": 10, "medium": 20, "hard": 10},
        "chapters": [
            {"chapter_id": "Physics-ch1", "question_count": 20, "difficulty": {"easy": 6, "medium": 10, "hard": 4}},
            {"chapter_id": "Physics-ch2", "question_count": 20},
        ],
    }])
    buckets = build_plan(request, [_subject("Physics", 2, explicit=True)], max_questions=200)

    assert _totals(buckets, lambda b: b.difficulty) == {"easy": 10, "medium": 20, "hard": 10}
    assert _totals([b for b in buckets if b.chapter_id == "Physics-ch2"], lambda b: b.difficulty) == \
        {"easy": 4, "medium": 10, "hard": 6}


def test_exam_level_difficulty_split_across_subjects():
    request = _request(difficulty={"easy": 10, "medium": 10, "hard": 10}, subjects=[
        {"subject": "Physics"}, {"subject": "Chemistry"}, {"subject": "Biology"},
    ])
    buckets = build_plan(
        request, [_subject("Physics", 2), _subject("Chemistry", 2), _subject("Biology", 2)], max_questions=200
    )
    assert _totals(buckets, lambda b: b.difficulty) == {"easy": 10, "medium": 10, "hard": 10}
    assert _totals(buckets, lambda b: b.subject) == {"Physics": 10, "Chemistry": 10, "Biology": 10}


def test_default_difficulty_is_medium_and_total_is_derived():
    request = _request(subjects=[{"subject": "Physics", "question_count": 6}])
    buckets = build_plan(request, [_subject("Physics", 2)], max_questions=200)
    assert {b.difficulty for b in buckets} == {"medium"}
    assert sum(b.count for b in buckets) == 6


def test_chapter_difficulty_exceeding_subject_counts_is_rejected():
    request = _request(total_questions=40, subjects=[{
        "subject": "Physics",
        "difficulty": {"easy": 10, "medium": 20, "hard": 10},
        "chapters": [
            {"chapter_id": "Physics-ch1", "question_count": 20, "difficulty_level": "hard"},
            {"chapter_id": "Physics-ch2", "question_count": 20},
        ],
    }])
    with pytest.raises(PlanError, match="hard"):
        build_plan(request, [_subject("Physics", 2, explicit=True)], max_questions=200)


def test_counts_that_dont_add_up_are_rejected():
    request = _request(total_questions=50, subjects=[
        {"subject": "Physics", "question_count": 20}, {"subject": "Chemistry", "question_count": 20},
    ])
    with pytest.raises(PlanError, match="expected 50"):
        build_plan(request, [_subject("Physics", 2), _subject("Chemistry", 2)], max_questions=200)


def test_total_over_limit_is_rejected():
    request = _request(total_questions=500, subjects=[{"subject": "Physics"}])
    with pytest.raises(PlanError, match="at most 200"):
        build_plan(request, [_subject("Physics", 2)], max_questions=200)


def test_fewer_questions_than_chapters_skips_some_chapters():
    request = _request(total_questions=3, subjects=[{"subject": "Physics"}])
    buckets = build_plan(request, [_subject("Physics", 5)], max_questions=200)
    assert sum(b.count for b in buckets) == 3
    assert len({b.chapter_id for b in buckets}) == 3


def test_schema_rejects_conflicting_difficulty():
    with pytest.raises(ValidationError):
        _request(subjects=[{"subject": "Physics", "difficulty_level": "easy", "difficulty": {"easy": 5}}])
    with pytest.raises(ValidationError):
        _request(subjects=[{"subject": "Physics", "question_count": 10, "difficulty": {"easy": 5}}])
    with pytest.raises(ValidationError):
        _request(subjects=[{"subject": "Physics", "chapters": [{"chapter_id": "a"}, {"chapter_id": "a"}]}])


def test_paper_layout_is_deterministic_per_student():
    seqs = list(range(1, 21))
    a1 = paper_layout("exam-1", "student-a", seqs)
    a2 = paper_layout("exam-1", "student-a", seqs)
    b = paper_layout("exam-1", "student-b", seqs)

    assert a1 == a2
    assert a1[1] != b[1]
    assert sorted(a1[1]) == seqs  # same question set, different order
    assert all(sorted(order) == [0, 1, 2, 3] for order in a1[2].values())
