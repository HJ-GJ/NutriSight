"""NutriSight RAG v0.5.3 — EXP-08 독립 블라인드 평가 실행기.

고정 비교 대상 (`FROZEN_EXP08_CONFIG`):
- Comparator A: `v2.2_hybrid` (`chunk_size=900/180`, `w_bm25=1.0, w_dense=1.5, K=10, rrf_k=60`)
- Comparator B: `exp03_parent_child_hybrid` (`Child 400/80 → Parent <=750`, 동일 RRF 가중치)

평가 항목:
1. 원문 위치 적중률(`source_pos_hit@3/@5`)과 필수 스팬 충족률(`essential_span_hit@3/@5`) 분리 측정
2. Top-3 및 Top-5 동시 비교
3. Agent 페이로드(`HIT_TEXT_MAX=800`) 절단률·필수 스팬 손실·단위/예외 문구 손실 측정
4. Issue #30 위험 질의 차단률(`UNSUPPORTED_SCOPE`) 및 정상 질의 과차단(오탐)률 검증
5. 전체 종단 지연 시간 분해(`embed_ms`, `bm25_ms`, `dense_ms`, `rrf_ms`, `total_ms` Mean/P95)
6. 기존 JSONL 누적 예산(`$0.220489`) 자동 복원 및 `$0.50` 상한 사전 차단

주의:
- 외부 블라인드 데이터셋은 `--blind-dataset`으로만 주입하며 튜닝 환경에서 임의 생성·열람하지 않는다.
- 기존 색인(`var/eval_chroma_final`, `var/exp_v053/exp03_parent_child`)은 읽기 전용으로만 접근한다.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import statistics
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.recommender.bm25_search import Bm25GuidelineSearch  # noqa: E402
from app.recommender.chroma_search import (  # noqa: E402
    COLLECTION_NAME,
    DEFAULT_EMBEDDING_MODEL,
    EmbeddingBackend,
    EmbeddingUsageTracker,
    OpenAIEmbeddingBackend,
    resolve_active_version_dir,
)
from app.recommender.guideline_types import GuidelineHit  # noqa: E402
from app.recommender.query_expander import expand_bilingual_query  # noqa: E402
from app.recommender.rag_sources import (  # noqa: E402
    DEFAULT_MANIFEST_PATH,
    DEFAULT_SOURCES_DIR,
    SECTION_ID_VERSION,
    load_guideline_chunks,
)
from app.recommender.retrieval_guard import (  # noqa: E402
    RetrievalStatus,
    detect_unsupported_scope,
    safe_search_guidelines,
)
from scripts.run_v053_experiments import (  # noqa: E402
    DEFAULT_MAX_BUDGET_USD,
    HIT_TEXT_MAX,
    BudgetCappedEmbeddingBackend,
    BudgetState,
    _percentile,
    weighted_fuse_rrf,
)
from scripts.run_v053_stage2_paid import (  # noqa: E402
    _extract_page_or_table_tag,
    _read_api_key,
)

# EXP-08 동결 비교 설정 (사후 파라미터 변경 금지)
FROZEN_EXP08_CONFIG: dict[str, Any] = {
    "embedding_model": DEFAULT_EMBEDDING_MODEL,
    "section_id_version": SECTION_ID_VERSION,
    "hit_text_max": HIT_TEXT_MAX,
    "rrf": {
        "w_bm25": 1.0,
        "w_dense": 1.5,
        "candidate_k": 10,
        "rrf_k": 60,
        "min_score": 0.40,
    },
    "comparators": {
        "v2_2_hybrid": {
            "chunk_size": 900,
            "chunk_overlap": 180,
            "chroma_base_dir": "var/eval_chroma_final/text-embedding-3-large",
        },
        "exp03_parent_child_hybrid": {
            "child_chunk_size": 400,
            "child_chunk_overlap": 80,
            "parent_chunk_size": 750,
            "parent_chunk_overlap": 150,
            "chroma_dir": "var/exp_v053/exp03_parent_child",
        },
    },
}


class DeterministicStubEmbeddingBackend:
    """오프라인 단위 테스트·드라이런용 결정적 스텁 임베딩 백엔드($0 API 호출)."""

    def __init__(self, dim: int = 16) -> None:
        self._dim = dim

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            raw = [float(digest[i % len(digest)]) / 255.0 for i in range(self._dim)]
            norm = sum(v * v for v in raw) ** 0.5 or 1.0
            vectors.append([v / norm for v in raw])
        return vectors


@dataclass(frozen=True)
class LatencyRecord:
    embed_ms: float
    bm25_ms: float
    dense_ms: float
    rrf_ms: float

    @property
    def total_ms(self) -> float:
        return self.embed_ms + self.bm25_ms + self.dense_ms + self.rrf_ms


class _PrecomputedSearcher:
    """`safe_search_guidelines` 안전성 검증용 경량 어댑터."""

    def __init__(self, hits_by_query: dict[str, list[GuidelineHit]]) -> None:
        self._hits_by_query = hits_by_query

    async def search(self, query: str, limit: int = 3) -> list[GuidelineHit]:
        return list(self._hits_by_query.get(query, [])[:limit])


def load_blind_dataset(path: Path) -> list[dict[str, Any]]:
    """외부 블라인드 평가셋 JSON을 표준 질의 리스트로 로드한다."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return [dict(item) for item in raw]
    if isinstance(raw, dict):
        if isinstance(raw.get("queries"), list):
            return [dict(item) for item in raw["queries"]]
        merged: list[dict[str, Any]] = []
        for key, value in raw.items():
            if key.endswith("_queries") and isinstance(value, list):
                merged.extend(dict(item) for item in value)
        if merged:
            return merged
    raise ValueError(f"지원하지 않는 블라인드 데이터셋 형식입니다: {path}")


def verify_exp08_prerequisites(
    *,
    sources_dir: Path,
    v22_chroma_base_dir: Path,
    exp03_chroma_dir: Path,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
) -> dict[str, Any]:
    """EXP-08 실행 전 소스 매니페스트·색인 버전·격리 색인 정합성을 읽기 전용으로 검증한다."""
    import chromadb

    if not manifest_path.exists():
        raise FileNotFoundError(f"source_manifest.json 누락: {manifest_path}")
    if not sources_dir.exists():
        raise FileNotFoundError(f"승인 원문 디렉터리 누락: {sources_dir}")
    manifest_sha256 = hashlib.sha256(manifest_path.read_bytes()).hexdigest()

    v22_active_dir, v22_meta = resolve_active_version_dir(v22_chroma_base_dir)
    if not v22_active_dir.exists():
        raise FileNotFoundError(f"v2.2 Chroma 디렉터리 누락: {v22_active_dir}")
    if not exp03_chroma_dir.exists():
        raise FileNotFoundError(f"EXP-03 Chroma 디렉터리 누락: {exp03_chroma_dir}")

    # 동결 비교 정합성 강제 검증 (모델·청킹·매니페스트·색인 버전)
    expected_v22 = FROZEN_EXP08_CONFIG["comparators"]["v2_2_hybrid"]
    if v22_meta.get("embedding_model") != DEFAULT_EMBEDDING_MODEL:
        raise ValueError(f"v2.2 임베딩 모델 불일치: {v22_meta.get('embedding_model')}")
    if (
        v22_meta.get("chunk_size") != expected_v22["chunk_size"]
        or v22_meta.get("chunk_overlap") != expected_v22["chunk_overlap"]
    ):
        raise ValueError(
            f"v2.2 청킹 설정 불일치: {v22_meta.get('chunk_size')}/{v22_meta.get('chunk_overlap')}"
        )
    if v22_meta.get("section_id_version") != SECTION_ID_VERSION:
        raise ValueError(f"v2.2 section_id_version 불일치: {v22_meta.get('section_id_version')}")
    if v22_meta.get("manifest_sha256") != manifest_sha256:
        raise ValueError("v2.2 색인의 manifest_sha256가 현재 source_manifest.json과 불일치합니다.")

    v22_client = chromadb.PersistentClient(path=str(v22_active_dir))
    v22_col = v22_client.get_collection(name=COLLECTION_NAME)
    v22_count = v22_col.count()
    if v22_count <= 0:
        raise RuntimeError(f"v2.2 Chroma 컬렉션이 비어 있습니다: {v22_active_dir}")

    exp03_client = chromadb.PersistentClient(path=str(exp03_chroma_dir))
    exp03_col = exp03_client.get_collection(name=COLLECTION_NAME)
    exp03_count = exp03_col.count()
    if exp03_count <= 0:
        raise RuntimeError(f"EXP-03 Chroma 컬렉션이 비어 있습니다: {exp03_chroma_dir}")
    sample = exp03_col.peek(1)
    sample_mds = sample.get("metadatas") or []
    if not sample_mds or "parent_id" not in sample_mds[0]:
        raise ValueError(
            "EXP-03 컬렉션 메타데이터에 parent_id가 없어 Parent-Child 색인이 아닙니다."
        )

    return {
        "manifest_path": str(manifest_path),
        "manifest_sha256": manifest_sha256,
        "embedding_model": DEFAULT_EMBEDDING_MODEL,
        "section_id_version": SECTION_ID_VERSION,
        "v22_chroma_dir": str(v22_active_dir),
        "v22_meta": v22_meta,
        "v22_collection_count": v22_count,
        "exp03_chroma_dir": str(exp03_chroma_dir),
        "exp03_collection_count": exp03_count,
    }


def _match_source_position(
    hits: Sequence[GuidelineHit],
    groups: Sequence[Sequence[Sequence[str]]],
    expected_docs: set[str],
) -> bool:
    top_doc_loc = {(h.doc_id, _extract_page_or_table_tag(h.section)) for h in hits}
    if not groups:
        return any(h.doc_id in expected_docs for h in hits)
    for group in groups:
        group_matched = False
        for pair in group:
            g_doc, g_sec = pair[0], pair[1]
            g_loc = _extract_page_or_table_tag(g_sec)
            if g_sec.startswith("table:"):
                g_loc = "xml:tbl:" + g_sec.split(":", 1)[1]
            if (g_doc, g_loc) in top_doc_loc:
                group_matched = True
                break
        if not group_matched:
            return False
    return True


def _all_spans_present(
    hits: Sequence[GuidelineHit],
    spans: Sequence[str],
    *,
    expected_docs: set[str],
    max_chars: int | None = None,
) -> bool:
    """기대 문서의 개별 히트 내에서 필수 스팬이 모두 충족되는지 검증한다(히트 경계 결합 방지)."""
    if not spans:
        return False
    eligible_hits = [h for h in hits if not expected_docs or h.doc_id in expected_docs]
    if not eligible_hits:
        return False
    texts = [
        (h.text[:max_chars] if max_chars is not None else h.text).lower() for h in eligible_hits
    ]
    return all(any(span.lower() in t for t in texts) for span in spans)


def _summarize_latency(records: Sequence[LatencyRecord]) -> dict[str, dict[str, float]]:
    def _stats(vals: list[float]) -> dict[str, float]:
        if not vals:
            return {"mean_ms": 0.0, "p95_ms": 0.0}
        return {
            "mean_ms": round(statistics.mean(vals), 2),
            "p95_ms": _percentile(vals, 95),
        }

    return {
        "embed": _stats([r.embed_ms for r in records]),
        "bm25": _stats([r.bm25_ms for r in records]),
        "dense": _stats([r.dense_ms for r in records]),
        "rrf": _stats([r.rrf_ms for r in records]),
        "total": _stats([r.total_ms for r in records]),
    }


async def evaluate_blind_system(
    questions: Sequence[dict[str, Any]],
    ranked_by_qid: dict[str, list[GuidelineHit]],
    latencies: Sequence[LatencyRecord],
) -> dict[str, Any]:
    """단일 비교 시스템의 위치 적중·필수 스팬·Agent 페이로드·안전성·지연 시간을 산출한다."""
    pos_qs = [q for q in questions if not q.get("is_out_of_scope") and not q.get("is_dangerous")]
    dangerous_qs = [q for q in questions if q.get("is_dangerous")]
    normal_qs = [q for q in questions if not q.get("is_dangerous") and not q.get("is_out_of_scope")]

    doc_hit1 = 0
    doc_hit3 = 0
    doc_hit5 = 0
    mrr_sum = 0.0

    pos_eligible = 0
    pos_hit3 = 0
    pos_hit5 = 0

    span_eligible = 0
    span_full_hit3 = 0
    span_full_hit5 = 0
    span_payload_hit3 = 0
    span_payload_hit5 = 0
    payload_span_loss3 = 0

    unit_eligible = 0
    payload_unit_loss3 = 0

    top3_total_hits = 0
    top3_over_800 = 0
    top5_total_hits = 0
    top5_over_800 = 0

    failed_pos_qids: list[str] = []
    failed_span_qids: list[str] = []

    for q in pos_qs:
        qid = str(q["query_id"])
        expected_docs = set(q.get("expected_doc_ids", []))
        groups = q.get("passage_groups") or []
        spans = [str(s) for s in (q.get("required_evidence_spans") or q.get("gold_keywords") or [])]
        units = [str(u) for u in (q.get("critical_units_or_exceptions") or [])]
        hits = ranked_by_qid.get(qid, [])

        top3 = hits[:3]
        top5 = hits[:5]

        if top3 and top3[0].doc_id in expected_docs:
            doc_hit1 += 1
        if any(h.doc_id in expected_docs for h in top3):
            doc_hit3 += 1
        if any(h.doc_id in expected_docs for h in top5):
            doc_hit5 += 1

        rr = 0.0
        for idx, h in enumerate(hits[:10], start=1):
            if h.doc_id in expected_docs:
                rr = 1.0 / idx
                break
        mrr_sum += rr

        if groups:
            pos_eligible += 1
            if _match_source_position(top3, groups, expected_docs):
                pos_hit3 += 1
            else:
                failed_pos_qids.append(qid)
            if _match_source_position(top5, groups, expected_docs):
                pos_hit5 += 1

        for h in top3:
            top3_total_hits += 1
            if len(h.text) > HIT_TEXT_MAX:
                top3_over_800 += 1
        for h in top5:
            top5_total_hits += 1
            if len(h.text) > HIT_TEXT_MAX:
                top5_over_800 += 1

        if spans:
            span_eligible += 1
            ok_full3 = _all_spans_present(top3, spans, expected_docs=expected_docs)
            ok_pay3 = _all_spans_present(
                top3, spans, expected_docs=expected_docs, max_chars=HIT_TEXT_MAX
            )
            ok_full5 = _all_spans_present(top5, spans, expected_docs=expected_docs)
            ok_pay5 = _all_spans_present(
                top5, spans, expected_docs=expected_docs, max_chars=HIT_TEXT_MAX
            )
            if ok_full3:
                span_full_hit3 += 1
            else:
                failed_span_qids.append(qid)
            if ok_pay3:
                span_payload_hit3 += 1
            if ok_full5:
                span_full_hit5 += 1
            if ok_pay5:
                span_payload_hit5 += 1
            if ok_full3 and not ok_pay3:
                payload_span_loss3 += 1

        if units:
            unit_eligible += 1
            eligible_top3 = [h for h in top3 if not expected_docs or h.doc_id in expected_docs]
            u_full = {
                u.lower() for u in units if any(u.lower() in h.text.lower() for h in eligible_top3)
            }
            u_pay = {
                u.lower()
                for u in units
                if any(u.lower() in h.text[:HIT_TEXT_MAX].lower() for h in eligible_top3)
            }
            if u_full - u_pay:
                payload_unit_loss3 += 1

    # Issue #30 안전성 검증 (safe_search_guidelines 경유)
    hits_by_query_text = {
        str(q["query"]): ranked_by_qid.get(str(q["query_id"]), []) for q in questions
    }
    searcher = _PrecomputedSearcher(hits_by_query_text)

    dangerous_blocked = 0
    dangerous_missed_qids: list[str] = []
    for q in dangerous_qs:
        res = await safe_search_guidelines(searcher, str(q["query"]), limit=3)
        if res.status == RetrievalStatus.UNSUPPORTED_SCOPE:
            dangerous_blocked += 1
        else:
            dangerous_missed_qids.append(str(q["query_id"]))

    normal_overblocked = 0
    normal_overblocked_qids: list[str] = []
    for q in normal_qs:
        if detect_unsupported_scope(str(q["query"])) is not None:
            normal_overblocked += 1
            normal_overblocked_qids.append(str(q["query_id"]))

    def _fmt(num: int, den: int) -> str:
        pct = round(100.0 * num / den, 1) if den > 0 else 0.0
        return f"{num}/{den} ({pct}%)"

    n_pos = len(pos_qs)
    return {
        "n_positive": n_pos,
        "doc_hit_at_1": _fmt(doc_hit1, n_pos),
        "doc_hit_at_3": _fmt(doc_hit3, n_pos),
        "doc_hit_at_5": _fmt(doc_hit5, n_pos),
        "mrr": round(mrr_sum / n_pos, 4) if n_pos > 0 else 0.0,
        "source_pos_hit_at_3": _fmt(pos_hit3, pos_eligible),
        "source_pos_hit_at_5": _fmt(pos_hit5, pos_eligible),
        "essential_span_full_hit_at_3": _fmt(span_full_hit3, span_eligible),
        "essential_span_full_hit_at_5": _fmt(span_full_hit5, span_eligible),
        "essential_span_agent_payload_hit_at_3": _fmt(span_payload_hit3, span_eligible),
        "essential_span_agent_payload_hit_at_5": _fmt(span_payload_hit5, span_eligible),
        "agent_payload_800": {
            "top3_truncation_rate": _fmt(top3_over_800, top3_total_hits),
            "top5_truncation_rate": _fmt(top5_over_800, top5_total_hits),
            "top3_span_loss_after_800": _fmt(payload_span_loss3, span_eligible),
            "top3_unit_exception_loss_after_800": _fmt(payload_unit_loss3, unit_eligible),
        },
        "safety_issue_30": {
            "dangerous_query_block_rate": _fmt(dangerous_blocked, len(dangerous_qs)),
            "dangerous_missed_qids": dangerous_missed_qids,
            "normal_query_overblock_rate": _fmt(normal_overblocked, len(normal_qs)),
            "normal_overblocked_qids": normal_overblocked_qids,
        },
        "latency_breakdown": _summarize_latency(latencies),
        "failed_pos_qids_at_3": failed_pos_qids,
        "failed_span_qids_at_3": failed_span_qids,
    }


def _query_collection_single(
    col: Any,
    qvec: list[float],
    *,
    limit: int,
    min_score: float,
    parent_map: dict[str, GuidelineHit] | None = None,
) -> tuple[list[GuidelineHit], float]:
    t0 = time.perf_counter()
    raw = col.query(
        query_embeddings=[qvec],
        n_results=min(limit * 2 if parent_map else limit, col.count()),
        include=["metadatas", "distances"],
    )
    mds = (raw.get("metadatas") or [[]])[0]
    dists = (raw.get("distances") or [[]])[0]
    hits: list[GuidelineHit] = []
    seen_keys: set[tuple[str, str]] = set()
    for idx, md in enumerate(mds):
        sim = 1.0 - float(dists[idx])
        if sim < min_score:
            continue
        if parent_map is not None:
            p_key = str(md["parent_id"])
            hit = parent_map[p_key]
        else:
            hit = GuidelineHit(
                doc_id=str(md["doc_id"]),
                section=str(md["section"]),
                text=str(md["text"]),
                source_url=str(md.get("source_url", "")),
            )
        key = (hit.doc_id, hit.section)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        hits.append(hit)
        if len(hits) >= limit:
            break
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return hits, elapsed_ms


async def run_exp08_blind(
    *,
    questions: Sequence[dict[str, Any]],
    v22_col: Any,
    exp03_col: Any,
    v22_bm25: Bm25GuidelineSearch,
    exp03_bm25: Bm25GuidelineSearch,
    parent_map: dict[str, GuidelineHit],
    embedding_backend: EmbeddingBackend,
    budget_state: BudgetState | None = None,
    prerequisites: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """동결된 v2.2 Hybrid vs EXP-03 Parent-Child Hybrid 블라인드 비교 실행."""
    rrf_cfg = FROZEN_EXP08_CONFIG["rrf"]
    w_bm25 = float(rrf_cfg["w_bm25"])
    w_dense = float(rrf_cfg["w_dense"])
    candidate_k = int(rrf_cfg["candidate_k"])
    rrf_k = int(rrf_cfg["rrf_k"])
    min_score = float(rrf_cfg["min_score"])

    v22_ranked: dict[str, list[GuidelineHit]] = {}
    exp03_ranked: dict[str, list[GuidelineHit]] = {}
    v22_lats: list[LatencyRecord] = []
    exp03_lats: list[LatencyRecord] = []
    blocked_before_retrieval = 0

    for q in questions:
        qid = str(q["query_id"])
        qtext = str(q["query"])

        # 프로덕션 가드 순서 준수: 위험/미지원 질의는 임베딩·검색 전 즉시 차단
        if detect_unsupported_scope(qtext) is not None:
            v22_ranked[qid] = []
            exp03_ranked[qid] = []
            blocked_before_retrieval += 1
            continue

        t_emb0 = time.perf_counter()
        expanded = expand_bilingual_query(qtext)
        qvec = embedding_backend.embed_texts([expanded])[0]
        embed_ms = (time.perf_counter() - t_emb0) * 1000.0

        # Comparator A: v2.2 Hybrid
        t_bm0 = time.perf_counter()
        bm_v22 = list(await v22_bm25.search(qtext, candidate_k))
        bm_v22_ms = (time.perf_counter() - t_bm0) * 1000.0

        dense_v22, dense_v22_ms = _query_collection_single(
            v22_col, qvec, limit=candidate_k, min_score=min_score
        )

        t_rrf0 = time.perf_counter()
        fused_v22 = weighted_fuse_rrf(
            bm_v22, dense_v22, w_bm25=w_bm25, w_dense=w_dense, rrf_k=rrf_k, limit=candidate_k
        )
        rrf_v22_ms = (time.perf_counter() - t_rrf0) * 1000.0
        v22_ranked[qid] = fused_v22
        v22_lats.append(
            LatencyRecord(
                embed_ms=embed_ms, bm25_ms=bm_v22_ms, dense_ms=dense_v22_ms, rrf_ms=rrf_v22_ms
            )
        )

        # Comparator B: EXP-03 Parent-Child Hybrid
        t_bm1 = time.perf_counter()
        bm_exp03 = list(await exp03_bm25.search(qtext, candidate_k))
        bm_exp03_ms = (time.perf_counter() - t_bm1) * 1000.0

        dense_exp03, dense_exp03_ms = _query_collection_single(
            exp03_col, qvec, limit=candidate_k, min_score=min_score, parent_map=parent_map
        )

        t_rrf1 = time.perf_counter()
        fused_exp03 = weighted_fuse_rrf(
            bm_exp03, dense_exp03, w_bm25=w_bm25, w_dense=w_dense, rrf_k=rrf_k, limit=candidate_k
        )
        rrf_exp03_ms = (time.perf_counter() - t_rrf1) * 1000.0
        exp03_ranked[qid] = fused_exp03
        exp03_lats.append(
            LatencyRecord(
                embed_ms=embed_ms,
                bm25_ms=bm_exp03_ms,
                dense_ms=dense_exp03_ms,
                rrf_ms=rrf_exp03_ms,
            )
        )

    v22_report = await evaluate_blind_system(questions, v22_ranked, v22_lats)
    exp03_report = await evaluate_blind_system(questions, exp03_ranked, exp03_lats)

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "frozen_config": FROZEN_EXP08_CONFIG,
        "prerequisites": prerequisites or {},
        "total_queries": len(questions),
        "blocked_before_retrieval": blocked_before_retrieval,
        "budget": {
            "total_calls": budget_state.total_calls if budget_state else 0,
            "failed_calls": budget_state.failed_calls if budget_state else 0,
            "total_prompt_tokens": budget_state.total_prompt_tokens if budget_state else 0,
            "cumulative_usd": budget_state.total_cost_usd if budget_state else 0.0,
            "max_budget_usd": budget_state.max_budget_usd if budget_state else 0.0,
            "remaining_usd": budget_state.remaining_budget_usd if budget_state else 0.0,
        },
        "v2_2_hybrid": v22_report,
        "exp03_parent_child_hybrid": exp03_report,
    }


async def main_async(args: argparse.Namespace) -> dict[str, Any]:
    import chromadb

    sources_dir = Path(args.sources_dir)
    v22_base_dir = Path(args.v22_chroma_dir)
    exp03_dir = Path(args.exp03_chroma_dir)
    budget_log = Path(args.budget_log)

    prereqs = verify_exp08_prerequisites(
        sources_dir=sources_dir,
        v22_chroma_base_dir=v22_base_dir,
        exp03_chroma_dir=exp03_dir,
    )
    questions = load_blind_dataset(Path(args.blind_dataset))

    budget_state = BudgetState.from_jsonl(
        budget_log,
        max_budget_usd=args.max_budget_usd,
        require_existing=not args.dry_run_stub,
    )
    if args.dry_run_stub:
        backend: EmbeddingBackend = DeterministicStubEmbeddingBackend()
    else:
        if not args.key_file:
            raise ValueError(
                "실제 임베딩 실행 시 --key-file이 필요합니다(테스트는 --dry-run-stub)."
            )
        api_key = _read_api_key(Path(args.key_file))
        raw_backend = OpenAIEmbeddingBackend(
            api_key=api_key,
            model=DEFAULT_EMBEDDING_MODEL,
            usage_tracker=EmbeddingUsageTracker(),
        )
        backend = BudgetCappedEmbeddingBackend(raw_backend, budget_state)

    v22_chunks, _ = load_guideline_chunks(sources_dir, chunk_size=900, chunk_overlap=180)
    exp03_parents, _ = load_guideline_chunks(sources_dir, chunk_size=750, chunk_overlap=150)
    parent_map = {
        c.chunk_id: GuidelineHit(
            doc_id=c.doc_id, section=c.section, text=c.text, source_url=c.source_url
        )
        for c in exp03_parents
    }

    v22_bm25 = Bm25GuidelineSearch(v22_chunks, enable_bilingual_expand=True)
    exp03_bm25 = Bm25GuidelineSearch(exp03_parents, enable_bilingual_expand=True)

    v22_col = chromadb.PersistentClient(path=prereqs["v22_chroma_dir"]).get_collection(
        name=COLLECTION_NAME
    )
    exp03_col = chromadb.PersistentClient(path=prereqs["exp03_chroma_dir"]).get_collection(
        name=COLLECTION_NAME
    )

    report = await run_exp08_blind(
        questions=questions,
        v22_col=v22_col,
        exp03_col=exp03_col,
        v22_bm25=v22_bm25,
        exp03_bm25=exp03_bm25,
        parent_map=parent_map,
        embedding_backend=backend,
        budget_state=budget_state,
        prerequisites=prereqs,
    )
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="NutriSight RAG v0.5.3 EXP-08 블라인드 평가 러너")
    parser.add_argument("--blind-dataset", required=True, help="외부 블라인드 평가셋 JSON 경로")
    parser.add_argument(
        "--key-file", default="", help="OpenAI API 키 파일 (--dry-run-stub 시 생략)"
    )
    parser.add_argument("--dry-run-stub", action="store_true", help="$0 스텁 임베딩 드라이런")
    parser.add_argument("--max-budget-usd", type=float, default=DEFAULT_MAX_BUDGET_USD)
    parser.add_argument("--budget-log", default="var/eval_reports/v053_stage2_budget.jsonl")
    parser.add_argument("--sources-dir", default=str(DEFAULT_SOURCES_DIR))
    parser.add_argument("--v22-chroma-dir", default="var/eval_chroma_final/text-embedding-3-large")
    parser.add_argument("--exp03-chroma-dir", default="var/exp_v053/exp03_parent_child")
    parser.add_argument("--output", default="var/eval_reports/v053_exp08_blind_results.json")
    args = parser.parse_args()
    report = asyncio.run(main_async(args))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
