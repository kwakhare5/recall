from __future__ import annotations

import inspect
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from eval.schemas import (
    RESULTS_DIR,
    FixtureMessage,
    PredictedFact,
    ThreadFixture,
    ThreadPrediction,
)

from app.extract.client import CandidateFact, extract_facts
from app.extract.verify import verify_evidence_span
from app.groq import GROQ_CHAT_URL, accumulate_usage, groq_chat_json
from app.ingest.github import parse_iso_datetime
from app.ingest.service import StoredMessage
from app.judge.embeddings import embed_text
from app.judge.engine import JudgmentResult, judge_fact
from app.judge.lookup import DEFAULT_SIMILARITY_THRESHOLD, DEFAULT_TOP_K, NeighborFact

_MAX_EMBED_WORKERS = 4

BASELINE_SYSTEM_PROMPT = """You read an entire GitHub discussion thread and list the final status of each concrete project decision (Fact).
Respond with strict JSON matching:
{"facts": [{"source_message_id": "...", "claim": "...", "lane": "...", "author": "...", "date": "YYYY-MM-DD", "status": "live|dead|conflict", "evidence_quote": "..."}]}
"""


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


@dataclass
class _StoredEvalFact:
    fact: PredictedFact
    embedding: list[float]


class InMemoryFactStore:
    """In-memory replacement for pgvector lookup, keeping live Neon DB untouched."""

    def __init__(self) -> None:
        self._items: list[_StoredEvalFact] = []
        self._by_id: dict[str, _StoredEvalFact] = {}

    def add(self, fact: PredictedFact, embedding: list[float]) -> None:
        entry = _StoredEvalFact(fact=fact, embedding=embedding)
        self._items.append(entry)
        self._by_id[fact.id] = entry

    def get(self, fact_id: str) -> PredictedFact | None:
        entry = self._by_id.get(fact_id)
        return entry.fact if entry is not None else None

    def find_candidates(
        self,
        embedding: list[float],
        *,
        top_k: int = DEFAULT_TOP_K,
        min_similarity: float = DEFAULT_SIMILARITY_THRESHOLD,
    ) -> list[NeighborFact]:
        if top_k <= 0 or not embedding:
            return []

        scored: list[tuple[float, PredictedFact]] = []
        for entry in self._items:
            if entry.fact.status not in ("live", "conflict"):
                continue
            sim = _cosine_similarity(embedding, entry.embedding)
            if sim >= min_similarity:
                scored.append((sim, entry.fact))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        results: list[NeighborFact] = []
        for sim, fact in scored[:top_k]:
            try:
                fact_date = date.fromisoformat(fact.date)
            except ValueError:
                fact_date = datetime.now(timezone.utc).date()
            results.append(
                NeighborFact(
                    id=fact.id,
                    claim=fact.claim,
                    lane=fact.lane,
                    author=fact.author,
                    date=fact_date,
                    status=fact.status,
                    evidence_quote=fact.evidence_quote,
                    conflict_group_id=fact.conflict_group_id,
                    similarity=sim,
                )
            )
        return results

    def apply_kill(self, target_id: str, killed_by_id: str) -> None:
        target = self._by_id.get(target_id)
        if target is None:
            return
        old_group = target.fact.conflict_group_id
        target.fact = target.fact.model_copy(
            update={
                "status": "dead",
                "conflict_group_id": None,
                "killed_by_fact_id": killed_by_id,
            }
        )
        if old_group is not None:
            survivors = [
                entry
                for entry in self._items
                if entry.fact.conflict_group_id == old_group and entry.fact.status != "dead"
            ]
            if len(survivors) == 1:
                survivors[0].fact = survivors[0].fact.model_copy(
                    update={"status": "live", "conflict_group_id": None}
                )

    def apply_conflict(self, target_id: str, conflict_group_id: str) -> None:
        target = self._by_id.get(target_id)
        if target is None:
            return
        target.fact = target.fact.model_copy(
            update={
                "status": "conflict",
                "conflict_group_id": conflict_group_id,
            }
        )

    def all_facts(self) -> list[PredictedFact]:
        return [entry.fact for entry in self._items]


def _accepts_kwarg(fn: Callable[..., Any], name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return any(
        param.kind == inspect.Parameter.VAR_KEYWORD or param.name == name
        for param in sig.parameters.values()
    )


def _embed_batch_parallel(
    claims: list[str],
    *,
    embed_fn: Callable[..., list[float]],
    api_key: str,
    model: str,
    output_dimensionality: int,
) -> list[list[float]]:
    if not claims:
        return []

    def _embed_one(claim: str) -> list[float]:
        return embed_fn(
            claim,
            api_key=api_key,
            model=model,
            output_dimensionality=output_dimensionality,
        )

    if len(claims) == 1:
        return [_embed_one(claims[0])]
    with ThreadPoolExecutor(max_workers=min(_MAX_EMBED_WORKERS, len(claims))) as executor:
        return list(executor.map(_embed_one, claims))


def replay_thread_recall(
    fixture: ThreadFixture,
    *,
    groq_api_key: str,
    gemini_api_key: str,
    extraction_model: str,
    judgment_model: str | None = None,
    embedding_model: str = "gemini-embedding-001",
    embedding_dim: int = 1536,
    top_k: int = DEFAULT_TOP_K,
    min_similarity: float = DEFAULT_SIMILARITY_THRESHOLD,
    extract_batch_size: int = 1,
    min_chat_interval_s: float = 0.0,
    extract_fn: Callable[..., list[CandidateFact]] = extract_facts,
    embed_fn: Callable[..., list[float]] = embed_text,
    judge_fn: Callable[..., JudgmentResult] = judge_fact,
) -> ThreadPrediction:
    """Replay a frozen thread chronologically through Recall.

    Set extract_batch_size > 1 to batch extraction calls per thread while still
    judging extracted facts strictly in chronological message order.
    """
    start_time = time.perf_counter()
    last_chat_at = 0.0
    usage_totals: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0}
    extract_passes_usage = _accepts_kwarg(extract_fn, "usage_out")
    judge_passes_usage = _accepts_kwarg(judge_fn, "usage_out")

    def _pace_chat() -> None:
        nonlocal last_chat_at
        if min_chat_interval_s > 0.0 and last_chat_at > 0.0:
            wait = min_chat_interval_s - (time.perf_counter() - last_chat_at)
            if wait > 0:
                time.sleep(wait)
        last_chat_at = time.perf_counter()

    store = InMemoryFactStore()
    ordered_messages: list[FixtureMessage] = sorted(
        fixture.messages,
        key=lambda m: (parse_iso_datetime(m.posted_at), m.external_message_id),
    )
    resolved_judgment_model = judgment_model or extraction_model
    batch_size = max(1, extract_batch_size)
    stored_messages = [
        StoredMessage(
            id=msg.external_message_id,
            source_id=fixture.slug,
            external_message_id=msg.external_message_id,
            author=msg.author,
            posted_at=parse_iso_datetime(msg.posted_at),
            body=msg.body,
        )
        for msg in ordered_messages
    ]
    msg_order = {msg.id: idx for idx, msg in enumerate(stored_messages)}

    fact_counter = 0
    conflict_counter = 0
    error: str | None = None

    try:
        for offset in range(0, len(stored_messages), batch_size):
            batch = stored_messages[offset : offset + batch_size]
            _pace_chat()
            extract_usage: dict[str, int] = {}
            try:
                if extract_passes_usage:
                    candidates = extract_fn(
                        batch,
                        api_key=groq_api_key,
                        model=extraction_model,
                        usage_out=extract_usage,
                    )
                else:
                    candidates = extract_fn(batch, api_key=groq_api_key, model=extraction_model)
            finally:
                accumulate_usage(usage_totals, extract_usage)

            candidates = [
                candidate
                for _, candidate in sorted(
                    enumerate(candidates),
                    key=lambda pair: (
                        msg_order.get(pair[1].source_message_id, len(stored_messages)),
                        pair[0],
                    ),
                )
            ]
            vectors = _embed_batch_parallel(
                [candidate.claim for candidate in candidates],
                embed_fn=embed_fn,
                api_key=gemini_api_key,
                model=embedding_model,
                output_dimensionality=embedding_dim,
            )

            for candidate, vec in zip(candidates, vectors, strict=True):
                fact_counter += 1
                new_id = f"pred-{fact_counter}"
                neighbors = store.find_candidates(
                    vec,
                    top_k=top_k,
                    min_similarity=min_similarity,
                )
                if neighbors:
                    _pace_chat()
                judge_usage: dict[str, int] = {}
                try:
                    if judge_passes_usage:
                        judgment = judge_fn(
                            claim=candidate.claim,
                            author=candidate.author,
                            date=candidate.date,
                            candidates=neighbors,
                            api_key=groq_api_key,
                            model=resolved_judgment_model,
                            usage_out=judge_usage,
                        )
                    else:
                        judgment = judge_fn(
                            claim=candidate.claim,
                            author=candidate.author,
                            date=candidate.date,
                            candidates=neighbors,
                            api_key=groq_api_key,
                            model=resolved_judgment_model,
                        )
                finally:
                    accumulate_usage(usage_totals, judge_usage)

                status = "live"
                replaces_fact_id: str | None = None
                conflict_group_id: str | None = None
                target = store.get(judgment.target_fact_id) if judgment.target_fact_id else None

                if judgment.judgment == "kill" and target is not None:
                    replaces_fact_id = target.id
                elif judgment.judgment == "conflict" and target is not None:
                    status = "conflict"
                    if target.conflict_group_id:
                        conflict_group_id = target.conflict_group_id
                    else:
                        conflict_counter += 1
                        conflict_group_id = f"conflict-{conflict_counter}"

                new_fact = PredictedFact(
                    id=new_id,
                    source_message_id=candidate.source_message_id,
                    claim=candidate.claim,
                    lane=candidate.lane,
                    author=candidate.author,
                    date=candidate.date,
                    status=status,
                    evidence_quote=candidate.evidence_quote,
                    evidence_verified=candidate.evidence_verified,
                    replaces_fact_id=replaces_fact_id,
                    conflict_group_id=conflict_group_id,
                    judgment_reason=judgment.reason,
                )
                store.add(new_fact, vec)

                if judgment.judgment == "kill" and target is not None:
                    store.apply_kill(target.id, new_id)
                elif (
                    judgment.judgment == "conflict"
                    and target is not None
                    and conflict_group_id is not None
                ):
                    store.apply_conflict(target.id, conflict_group_id)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"

    elapsed = round(time.perf_counter() - start_time, 4)
    return ThreadPrediction(
        slug=fixture.slug,
        setup="recall",
        model=f"{extraction_model} / {resolved_judgment_model}",
        latency_s=elapsed,
        prompt_tokens=usage_totals["prompt_tokens"],
        completion_tokens=usage_totals["completion_tokens"],
        facts=store.all_facts(),
        error=error,
    )


def run_baseline_single_shot(
    fixture: ThreadFixture,
    *,
    setup_name: str,
    api_key: str | None,
    model: str | None,
    api_url: str = GROQ_CHAT_URL,
    client: httpx.Client | None = None,
) -> ThreadPrediction:
    """Run a simple single-shot baseline prompt on the full frozen thread."""
    if not api_key or not api_key.strip() or not model or not model.strip():
        return ThreadPrediction(
            slug=fixture.slug,
            setup=setup_name,
            model=model or "",
            error=f"Skipped '{setup_name}': missing API key or model configuration.",
        )

    payload = {
        "thread_title": fixture.title,
        "thread_url": fixture.url,
        "messages": [
            {
                "source_message_id": msg.external_message_id,
                "author": msg.author,
                "posted_at": msg.posted_at,
                "body": msg.body,
            }
            for msg in fixture.messages
        ],
    }
    start_time = time.perf_counter()
    content, usage = groq_chat_json(
        api_key=api_key,
        model=model,
        system_prompt=BASELINE_SYSTEM_PROMPT,
        user_prompt=json.dumps(payload, ensure_ascii=False),
        api_url=api_url,
        timeout=90.0,
        client=client,
    )
    parsed = json.loads(content)
    raw_facts = parsed.get("facts") or []
    bodies_by_id = {msg.external_message_id: msg.body for msg in fixture.messages}
    facts: list[PredictedFact] = []
    for idx, item in enumerate(raw_facts, start=1):
        source_message_id = str(item.get("source_message_id", ""))
        claim = str(item.get("claim", "")).strip()
        if not source_message_id or not claim:
            continue
        evidence_quote = str(item.get("evidence_quote", ""))
        _, _, verified = verify_evidence_span(
            bodies_by_id.get(source_message_id, ""),
            evidence_quote,
        )
        facts.append(
            PredictedFact(
                id=f"{setup_name}-{idx}",
                source_message_id=source_message_id,
                claim=claim,
                lane=str(item.get("lane", "general")).strip().lower() or "general",
                author=str(item.get("author", "@unknown")).strip() or "@unknown",
                date=str(item.get("date", fixture.date)).strip() or fixture.date,
                status=item.get("status", "live"),
                evidence_quote=evidence_quote,
                evidence_verified=verified,
            )
        )
    elapsed = round(time.perf_counter() - start_time, 4)
    return ThreadPrediction(
        slug=fixture.slug,
        setup=setup_name,
        model=model.strip(),
        latency_s=elapsed,
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
        facts=facts,
    )


def save_predictions(
    predictions: list[ThreadPrediction],
    *,
    run_id: str,
    results_dir: Path = RESULTS_DIR,
) -> Path:
    """Persist raw predictions for one eval run."""
    run_dir = results_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    out_path = run_dir / "predictions.json"
    payload = [pred.model_dump(mode="json") for pred in predictions]
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return out_path
