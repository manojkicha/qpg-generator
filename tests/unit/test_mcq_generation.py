"""Unit tests for MCQ validation, parsing and generation with a fake LLM."""

import asyncio
import json
import re
from types import SimpleNamespace

from app.services.exam_planner import Bucket
from app.services.mcq_generation_service import MCQGenerationService, parse_llm_json, validate_mcq


def test_validate_accepts_good_question():
    parsed, reason = validate_mcq({"question": "2+3?", "options": ["4", "5", "6", "7"], "answer": "5"})
    assert reason is None
    assert parsed == ("2+3?", ["4", "5", "6", "7"], 1)


def test_validate_strips_labels_only_when_all_options_are_labelled():
    parsed, _ = validate_mcq({"question": "q", "options": ["A) 2", "B) 5", "C) 10", "D) 20"], "answer": "B) 5"})
    assert parsed[1] == ["2", "5", "10", "20"] and parsed[2] == 1

    parsed, _ = validate_mcq({"question": "q", "options": ["a - b", "a + b", "ab", "b"], "answer": "a - b"})
    assert parsed[1][0] == "a - b" and parsed[2] == 0


def test_validate_rejects_bad_questions():
    base = {"question": "q", "options": ["w", "x", "y", "z"], "answer": "x"}
    assert validate_mcq({**base, "options": ["w", "x", "y"]})[1] == "not_4_options"
    assert validate_mcq({**base, "options": ["w", "x", "x", "z"]})[1] == "duplicate_options"
    assert validate_mcq({**base, "answer": "nope"})[1] == "answer_not_in_options"
    assert validate_mcq({**base, "question": " "})[1] == "missing_question"
    assert validate_mcq("text")[1] == "not_an_object"


def test_parse_llm_json_handles_fences_and_shapes():
    assert parse_llm_json('```json\n{"questions": [{"a": 1}]}\n```') == [{"a": 1}]
    assert parse_llm_json('[{"a": 1}]') == [{"a": 1}]
    assert parse_llm_json('{"question": "q", "options": []}') == [{"question": "q", "options": []}]
    # several JSON values back to back
    assert parse_llm_json('{"questions": [{"options": [1]}]}\n{"questions": [{"options": [2]}]}') == \
        [{"options": [1]}, {"options": [2]}]
    assert parse_llm_json('{"question": "a", "options": []}{"question": "b", "options": []}') == \
        [{"question": "a", "options": []}, {"question": "b", "options": []}]


class FakeLLM:
    """Returns the number of questions asked for; can inject bad/duplicate ones."""

    def __init__(self, bad_first=0, duplicate_first=0):
        self.calls = 0
        self.counter = 0
        self.bad_first = bad_first
        self.duplicate_first = duplicate_first

    async def ainvoke(self, messages):
        self.calls += 1
        count = int(re.search(r"Write exactly (\d+)", messages[1].content).group(1))
        questions = []
        for _ in range(count):
            if self.bad_first > 0:
                self.bad_first -= 1
                questions.append({"question": "bad", "options": ["a", "b"], "answer": "a"})
                continue
            if self.duplicate_first > 0:
                self.duplicate_first -= 1
                questions.append({"question": "Same question?", "options": ["a", "b", "c", "d"], "answer": "a"})
                continue
            self.counter += 1
            questions.append({
                "question": f"Question number {self.counter}?",
                "options": [f"opt{self.counter}-{k}" for k in range(4)],
                "answer": f"opt{self.counter}-2",
            })
        return SimpleNamespace(content=json.dumps({"questions": questions}))


class FakeSearch:
    def __init__(self):
        self.filters = []

    async def hybrid_search(self, query, document_id, top_k=5, filter_chapter=None):
        self.filters.append(filter_chapter)
        return [SimpleNamespace(content=f"Context for {filter_chapter}")]


def _bucket(chapter, difficulty, count):
    return Bucket("Physics", "book-1", "doc-1", f"id-{chapter}", chapter, difficulty, count)


def test_generate_fills_every_bucket_in_plan_order():
    buckets = [_bucket("Motion", "easy", 7), _bucket("Motion", "hard", 3), _bucket("Energy", "medium", 4)]
    search = FakeSearch()
    service = MCQGenerationService(llm=FakeLLM(), search=search)

    result = asyncio.run(service.generate(buckets, "Grade 11"))

    assert result.summary["requested"] == 14
    assert result.summary["generated"] == 14
    assert result.summary["by_difficulty"] == {"easy": 7, "hard": 3, "medium": 4}
    assert [q.bucket.chapter_name for q in result.questions] == ["Motion"] * 10 + ["Energy"] * 4
    assert sorted(search.filters) == ["Energy", "Motion"]  # one retrieval per chapter
    for q in result.questions:  # answer still points at the right option after shuffling
        assert q.options[q.answer_index].endswith("-2")


def test_generate_retries_invalid_and_duplicate_questions():
    service = MCQGenerationService(llm=FakeLLM(bad_first=2, duplicate_first=2), search=FakeSearch())
    result = asyncio.run(service.generate([_bucket("Motion", "easy", 5)], "Grade 11"))

    assert result.summary["generated"] == 5
    flags = " ".join(result.summary["flags"])
    assert "2 invalid" in flags and "1 duplicate" in flags


def test_generate_reports_shortfall_when_llm_keeps_failing():
    service = MCQGenerationService(llm=FakeLLM(bad_first=10_000), search=FakeSearch())
    result = asyncio.run(service.generate([_bucket("Motion", "easy", 3)], "Grade 11"))

    assert result.summary["generated"] == 0
    assert any("generated 0 of 3" in f for f in result.summary["flags"])
