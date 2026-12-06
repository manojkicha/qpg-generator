"""MCQ Generation Service — generates exam questions bucket by bucket.

For each chapter: retrieve that chapter's chunks once, then for each
difficulty ask the LLM for small batches of MCQs, validate every question in
code, drop duplicates across the whole exam, and retry to fill shortfalls.
Chapters run concurrently; LLM calls are capped per process.
"""

import asyncio
import json
import logging
import random
import re
import weakref
from dataclasses import dataclass, field
from math import ceil
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from langchain_core.messages import HumanMessage, SystemMessage

from app.agents.prompts import MCQ_SYSTEM_PROMPT, build_mcq_prompt
from app.core.config import settings
from app.services.exam_planner import Bucket

logger = logging.getLogger(__name__)

MAX_CONTEXT_CHARS = 12000
MAX_AVOID = 30  # previous questions passed back to the LLM per chapter

_OPTION_PREFIX = re.compile(r"^\s*(?:\(?[A-Da-d1-4]\s*[\).:\-]|\([A-Da-d1-4]\))\s+")

# One semaphore per event loop (a semaphore can't be shared across loops)
_llm_semaphores: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()


def _get_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    semaphore = _llm_semaphores.get(loop)
    if semaphore is None:
        semaphore = _llm_semaphores[loop] = asyncio.Semaphore(settings.mcq_llm_concurrency)
    return semaphore


@dataclass
class GeneratedMCQ:
    bucket: Bucket
    question_text: str
    options: List[str]
    answer_index: int


@dataclass
class GenerationResult:
    questions: List[GeneratedMCQ]
    summary: dict


@dataclass
class _Stats:
    invalid: Dict[str, int] = field(default_factory=dict)
    duplicates: int = 0
    failed_calls: int = 0
    shortfalls: List[str] = field(default_factory=list)


def _strip_labels(options: List[str]) -> List[str]:
    """Remove "A)", "(b)", "1." style labels — only when all four options carry
    them in order, so real option text like "a - b" is left alone."""
    matches = [_OPTION_PREFIX.match(o) for o in options]
    if all(matches):
        labels = [re.sub(r"[^a-z0-9]", "", m.group(0).lower()) for m in matches]
        if labels in (list("abcd"), list("1234")):
            return [o[m.end():].strip() for o, m in zip(options, matches)]
    return [o.strip() for o in options]


def normalize_text(text: str) -> str:
    """Lower-case and strip punctuation/whitespace, for duplicate detection."""
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def validate_mcq(raw: Any) -> Tuple[Optional[Tuple[str, List[str], int]], Optional[str]]:
    """Check one LLM question. Returns ((question, options, answer_index), None) or (None, reason)."""
    if not isinstance(raw, dict):
        return None, "not_an_object"

    question = raw.get("question") or raw.get("question_text")
    if not isinstance(question, str) or not question.strip():
        return None, "missing_question"

    options = raw.get("options")
    if not isinstance(options, list) or len(options) != 4:
        return None, "not_4_options"
    if not all(isinstance(o, str) for o in options):
        return None, "option_not_text"
    original = [o.strip().lower() for o in options]
    options = _strip_labels(options)
    if any(not o for o in options):
        return None, "empty_option"
    if len({o.lower() for o in options}) != 4:
        return None, "duplicate_options"

    answer = raw.get("answer") or raw.get("correct_answer")
    if not isinstance(answer, str) or not answer.strip():
        return None, "missing_answer"
    def find(text: str) -> List[int]:
        return [i for i, o in enumerate(options) if text in (o.lower(), original[i])]

    matches = find(answer.strip().lower())
    if not matches:  # answer given with a label, e.g. "B) 5 m/s"
        matches = find(_OPTION_PREFIX.sub("", answer).strip().lower())
    if not matches and answer.strip().upper() in ("A", "B", "C", "D"):
        matches = ["ABCD".index(answer.strip().upper())]
    if len(matches) != 1:
        return None, "answer_not_in_options"

    return (question.strip(), options, matches[0]), None


def _questions_from(data: Any) -> List[Any]:
    """Questions in one decoded JSON value; items of a list are passed through for validation."""
    if isinstance(data, list):
        out: List[Any] = []
        for item in data:
            nested = isinstance(item, list) or (isinstance(item, dict) and "questions" in item)
            out.extend(_questions_from(item) if nested else [item])
        return out
    if isinstance(data, dict):
        if "questions" in data:
            return _questions_from(data["questions"] if isinstance(data["questions"], list) else [data["questions"]])
        return [data] if ("options" in data or "question" in data) else []
    return []


def parse_llm_json(text: str) -> List[Any]:
    """Extract the list of questions from an LLM reply.

    Accepts {"questions": [...]}, a bare list, a single question object, code
    fences, and several JSON values back to back (which models sometimes send).
    """
    text = re.sub(r"```(?:json)?", "", text).strip()
    decoder = json.JSONDecoder()
    questions: List[Any] = []
    pos = 0
    while pos < len(text):
        start = min((i for i in (text.find("{", pos), text.find("[", pos)) if i != -1), default=-1)
        if start == -1:
            break
        data, pos = decoder.raw_decode(text, start)
        questions.extend(_questions_from(data))
    if not questions and text:
        raise ValueError(f"No questions found in LLM reply: {text[:200]!r}")
    return questions


class MCQGenerationService:
    """Generates validated, de-duplicated MCQs for a list of buckets."""

    def __init__(self, llm: Any = None, search: Any = None) -> None:
        if llm is None:
            from app.core.llm_client import get_chat_model
            llm = get_chat_model()
        if search is None:
            from app.services.search_service import SearchService
            search = SearchService()
        self.llm = llm
        self.search = search
        self._seen: set[str] = set()
        self._stats = _Stats()

    async def generate(
        self,
        buckets: List[Bucket],
        grade: str,
        on_progress: Optional[Callable[[int, int], Awaitable[None]]] = None,
    ) -> GenerationResult:
        """Generate questions for all buckets. on_progress(done_chapters, total_chapters)."""
        chapters: Dict[Tuple[str, str], List[Bucket]] = {}
        for b in buckets:
            chapters.setdefault((b.source_document_id, b.chapter_id), []).append(b)

        done = 0
        total = len(chapters)

        async def run_chapter(chapter_buckets: List[Bucket]) -> List[GeneratedMCQ]:
            nonlocal done
            result = await self._generate_chapter(chapter_buckets, grade)
            done += 1
            if on_progress:
                await on_progress(done, total)
            return result

        results = await asyncio.gather(*(run_chapter(bs) for bs in chapters.values()))

        # Keep plan order: subject → chapter → difficulty
        by_bucket: Dict[int, List[GeneratedMCQ]] = {}
        for chapter_questions in results:
            for q in chapter_questions:
                by_bucket.setdefault(id(q.bucket), []).append(q)
        questions = [q for b in buckets for q in by_bucket.get(id(b), [])]

        return GenerationResult(questions=questions, summary=self._summary(buckets, questions))

    async def _generate_chapter(self, buckets: List[Bucket], grade: str) -> List[GeneratedMCQ]:
        first = buckets[0]
        context = await self._context(first)
        generated: List[GeneratedMCQ] = []

        rejected: List[str] = []  # duplicates the LLM offered, incl. of other chapters' questions
        for bucket in buckets:
            accepted: List[GeneratedMCQ] = []
            max_calls = ceil(bucket.count / settings.mcq_batch_size) + settings.mcq_max_retries
            for attempt in range(max_calls):
                need = bucket.count - len(accepted)
                if need <= 0:
                    break
                avoid = ([q.question_text for q in generated + accepted] + rejected)[-MAX_AVOID:]
                # After the first call, ask for a couple of spares to absorb duplicates
                ask = need if attempt == 0 else need + 2
                raw_questions = await self._call_llm(
                    bucket, grade, min(ask, settings.mcq_batch_size), context, avoid
                )
                for raw in raw_questions:
                    if len(accepted) >= bucket.count:
                        break
                    question = self._accept(bucket, raw, rejected)
                    if question:
                        accepted.append(question)

            if len(accepted) < bucket.count:
                self._stats.shortfalls.append(
                    f"{bucket.subject} / {bucket.chapter_name} ({bucket.difficulty}): "
                    f"generated {len(accepted)} of {bucket.count}"
                )
            generated.extend(accepted)
        return generated

    def _accept(self, bucket: Bucket, raw: Any, rejected: Optional[List[str]] = None) -> Optional[GeneratedMCQ]:
        parsed, reason = validate_mcq(raw)
        if not parsed:
            self._stats.invalid[reason] = self._stats.invalid.get(reason, 0) + 1
            return None
        question_text, options, answer_index = parsed

        key = normalize_text(question_text)
        if key in self._seen:
            self._stats.duplicates += 1
            if rejected is not None:
                rejected.append(question_text)
            return None
        self._seen.add(key)

        # LLMs favour certain answer positions; randomise the stored order
        order = random.sample(range(4), 4)
        options = [options[i] for i in order]
        answer_index = order.index(answer_index)
        return GeneratedMCQ(bucket, question_text, options, answer_index)

    async def _context(self, bucket: Bucket) -> str:
        """Chunks from the bucket's chapter; falls back to an unfiltered search."""
        query = f"{bucket.subject} {bucket.chapter_name}"
        try:
            results = await self.search.hybrid_search(
                query=query,
                document_id=bucket.source_document_id,
                top_k=settings.mcq_context_chunks,
                filter_chapter=bucket.chapter_name,
            )
            if not results:
                logger.warning("No chunks tagged with chapter '%s'; using unfiltered search", bucket.chapter_name)
                results = await self.search.hybrid_search(
                    query=query,
                    document_id=bucket.source_document_id,
                    top_k=settings.mcq_context_chunks,
                )
        except Exception as e:
            logger.warning("Retrieval failed for chapter '%s': %s", bucket.chapter_name, e)
            return ""

        context, size = [], 0
        for r in results:
            if size + len(r.content) > MAX_CONTEXT_CHARS:
                break
            context.append(r.content)
            size += len(r.content)
        return "\n\n".join(context)

    async def _call_llm(
        self, bucket: Bucket, grade: str, count: int, context: str, avoid: List[str]
    ) -> List[Any]:
        messages = [
            SystemMessage(content=MCQ_SYSTEM_PROMPT),
            HumanMessage(content=build_mcq_prompt(
                grade=grade,
                subject=bucket.subject,
                chapter=bucket.chapter_name,
                difficulty=bucket.difficulty,
                count=count,
                context=context,
                avoid=avoid,
            )),
        ]
        try:
            async with _get_semaphore():
                response = await self.llm.ainvoke(messages)
            return parse_llm_json(response.content)
        except Exception as e:
            self._stats.failed_calls += 1
            raw = getattr(locals().get("response"), "content", "")
            logger.warning("MCQ LLM call failed for %s / %s: %s | reply: %r",
                           bucket.chapter_name, bucket.difficulty, e, raw[:300])
            return []

    def _summary(self, buckets: List[Bucket], questions: List[GeneratedMCQ]) -> dict:
        by_subject: Dict[str, int] = {}
        by_difficulty: Dict[str, int] = {}
        for q in questions:
            by_subject[q.bucket.subject] = by_subject.get(q.bucket.subject, 0) + 1
            by_difficulty[q.bucket.difficulty] = by_difficulty.get(q.bucket.difficulty, 0) + 1

        flags = list(self._stats.shortfalls)
        invalid = sum(self._stats.invalid.values())
        if invalid:
            details = ", ".join(f"{k}: {v}" for k, v in sorted(self._stats.invalid.items()))
            flags.append(f"{invalid} invalid question(s) discarded and regenerated ({details})")
        if self._stats.duplicates:
            flags.append(f"{self._stats.duplicates} duplicate question(s) discarded and regenerated")
        if self._stats.failed_calls:
            flags.append(f"{self._stats.failed_calls} LLM call(s) failed")

        return {
            "requested": sum(b.count for b in buckets),
            "generated": len(questions),
            "by_subject": by_subject,
            "by_difficulty": by_difficulty,
            "flags": flags,
        }

    async def close(self) -> None:
        if hasattr(self.search, "close"):
            await self.search.close()
