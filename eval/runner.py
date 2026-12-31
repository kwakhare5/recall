from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

import httpx

from eval.schemas import (
    RESULTS_DIR,
    FixtureMessage,
    PredictedFact,
    ThreadFixture,
    ThreadPrediction,
)

from app.config import Settings
from app.extract.client import CandidateFact, extract_facts
from app.extract.verify import verify_evidence_span
from app.groq import GROQ_CHAT_URL, groq_chat_json
from app.ingest.github import parse_iso_datetime
from app.ingest.service import StoredMessage
from app.ingest.embedding_cache import cache_key, embedding_cache
from app.ingest.workflow import build_proposals
from app.judge.embeddings import cosine_similarity, embed_text
from app.judge.engine import JudgmentResult, judge_fact
from app.judge.lookup import (
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_TOP_K,
    NeighborFact,
    derive_message_kind,
)

BASELINE_SYSTEM_PROMPT = """You read an entire GitHub discussion thread and list the final status of each concrete project decision (Fact).
Respond with strict JSON matching:
{"facts": [{"source_message_id": "...", "claim": "...", "lane": "...", "author": "...", "date": "YYYY-MM-DD", "status": "live|dead|conflict", "evidence_quote": "..."}]}
"""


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
            sim = cosine_similarity(embedding, entry.embedding)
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
                    message_kind=derive_message_kind(fact.source_message_id),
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


def replay_thread_recall(
    fixture: ThreadFixture,
    *,
    groq_api_key: str,
    gemini_api_key: str,
    gemini_chat_api_key: str | None = None,
    chat_api_url: str = GROQ_CHAT_URL,
    extraction_model: str,
    judgment_model: str | None = None,
    embedding_model: str = "gemini-embedding-001",
    embedding_dim: int = 1536,
    top_k: int = DEFAULT_TOP_K,
    min_similarity: float = DEFAULT_SIMILARITY_THRESHOLD,
    extract_batch_size: int = 2,
    min_chat_interval_s: float = 0.0,
    extract_fn: Callable[..., list[CandidateFact]] = extract_facts,
    embed_fn: Callable[..., list[float]] = embed_text,
    judge_fn: Callable[..., JudgmentResult] = judge_fact,
) -> ThreadPrediction:
    """Replay a frozen thread chronologically through Recall's production build_proposals engine."""
    start_time = time.perf_counter()
    usage_totals: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0}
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
    settings = Settings(
        database_url="postgres://unused",
        groq_api_key=groq_api_key,
        gemini_api_key=gemini_api_key,
        gemini_chat_api_key=gemini_chat_api_key,
        chat_api_url=chat_api_url,
        extraction_model=extraction_model,
        judgment_model=resolved_judgment_model,
        embedding_model=embedding_model,
        embedding_dim=embedding_dim,
        extract_batch_size=batch_size,
    )
    card_id = uuid4()

    use_default_embedder = embed_fn is embed_text
    vec_lock = threading.Lock()
    vec_by_claim: dict[str, list[float]] = {}

    def _recording_embed(claim: str, *args: Any, **kwargs: Any) -> list[float]:
        vec = embed_fn(claim, *args, **kwargs)
        with vec_lock:
            vec_by_claim[claim] = vec
        return vec

    embed_arg = embed_text if use_default_embedder else _recording_embed

    conflict_counter = 0
    error: str | None = None

    try:
        for offset in range(0, len(stored_messages), batch_size):
            batch = stored_messages[offset : offset + batch_size]
            proposals = build_proposals(
                None,
                card_id=card_id,
                source_id=fixture.slug,
                source_label=fixture.title,
                new_messages=batch,
                settings=settings,
                usage_out=usage_totals,
                find_neighbors=lambda vec: store.find_candidates(
                    vec,
                    top_k=top_k,
                    min_similarity=min_similarity,
                ),
                extract_fn=extract_fn,
                embed_fn=embed_arg,
                judge_fn=judge_fn,
                top_k=top_k,
                min_similarity=min_similarity,
                min_chat_interval_s=min_chat_interval_s,
            )

            for proposal in proposals:
                judgment = proposal["judgment"]
                target_id = proposal.get("targetFactId")
                target = store.get(target_id) if target_id else None

                status = "live"
                replaces_fact_id: str | None = None
                conflict_group_id: str | None = None

                if judgment == "kill" and target is not None:
                    replaces_fact_id = target.id
                elif judgment == "conflict" and target is not None:
                    status = "conflict"
                    if target.conflict_group_id:
                        conflict_group_id = target.conflict_group_id
                    else:
                        conflict_counter += 1
                        conflict_group_id = f"conflict-{conflict_counter}"

                new_fact = PredictedFact(
                    id=proposal["id"],
                    source_message_id=proposal["sourceMessageId"],
                    claim=proposal["claim"],
                    lane=proposal["lane"],
                    author=proposal["author"],
                    date=proposal["date"],
                    status=status,
                    evidence_quote=proposal["evidenceQuote"],
                    evidence_verified=bool(proposal["evidenceVerified"]),
                    replaces_fact_id=replaces_fact_id,
                    conflict_group_id=conflict_group_id,
                    judgment_reason=proposal["reason"],
                )
                if use_default_embedder:
                    ck = cache_key(proposal["claim"], settings)
                    cached_vec = embedding_cache.get(ck)
                    if cached_vec is not None:
                        vec = cached_vec
                    else:
                        vec = embed_fn(
                            proposal["claim"],
                            api_key=settings.gemini_api_key,
                            model=settings.embedding_model,
                            output_dimensionality=settings.embedding_dim,
                        )
                        embedding_cache.set(ck, vec)
                else:
                    with vec_lock:
                        vec = vec_by_claim.get(proposal["claim"], [])
                store.add(new_fact, vec)

                if judgment == "kill" and target is not None:
                    store.apply_kill(target.id, new_fact.id)
                elif (
                    judgment == "conflict"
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
    try:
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
    except Exception as exc:
        elapsed = round(time.perf_counter() - start_time, 4)
        return ThreadPrediction(
            slug=fixture.slug,
            setup=setup_name,
            model=model.strip(),
            latency_s=elapsed,
            error=f"{type(exc).__name__}: {exc}",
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
