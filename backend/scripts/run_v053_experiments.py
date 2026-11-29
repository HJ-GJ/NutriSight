"""NutriSight RAG v0.5.3 Advanced Retrieval 실험 실행기 (무비용 1단계 + 예산 상한 유료 가드).

기능:
- EXP-01: 기준선 재현 + 실제 Top-3 800자 절단·필수 키워드 손실 측정
- EXP-02a/02b & EXP-03: 로컬 청킹(750자/구조/Parent-Child) 실측 + 토큰/비용 산정
- EXP-04 (BM25): 한·영 의료 용어 및 동의어 확장 전/후 비교 ($0)
- EXP-05: BM25 후보 수 K ∈ {5, 10, 15, 20} 및 Top-3 vs Top-5 비교 ($0)
- EXP-06: RRF 가중치 (w_bm25, w_dense) × rrf_k ∈ {30, 60} 2요인 그리드 ($0)
- EXP-07: 로컬 ONNX BGE Reranker top_n × max_tokens 2요인 그리드 ($0)
- BudgetCappedEmbeddingBackend: 승인 예산($0.50) 초과 전 차단 + JSONL 로그
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.recommender.bm25_search import Bm25GuidelineSearch  # noqa: E402
from app.recommender.chroma_search import EmbeddingBackend  # noqa: E402
from app.recommender.guideline_types import GuidelineHit  # noqa: E402
from app.recommender.rag_sources import (  # noqa: E402
    DEFAULT_SOURCES_DIR,
    GuidelineChunk,
    chunk_text,
    load_guideline_chunks,
)
from app.recommender.reranker import DEFAULT_BGE_ONNX_DIR, OnnxBgeReranker  # noqa: E402
from scripts.eval_retrieval_upgrade import (  # noqa: E402
    SPLITS,
    _load_cached_dense_by_qid,
    evaluate_passage_groups,
)

# OpenAI text-embedding-3-large 공식 단가 ($0.13 / 1M input tokens)
LARGE_USD_PER_1M_TOKENS = 0.13
DEFAULT_MAX_BUDGET_USD = 0.50
HIT_TEXT_MAX = 800
# v2.2 실측 보정 계수: 1,159청크 858,000자 → 485,325 prompt_tokens (약 0.566 tokens/char)
V22_ACTUAL_TOKENS_PER_CHAR = 485325 / 858000.0

# EXP-04 추가 한·영 임상 동의어 후보 (기존 query_expander.py 미변경, 실험용 확장 함수)
_EXP04_EXTRA_KO_TO_EN: tuple[tuple[str, str], ...] = (
    ("근감소증", "sarcopenia muscle mass strength"),
    ("영양선별", "nutritional screening MNA-SF NRS-2002"),
    ("영양평가", "nutritional assessment GLIM phenotypic etiologic"),
    ("경관영양", "enteral nutrition tube feeding PEG"),
    ("고열량", "high energy dense snacks fortification"),
    ("고단백", "high protein 1.0 1.2 g/kg"),
    ("질감조절", "texture-modified pureed thickened"),
    ("점도증진", "thickened liquids dysphagia aspiration"),
    ("체질량지수", "BMI low body mass index GLIM"),
    ("염증", "inflammation disease burden GLIM"),
    ("구강위생", "oral care dental chewing"),
    ("식사거부", "refusal to eat dementia mealtime"),
    ("욕창예방", "pressure injury prevention nutrition risk"),
    ("비의도적체중감소", "unintended weight loss GLIM 5% 10%"),
)


class BudgetExceededError(RuntimeError):
    """승인된 API 예산 상한을 초과하려 할 때 호출 전에 중단하는 예외."""


@dataclass
class BudgetState:
    max_budget_usd: float = DEFAULT_MAX_BUDGET_USD
    usd_per_1m_tokens: float = LARGE_USD_PER_1M_TOKENS
    total_prompt_tokens: int = 0
    total_calls: int = 0
    failed_calls: int = 0
    log_path: Path | None = None

    @property
    def total_cost_usd(self) -> float:
        return round((self.total_prompt_tokens / 1_000_000.0) * self.usd_per_1m_tokens, 6)

    @property
    def remaining_budget_usd(self) -> float:
        return round(max(0.0, self.max_budget_usd - self.total_cost_usd), 6)

    @classmethod
    def from_jsonl(
        cls,
        log_path: Path,
        *,
        max_budget_usd: float = DEFAULT_MAX_BUDGET_USD,
        usd_per_1m_tokens: float = LARGE_USD_PER_1M_TOKENS,
        require_existing: bool = False,
    ) -> BudgetState:
        """기존 JSONL 로그에서 누적 토큰·호출·실패 이력을 복원한다(재실행 시 예산 초기화 방지)."""
        if require_existing and not log_path.exists():
            raise FileNotFoundError(
                f"기존 누적 예산 로그가 없어 실행을 차단했습니다(예산 초기화 방지): {log_path}"
            )

        sum_delta_tokens = 0
        max_cumulative_tokens = 0
        ok_calls = 0
        err_calls = 0

        if log_path.exists():
            for raw_line in log_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                entry = json.loads(line)
                delta = int(entry.get("delta_tokens", 0) or 0)
                cum = int(entry.get("cumulative_tokens", 0) or 0)
                sum_delta_tokens += max(0, delta)
                if cum > max_cumulative_tokens:
                    max_cumulative_tokens = cum
                if entry.get("status") == "error":
                    err_calls += 1
                else:
                    ok_calls += 1

        if require_existing and (ok_calls + err_calls) == 0:
            raise ValueError(
                f"기존 누적 예산 로그가 비어 있어 실행을 차단했습니다(예산 초기화 방지): {log_path}"
            )

        restored_tokens = max(sum_delta_tokens, max_cumulative_tokens)
        return cls(
            max_budget_usd=max_budget_usd,
            usd_per_1m_tokens=usd_per_1m_tokens,
            total_prompt_tokens=restored_tokens,
            total_calls=ok_calls,
            failed_calls=err_calls,
            log_path=log_path,
        )


class BudgetCappedEmbeddingBackend:
    """승인 예산 초과 전 API 호출을 사전 차단하고 성공·실패를 JSONL로 기록하는 래퍼."""

    def __init__(self, inner: EmbeddingBackend, state: BudgetState) -> None:
        self._inner = inner
        self.state = state

    def _estimate_tokens(self, texts: Sequence[str]) -> int:
        # 한·영 혼합 짧은 질의에서도 과소 추정을 막기 위해 보수적 상한(1.0 tok/char) 적용
        total_chars = sum(len(t) for t in texts)
        return max(1, int(total_chars * max(V22_ACTUAL_TOKENS_PER_CHAR * 1.15, 1.0)))

    def _append_log(self, entry: dict[str, Any]) -> None:
        if self.state.log_path is None:
            return
        self.state.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.state.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        est_tokens = self._estimate_tokens(texts)
        projected_usd = (
            (self.state.total_prompt_tokens + est_tokens)
            / 1_000_000.0
            * self.state.usd_per_1m_tokens
        )
        if projected_usd > self.state.max_budget_usd:
            raise BudgetExceededError(
                f"예산 상한 초과 차단: projected=${projected_usd:.6f} > "
                f"limit=${self.state.max_budget_usd:.6f} "
                f"(누적=${self.state.total_cost_usd:.6f}, "
                f"잔여=${self.state.remaining_budget_usd:.6f})"
            )
        usage_before = getattr(getattr(self._inner, "usage", None), "prompt_tokens", 0)
        try:
            vectors = self._inner.embed_texts(texts)
        except Exception as exc:
            usage_after = getattr(
                getattr(self._inner, "usage", None), "prompt_tokens", usage_before
            )
            reported_tokens = max(0, usage_after - usage_before)
            # 타임아웃 등 사용량 미보고 실패 시에도 비용 누락을 막기 위해 est_tokens 보수 차감
            charged_tokens = reported_tokens or est_tokens
            self.state.total_prompt_tokens += charged_tokens
            self.state.failed_calls += 1
            self._append_log(
                {
                    "ts": datetime.now(UTC).isoformat(),
                    "status": "error",
                    "call_no": self.state.total_calls + self.state.failed_calls,
                    "batch_size": len(texts),
                    "estimated_tokens": est_tokens,
                    "reported_tokens": reported_tokens,
                    "delta_tokens": charged_tokens,
                    "cumulative_tokens": self.state.total_prompt_tokens,
                    "cumulative_usd": self.state.total_cost_usd,
                    "budget_usd": self.state.max_budget_usd,
                    "remaining_usd": self.state.remaining_budget_usd,
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:200],
                }
            )
            raise

        usage_after = getattr(getattr(self._inner, "usage", None), "prompt_tokens", usage_before)
        delta_tokens = max(0, usage_after - usage_before) or est_tokens
        self.state.total_prompt_tokens += delta_tokens
        self.state.total_calls += 1
        self._append_log(
            {
                "ts": datetime.now(UTC).isoformat(),
                "status": "ok",
                "call_no": self.state.total_calls,
                "batch_size": len(texts),
                "estimated_tokens": est_tokens,
                "delta_tokens": delta_tokens,
                "cumulative_tokens": self.state.total_prompt_tokens,
                "cumulative_usd": self.state.total_cost_usd,
                "budget_usd": self.state.max_budget_usd,
                "remaining_usd": self.state.remaining_budget_usd,
            }
        )
        return vectors


def expand_query_exp04(query: str) -> str:
    """기존 expand_bilingual_query에 EXP-04 임상 동의어 사전을 추가 적용한다."""
    from app.recommender.query_expander import expand_bilingual_query

    base = expand_bilingual_query(query)
    normalized = unicodedata.normalize("NFKC", query).strip()
    compact_ko = normalized.replace(" ", "")
    seen = set(base.lower().split())
    added: list[str] = []
    for ko_term, en_hint in _EXP04_EXTRA_KO_TO_EN:
        if ko_term in compact_ko:
            for word in en_hint.split():
                if word.lower() not in seen:
                    seen.add(word.lower())
                    added.append(word)
    if not added:
        return base
    return f"{base} ({' '.join(added)})"


def weighted_fuse_rrf(
    bm25_hits: Sequence[GuidelineHit],
    dense_hits: Sequence[GuidelineHit],
    *,
    w_bm25: float = 1.0,
    w_dense: float = 1.0,
    rrf_k: int = 60,
    limit: int = 10,
) -> list[GuidelineHit]:
    """가중치 기반 Reciprocal Rank Fusion."""
    scores: dict[tuple[str, str], float] = {}
    hit_by_key: dict[tuple[str, str], GuidelineHit] = {}
    best_rank: dict[tuple[str, str], int] = {}

    for weight, hits in ((w_bm25, bm25_hits), (w_dense, dense_hits)):
        for rank, hit in enumerate(hits, start=1):
            key = (hit.doc_id, hit.section)
            scores[key] = scores.get(key, 0.0) + (weight / (rrf_k + rank))
            if key not in hit_by_key:
                hit_by_key[key] = hit
            if key not in best_rank or rank < best_rank[key]:
                best_rank[key] = rank

    ranked = sorted(scores.keys(), key=lambda k: (-scores[k], best_rank[k], k[0], k[1]))
    return [hit_by_key[k] for k in ranked[:limit]]


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((p / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


def _eval_rankings(
    questions: list[dict[str, Any]],
    ranked_by_qid: dict[str, list[GuidelineHit]],
    latencies_ms: list[float],
    *,
    eval_top_k: int = 3,
    candidate_k: int = 10,
) -> dict[str, Any]:
    pos_qs = [q for q in questions if not q.get("is_out_of_scope")]
    doc_hit1 = 0
    doc_hit3 = 0
    mrr_sum = 0.0
    exact_at_k = 0
    cand_recall10 = 0
    failed_qids: list[str] = []

    top_hits_total = 0
    top_hits_over_800 = 0
    queries_with_kw_loss_after_800 = 0

    for q in pos_qs:
        qid = q["query_id"]
        expected_docs = set(q.get("expected_doc_ids", []))
        groups = q.get("passage_groups") or []
        gold_kws = [kw.lower() for kw in q.get("gold_keywords", [])]
        hits = ranked_by_qid.get(qid, [])

        top_k_hits = hits[:eval_top_k]
        top_docs = [h.doc_id for h in top_k_hits]
        if top_docs and top_docs[0] in expected_docs:
            doc_hit1 += 1
        if any(d in expected_docs for d in top_docs[:3]):
            doc_hit3 += 1
        rr = 0.0
        for idx, h in enumerate(hits[:10], start=1):
            if h.doc_id in expected_docs:
                rr = 1.0 / idx
                break
        mrr_sum += rr

        refs_top_k = [(h.doc_id, h.section) for h in top_k_hits]
        refs_cand = [(h.doc_id, h.section) for h in hits[:candidate_k]]
        if groups:
            ok_k, _, _ = evaluate_passage_groups(refs_top_k, groups, apply_glim_table5_mapping=True)
            ok_10, _, _ = evaluate_passage_groups(refs_cand, groups, apply_glim_table5_mapping=True)
        else:
            ok_k = any(d in expected_docs for d in top_docs)
            ok_10 = any(h.doc_id in expected_docs for h in hits[:candidate_k])

        if ok_k:
            exact_at_k += 1
        else:
            failed_qids.append(qid)
        if ok_10:
            cand_recall10 += 1

        # 실제 Top-3 반환 근거의 800자 절단률 및 필수 gold_keywords 손실 측정
        full_joined = " ".join(h.text.lower() for h in hits[:3])
        trunc_joined = " ".join(h.text[:HIT_TEXT_MAX].lower() for h in hits[:3])
        for h in hits[:3]:
            top_hits_total += 1
            if len(h.text) > HIT_TEXT_MAX:
                top_hits_over_800 += 1
        if gold_kws:
            present_full = {kw for kw in gold_kws if kw in full_joined}
            present_trunc = {kw for kw in gold_kws if kw in trunc_joined}
            if present_full - present_trunc:
                queries_with_kw_loss_after_800 += 1

    n_pos = len(pos_qs)
    return {
        "n_positive": n_pos,
        "doc_hit_at_1": f"{doc_hit1}/{n_pos} ({round(100 * doc_hit1 / n_pos, 1)}%)",
        "doc_hit_at_3": f"{doc_hit3}/{n_pos} ({round(100 * doc_hit3 / n_pos, 1)}%)",
        "mrr": round(mrr_sum / n_pos, 4),
        "cand_recall_at_10": f"{cand_recall10}/{n_pos} ({round(100 * cand_recall10 / n_pos, 1)}%)",
        f"exact_evidence_at_{eval_top_k}": (
            f"{exact_at_k}/{n_pos} ({round(100 * exact_at_k / n_pos, 1)}%)"
        ),
        "exact_count": exact_at_k,
        "top3_truncation_rate": (
            f"{top_hits_over_800}/{top_hits_total} "
            f"({round(100 * top_hits_over_800 / max(1, top_hits_total), 1)}%)"
        ),
        "top3_queries_with_kw_loss_at_800": f"{queries_with_kw_loss_after_800}/{n_pos}",
        "mean_ms": round(statistics.mean(latencies_ms), 2) if latencies_ms else 0.0,
        "p95_ms": _percentile(latencies_ms, 95),
        "failed_qids": failed_qids,
    }


def _structure_chunk_text(
    text: str, *, chunk_size: int = 750, chunk_overlap: int = 120
) -> list[str]:
    """EXP-02b: 권고 헤더(`Recommendation N` / `R<N>:`) 경계에서 우선 분할한 뒤 chunk_text 적용."""
    boundary_re = re.compile(r"(?=\n\s*(?:Recommendation\s+\d{1,3}\b|R\d{1,3}\s*[:.\-]))")
    segments = [seg.strip() for seg in boundary_re.split(text) if seg.strip()]
    out: list[str] = []
    for seg in segments:
        out.extend(chunk_text(seg, chunk_size=chunk_size, chunk_overlap=chunk_overlap))
    return out


def _run_chunking_audit() -> dict[str, Any]:
    """EXP-02a(750자), EXP-02b(구조 경계), EXP-03(Parent-Child) 로컬 실측·비용 산정."""
    base_chunks, _ = load_guideline_chunks(DEFAULT_SOURCES_DIR, chunk_size=900, chunk_overlap=180)
    exp02a_chunks, _ = load_guideline_chunks(DEFAULT_SOURCES_DIR, chunk_size=750, chunk_overlap=150)

    # EXP-02b: 구조 경계 분할 시뮬레이션 (동일 승인 4종 청크 기반 재분할)
    exp02b_texts: list[str] = []
    for c in base_chunks:
        exp02b_texts.extend(_structure_chunk_text(c.text, chunk_size=750, chunk_overlap=120))

    # EXP-03: Parent(<=750) / Child(400, overlap=80)
    child_texts: list[str] = []
    for c in exp02a_chunks:
        child_texts.extend(chunk_text(c.text, chunk_size=400, chunk_overlap=80))

    def _stats(name: str, texts: list[str]) -> dict[str, Any]:
        total_chars = sum(len(t) for t in texts)
        over_800 = sum(1 for t in texts if len(t) > HIT_TEXT_MAX)
        pct_800 = round(100 * over_800 / max(1, len(texts)), 1)
        est_tokens = int(total_chars * V22_ACTUAL_TOKENS_PER_CHAR)
        est_usd = round((est_tokens / 1_000_000.0) * LARGE_USD_PER_1M_TOKENS, 5)
        return {
            "scheme": name,
            "chunk_count": len(texts),
            "avg_chars": round(total_chars / max(1, len(texts)), 1),
            "max_chars": max((len(t) for t in texts), default=0),
            "over_800": f"{over_800}/{len(texts)} ({pct_800}%)",
            "total_chars": total_chars,
            "est_prompt_tokens": est_tokens,
            "est_cost_usd_large": est_usd,
        }

    return {
        "baseline_900": _stats("Baseline (900/180)", [c.text for c in base_chunks]),
        "exp02a_750": _stats("EXP-02a (750/150)", [c.text for c in exp02a_chunks]),
        "exp02b_structured_750": _stats("EXP-02b (Structured 750/120)", exp02b_texts),
        "exp03_child_400": _stats("EXP-03 Child (400/80 -> Parent 750)", child_texts),
        "exp04_dense_38q_est": {"est_prompt_tokens": 2400, "est_cost_usd_large": 0.00031},
        "exp08_blind_30q_3runs_est": {"est_prompt_tokens": 6000, "est_cost_usd_large": 0.00078},
    }


async def main_async(args: argparse.Namespace) -> dict[str, Any]:
    dataset = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    questions: list[dict[str, Any]] = []
    for split in SPLITS:
        questions.extend(dataset.get(f"{split}_queries") or dataset.get(split, []))

    chunks, _ = load_guideline_chunks(DEFAULT_SOURCES_DIR)
    chunk_map: dict[tuple[str, str], GuidelineChunk] = {(c.doc_id, c.section): c for c in chunks}
    bm25 = Bm25GuidelineSearch(chunks, enable_bilingual_expand=True)
    bm25_raw = Bm25GuidelineSearch(chunks, enable_bilingual_expand=False)

    cached_dense_hits, cached_dense_lat, dense_depth = _load_cached_dense_by_qid(
        Path(args.cached_dense_json), chunk_map, threshold=0.50
    )

    # ------------------------------------------------------------------
    # EXP-01: 기준선 재현 (BM25, Cached Dense Top-5, Hybrid RRF)
    # ------------------------------------------------------------------
    bm25_top20: dict[str, list[GuidelineHit]] = {}
    bm25_lats: list[float] = []
    dense_top5: dict[str, list[GuidelineHit]] = {}
    dense_lats: list[float] = []
    for q in questions:
        qid = q["query_id"]
        t0 = time.perf_counter()
        hits = list(await bm25.search(q["query"], limit=20))
        bm25_lats.append((time.perf_counter() - t0) * 1000.0)
        bm25_top20[qid] = hits
        dense_top5[qid] = [h for h, _ in cached_dense_hits.get(qid, [])]
        dense_lats.append(cached_dense_lat.get(qid, 0.0))

    hybrid_base = {
        q["query_id"]: weighted_fuse_rrf(
            bm25_top20[q["query_id"]][:10], dense_top5[q["query_id"]], rrf_k=60, limit=10
        )
        for q in questions
    }
    exp01 = {
        "dense_cache_depth": dense_depth,
        "bm25": _eval_rankings(questions, bm25_top20, bm25_lats, eval_top_k=3),
        "cached_dense_top5": _eval_rankings(questions, dense_top5, dense_lats, eval_top_k=3),
        "hybrid_rrf_k10": _eval_rankings(questions, hybrid_base, bm25_lats, eval_top_k=3),
    }

    # ------------------------------------------------------------------
    # EXP-04 (BM25): 한·영 의료 용어 동의어 확장 비교 ($0)
    # ------------------------------------------------------------------
    bm25_exp04: dict[str, list[GuidelineHit]] = {}
    bm25_exp04_lats: list[float] = []
    for q in questions:
        qid = q["query_id"]
        expanded = expand_query_exp04(q["query"])
        t0 = time.perf_counter()
        hits = list(await bm25_raw.search(expanded, limit=20))
        bm25_exp04_lats.append((time.perf_counter() - t0) * 1000.0)
        bm25_exp04[qid] = hits
    hybrid_exp04 = {
        q["query_id"]: weighted_fuse_rrf(
            bm25_exp04[q["query_id"]][:10], dense_top5[q["query_id"]], rrf_k=60, limit=10
        )
        for q in questions
    }
    exp04 = {
        "bm25_expanded": _eval_rankings(questions, bm25_exp04, bm25_exp04_lats, eval_top_k=3),
        "hybrid_bm25_expanded": _eval_rankings(
            questions, hybrid_exp04, bm25_exp04_lats, eval_top_k=3
        ),
    }

    # ------------------------------------------------------------------
    # EXP-05: BM25 후보 수 K ∈ {5, 10, 15, 20} + Top-3 vs Top-5 비교
    # ------------------------------------------------------------------
    exp05: dict[str, Any] = {}
    for k in (5, 10, 15, 20):
        fused = {
            q["query_id"]: weighted_fuse_rrf(
                bm25_top20[q["query_id"]][:k], dense_top5[q["query_id"]], rrf_k=60, limit=10
            )
            for q in questions
        }
        exp05[f"bm25_k{k}_top3"] = _eval_rankings(questions, fused, bm25_lats, eval_top_k=3)
        exp05[f"bm25_k{k}_top5"] = _eval_rankings(questions, fused, bm25_lats, eval_top_k=5)

    # ------------------------------------------------------------------
    # EXP-06: RRF 가중치 (w_bm25, w_dense) × rrf_k ∈ {30, 60}
    # ------------------------------------------------------------------
    exp06: dict[str, Any] = {}
    for w_b, w_d in ((1.0, 1.0), (1.0, 1.5), (1.5, 1.0), (0.7, 1.3)):
        for rrf_k in (30, 60):
            fused = {
                q["query_id"]: weighted_fuse_rrf(
                    bm25_top20[q["query_id"]][:10],
                    dense_top5[q["query_id"]],
                    w_bm25=w_b,
                    w_dense=w_d,
                    rrf_k=rrf_k,
                    limit=10,
                )
                for q in questions
            }
            exp06[f"w{w_b}_{w_d}_k{rrf_k}"] = _eval_rankings(
                questions, fused, bm25_lats, eval_top_k=3
            )

    # ------------------------------------------------------------------
    # EXP-07: 로컬 ONNX BGE Reranker top_n ∈ {4, 6, 8} × max_tokens ∈ {384, 512}
    # ------------------------------------------------------------------
    exp07: dict[str, Any] = {}
    if args.run_rerank and (DEFAULT_BGE_ONNX_DIR / "model_int8.onnx").exists():
        # 최적 Hybrid 후보(EXP-06 최고점 or 기본 1.0/1.0 k60) 사용
        for max_tok in (384, 512):
            reranker = OnnxBgeReranker(model_dir=DEFAULT_BGE_ONNX_DIR, max_tokens=max_tok)
            for top_n in (4, 6, 8):
                reranked_by_qid: dict[str, list[GuidelineHit]] = {}
                lats: list[float] = []
                trunc_total = 0
                for q in questions:
                    if q.get("is_out_of_scope"):
                        continue
                    qid = q["query_id"]
                    cands = hybrid_base[qid][:top_n]
                    res = await reranker.rerank(q["query"], cands, limit=3)
                    reranked_by_qid[qid] = list(res.hits)
                    lats.append(res.latency_ms)
                    trunc_total += res.truncated_count
                metrics = _eval_rankings(questions, reranked_by_qid, lats, eval_top_k=3)
                metrics["rerank_truncated_passages"] = trunc_total
                exp07[f"top{top_n}_tok{max_tok}"] = metrics

    # ------------------------------------------------------------------
    # EXP-02a/02b & EXP-03 로컬 청킹·비용 산정
    # ------------------------------------------------------------------
    chunking_audit = _run_chunking_audit()

    return {
        "executed_at_utc": datetime.now(UTC).isoformat(),
        "openai_api_calls": 0,
        "openai_cost_usd": 0.0,
        "dense_cache_status": {
            "path": args.cached_dense_json,
            "candidate_depth": dense_depth,
            "has_query_vectors": False,
        },
        "exp01_baseline": exp01,
        "exp04_bm25_synonyms": exp04,
        "exp05_candidate_k_and_limit": exp05,
        "exp06_rrf_weights": exp06,
        "exp07_onnx_reranker": exp07,
        "exp02_03_chunking_and_cost_projection": chunking_audit,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="NutriSight RAG v0.5.3 실험 러너")
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--cached-dense-json", required=True)
    parser.add_argument("--run-rerank", action="store_true")
    parser.add_argument("--out-json", default="")
    args = parser.parse_args()

    result = asyncio.run(main_async(args))
    if args.out_json:
        out_path = Path(args.out_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
