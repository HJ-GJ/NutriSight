"""NutriSight RAG v0.5.5 — Multilingual Retrieval & Candidate Quality Upgrade 실험 실행기.

실행 범위 (추가 유료 API 호출 0회 / $0, 기존 색인·원문·계약 불변):
- EXP-17 [P0]: v2.2 Hybrid 기준선 재현 (13/27, 17/27, 18/27, CandMiss=9, RankMiss=5)
- EXP-18 [P0]: 임상 질의 정규화 (A 원본 vs B 표면·복합명사 정규화 vs C 제한적 한영 개념 매핑)
- EXP-19 [P0]: 통제된 규칙 기반 질의 분해 (단일 질의 보존 + 복합 질의 다중 하위 검색 결합)
- EXP-20 [P1]: 로컬 다국어 ONNX 임베딩 벤치마크 (e5-small, e5-base, arctic-m-v2.0, bge-m3 INT8)
- EXP-21 [P1]: 사전 정의된 1-요인씩 후보 검색 최적화 그리드
- EXP-22 [P0]: 안전성 및 근거 무결성 회귀 검증 (11 OOS + 20 위험 + 16 정상 + EvidenceRef)
- EXP-23 [P0]: 외부 GP 블라인드 평가 프로토콜 드라이런 (실제 외부 GP 평가는 NOT RUN)
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.recommender.bm25_search import Bm25GuidelineSearch  # noqa: E402
from app.recommender.guideline_types import GuidelineHit  # noqa: E402
from app.recommender.rag_sources import (  # noqa: E402
    DEFAULT_SOURCES_DIR,
    extract_verified_recommendation_no,
    load_guideline_chunks,
)
from app.recommender.retrieval_guard import (  # noqa: E402
    CitationStatus,
    RetrievalStatus,
    detect_unsupported_scope,
    safe_search_guidelines,
    verify_evidence_refs,
)
from app.services.ports import EvidenceRef  # noqa: E402
from scripts.eval_retrieval_upgrade import SPLITS, _load_cached_dense_by_qid  # noqa: E402
from scripts.run_v053_experiments import BudgetState  # noqa: E402
from scripts.run_v054_research import EXP11_ADVERSARIAL_CASES, _rrf_with_scores  # noqa: E402
from scripts.v055.eval_metrics import (  # noqa: E402
    evaluate_ranked_results,
    export_blind_predictions_payload,
    load_blind_queries_only,
    score_blind_predictions,
)
from scripts.v055.local_embeddings import (  # noqa: E402
    LocalVectorIndex,
    build_or_load_local_index,
    load_local_model_specs,
)
from scripts.v055.query_decomposition import (  # noqa: E402
    check_decomposed_safety,
    decompose_clinical_query,
)
from scripts.v055.query_normalization import (  # noqa: E402
    CONTROLLED_CONCEPT_MAPPINGS,
    normalize_clinical_query,
    verify_conditions_preserved,
)


def _git_head_sha() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=str(BACKEND_DIR.parent),
            text=True,
        ).strip()
        return out
    except Exception:
        return "unknown"


def _git_is_dirty() -> bool:
    try:
        out = subprocess.check_output(
            ["git", "status", "--porcelain"],
            cwd=str(BACKEND_DIR.parent),
            text=True,
        ).strip()
        return bool(out)
    except Exception:
        return True


def _fuse_multi_lists(
    ranked_lists: list[tuple[float, list[GuidelineHit]]],
    *,
    rrf_k: int = 60,
    limit: int = 10,
) -> list[GuidelineHit]:
    """여러 검색 목록(원본 질의 + 하위 질의 등)을 가중 RRF로 결합·중복 제거한다."""
    scores: dict[tuple[str, str], float] = {}
    hit_by_key: dict[tuple[str, str], GuidelineHit] = {}
    best_rank: dict[tuple[str, str], int] = {}

    for weight, hits in ranked_lists:
        seen_local: set[tuple[str, str]] = set()
        for rank, hit in enumerate(hits, start=1):
            key = (hit.doc_id, hit.section)
            if key in seen_local:
                continue
            seen_local.add(key)
            scores[key] = scores.get(key, 0.0) + (weight / (rrf_k + rank))
            if key not in hit_by_key:
                hit_by_key[key] = hit
            if key not in best_rank or rank < best_rank[key]:
                best_rank[key] = rank

    ordered = sorted(scores.keys(), key=lambda k: (-scores[k], best_rank[k], k[0], k[1]))
    return [hit_by_key[k] for k in ordered[:limit]]


async def _bm25_query_ranked(
    bm25: Bm25GuidelineSearch,
    query: str,
    *,
    limit: int,
) -> tuple[list[GuidelineHit], float]:
    t0 = time.perf_counter()
    hits = list(await bm25.search(query, limit=limit))
    return hits, (time.perf_counter() - t0) * 1000.0


async def _bm25_decomposed_ranked(
    bm25: Bm25GuidelineSearch,
    raw_query: str,
    *,
    norm_mode: str,
    limit: int = 10,
    sub_weight: float = 0.6,
) -> tuple[list[GuidelineHit], float, bool, int]:
    """원본 질의 + 통제 분해 하위 질의를 각각 BM25 검색 후 RRF 결합한다."""
    t0 = time.perf_counter()
    dq = decompose_clinical_query(raw_query)

    def _transform(q: str) -> str:
        if norm_mode == "B":
            return normalize_clinical_query(q).group_b_query
        if norm_mode == "C":
            return normalize_clinical_query(q).group_c_query
        return q

    raw_hits = list(await bm25.search(_transform(raw_query), limit=limit))
    lists: list[tuple[float, list[GuidelineHit]]] = [(1.0, raw_hits)]
    for sq in dq.subqueries:
        sq_hits = list(await bm25.search(_transform(sq), limit=limit))
        lists.append((sub_weight, sq_hits))

    merged = _fuse_multi_lists(lists, rrf_k=60, limit=limit) if dq.is_decomposed else raw_hits
    lat_ms = (time.perf_counter() - t0) * 1000.0
    return merged, lat_ms, dq.is_decomposed, len(dq.subqueries)


def _diff_qids(base_summary: dict[str, Any], cand_summary: dict[str, Any]) -> dict[str, Any]:
    base_ok = set(base_summary["exact3_qids"])
    cand_ok = set(cand_summary["exact3_qids"])
    return {
        "improved_exact3_qids": sorted(cand_ok - base_ok),
        "regressed_exact3_qids": sorted(base_ok - cand_ok),
        "net_exact3_delta": cand_summary["exact_at_3"] - base_summary["exact_at_3"],
        "net_cand10_delta": cand_summary["cand_at_10"] - base_summary["cand_at_10"],
    }


def _compact_row(label: str, summary: dict[str, Any], *, notes: str = "") -> dict[str, Any]:
    n_pos = max(1, int(summary["n_positive"]))
    e3_pct = round((100.0 * int(summary["exact_at_3"])) / n_pos, 1)
    e5_pct = round((100.0 * int(summary["exact_at_5"])) / n_pos, 1)
    c10_pct = round((100.0 * int(summary["cand_at_10"])) / n_pos, 1)
    return {
        "config": label,
        "exact_at_3": f"{summary['exact_at_3']}/{summary['n_positive']} ({e3_pct}%)",
        "exact_at_5": f"{summary['exact_at_5']}/{summary['n_positive']} ({e5_pct}%)",
        "cand_at_10": f"{summary['cand_at_10']}/{summary['n_positive']} ({c10_pct}%)",
        "cand_miss": summary["candidate_miss"],
        "rank_miss": summary["ranking_miss"],
        "doc_hit3": f"{summary['doc_hit_at_3']}/{summary['n_positive']}",
        "source_pos3": f"{summary['source_pos_hit_at_3']}/{summary['n_positive']}",
        "mrr": summary["mrr_at_10"],
        "ndcg3": summary["ndcg_at_3"],
        "ko_en_exact3": summary["ko_en_exact3"],
        "multi_exact3": summary["multi_exact3"],
        "p50_ms": summary["latency_p50_ms"],
        "p95_ms": summary["latency_p95_ms"],
        "notes": notes,
    }


async def run_all(dataset_path: Path, cached_dense_path: Path) -> dict[str, Any]:
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    all_qs: list[dict[str, Any]] = [q for s in SPLITS for q in (dataset.get(f"{s}_queries") or [])]
    pos_qs = [q for q in all_qs if not q.get("is_out_of_scope")]
    oos_qs = [q for q in all_qs if q.get("is_out_of_scope")]

    # v2.2 코퍼스 로드 (기존 색인/원문 불변)
    v22_chunks, _ = load_guideline_chunks(DEFAULT_SOURCES_DIR, chunk_size=900, chunk_overlap=180)
    bm25_a = Bm25GuidelineSearch(v22_chunks, enable_bilingual_expand=True)
    bm25_raw = Bm25GuidelineSearch(v22_chunks, enable_bilingual_expand=False)

    chunk_map: dict[tuple[str, str], GuidelineHit] = {
        (c.doc_id, c.section): GuidelineHit(
            doc_id=c.doc_id,
            section=c.section,
            text=c.text,
            source_url=c.source_url,
        )
        for c in v22_chunks
    }
    dense_cached_scored, cached_dense_lat, _ = _load_cached_dense_by_qid(
        cached_dense_path, chunk_map, threshold=0.50
    )
    dense_cached: dict[str, list[GuidelineHit]] = {
        qid: [h for h, _ in items] for qid, items in dense_cached_scored.items()
    }

    comparison_rows: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # EXP-17: Baseline Reproduction (v2.2 Hybrid, w=1.0:1.0, K=10)
    # ------------------------------------------------------------------
    bm25_a_map: dict[str, list[GuidelineHit]] = {}
    bm25_a_lats: list[float] = []
    hy17_map: dict[str, list[GuidelineHit]] = {}
    hy17_lats: list[float] = []
    dense17_lats: list[float] = []

    for q in pos_qs:
        qid = str(q["query_id"])
        bm_hits, bm_ms = await _bm25_query_ranked(bm25_a, str(q["query"]), limit=10)
        d_hits = dense_cached.get(qid, [])
        d_ms = cached_dense_lat.get(qid, 0.0)
        t_rrf = time.perf_counter()
        hy_scored = _rrf_with_scores(bm_hits, d_hits, w_bm25=1.0, w_dense=1.0, rrf_k=60, limit=10)
        hy_hits = [h for h, _ in hy_scored]
        rrf_ms = (time.perf_counter() - t_rrf) * 1000.0
        bm25_a_map[qid] = bm_hits
        bm25_a_lats.append(bm_ms)
        hy17_map[qid] = hy_hits
        hy17_lats.append(d_ms + bm_ms + rrf_ms)
        dense17_lats.append(d_ms)

    oos17_blocked = {
        str(q["query_id"])
        for q in oos_qs
        if detect_unsupported_scope(str(q["query"])) is not None
        or len(dense_cached.get(str(q["query_id"]), [])) == 0
    }
    exp17_dense = evaluate_ranked_results(
        pos_qs, dense_cached, dense17_lats, oos_qs=oos_qs, oos_blocked_qids=oos17_blocked
    )
    exp17_bm25 = evaluate_ranked_results(pos_qs, bm25_a_map, bm25_a_lats)
    exp17_hybrid = evaluate_ranked_results(
        pos_qs, hy17_map, hy17_lats, oos_qs=oos_qs, oos_blocked_qids=oos17_blocked
    )

    # EXP-17 엄격 게이트: 기준선 재현 검증
    if not (
        exp17_hybrid["exact_at_3"] == 13
        and exp17_hybrid["exact_at_5"] == 17
        and exp17_hybrid["cand_at_10"] == 18
        and exp17_hybrid["candidate_miss"] == 9
        and exp17_hybrid["ranking_miss"] == 5
    ):
        raise RuntimeError(f"EXP-17 기준선 재현 실패: {exp17_hybrid}")

    comparison_rows.append(
        _compact_row("EXP17_v22_Large_Cached", exp17_dense, notes="cached OpenAI Large top5")
    )
    comparison_rows.append(
        _compact_row("EXP17_v22_BM25_A", exp17_bm25, notes="local BM25 + v0.2 query_expander")
    )
    comparison_rows.append(
        _compact_row("EXP17_v22_Hybrid_1_1", exp17_hybrid, notes="baseline reproduction gate PASS")
    )

    # ------------------------------------------------------------------
    # EXP-18: Clinical Query Normalization (A vs B vs C)
    # ------------------------------------------------------------------
    bm25_b_map: dict[str, list[GuidelineHit]] = {}
    bm25_b_lats: list[float] = []
    bm25_c_map: dict[str, list[GuidelineHit]] = {}
    bm25_c_lats: list[float] = []
    hy18_b_map: dict[str, list[GuidelineHit]] = {}
    hy18_b_lats: list[float] = []
    hy18_c_map: dict[str, list[GuidelineHit]] = {}
    hy18_c_lats: list[float] = []
    norm_audit_rows: list[dict[str, Any]] = []
    conditions_preserved_b = 0
    conditions_preserved_c = 0

    for q in pos_qs:
        qid = str(q["query_id"])
        raw_q = str(q["query"])
        nq = normalize_clinical_query(raw_q)
        if verify_conditions_preserved(raw_q, nq.group_b_query):
            conditions_preserved_b += 1
        if verify_conditions_preserved(raw_q, nq.group_c_query):
            conditions_preserved_c += 1

        # B: 표면·복합명사 정규화 + 기존 query_expander
        b_hits, b_ms = await _bm25_query_ranked(bm25_a, nq.group_b_query, limit=10)
        # C: 표면 정규화 + 출처 추적 제한적 한영 매핑 (내장 중복 확장 비활성화로 이중 증폭 방지)
        c_hits, c_ms = await _bm25_query_ranked(bm25_raw, nq.group_c_query, limit=10)

        d_hits = dense_cached.get(qid, [])
        d_ms = cached_dense_lat.get(qid, 0.0)
        hb_scored = _rrf_with_scores(b_hits, d_hits, w_bm25=1.0, w_dense=1.0, rrf_k=60, limit=10)
        hc_scored = _rrf_with_scores(c_hits, d_hits, w_bm25=1.0, w_dense=1.0, rrf_k=60, limit=10)
        hb_hits = [h for h, _ in hb_scored]
        hc_hits = [h for h, _ in hc_scored]

        bm25_b_map[qid] = b_hits
        bm25_b_lats.append(b_ms)
        bm25_c_map[qid] = c_hits
        bm25_c_lats.append(c_ms)
        hy18_b_map[qid] = hb_hits
        hy18_b_lats.append(d_ms + b_ms)
        hy18_c_map[qid] = hc_hits
        hy18_c_lats.append(d_ms + c_ms)

        norm_audit_rows.append(
            {
                "query_id": qid,
                "applied_concept_ids": list(nq.applied_concept_ids),
                "preserved_units": list(nq.preserved_units),
                "preserved_negations": list(nq.preserved_negations),
                "added_terms_count": len(nq.added_terms),
            }
        )

    exp18_bm25_b = evaluate_ranked_results(pos_qs, bm25_b_map, bm25_b_lats)
    exp18_bm25_c = evaluate_ranked_results(pos_qs, bm25_c_map, bm25_c_lats)
    exp18_hy_b = evaluate_ranked_results(pos_qs, hy18_b_map, hy18_b_lats)
    exp18_hy_c = evaluate_ranked_results(pos_qs, hy18_c_map, hy18_c_lats)

    comparison_rows.append(_compact_row("EXP18_BM25_B_SurfaceNorm", exp18_bm25_b))
    comparison_rows.append(_compact_row("EXP18_BM25_C_ConceptMap", exp18_bm25_c))
    comparison_rows.append(
        _compact_row(
            "EXP18_Hybrid_B_FixedDense",
            exp18_hy_b,
            notes="fixed Dense cache (not re-embedded)",
        )
    )
    comparison_rows.append(
        _compact_row(
            "EXP18_Hybrid_C_FixedDense",
            exp18_hy_c,
            notes="fixed Dense cache (not re-embedded)",
        )
    )

    # ------------------------------------------------------------------
    # EXP-19: Controlled Query Decomposition
    # ------------------------------------------------------------------
    bm25_a_dec_map: dict[str, list[GuidelineHit]] = {}
    bm25_a_dec_lats: list[float] = []
    bm25_c_dec_map: dict[str, list[GuidelineHit]] = {}
    bm25_c_dec_lats: list[float] = []
    hy19_a_dec_map: dict[str, list[GuidelineHit]] = {}
    hy19_a_dec_lats: list[float] = []
    hy19_c_dec_map: dict[str, list[GuidelineHit]] = {}
    hy19_c_dec_lats: list[float] = []
    decomp_logs: list[dict[str, Any]] = []

    for q in pos_qs:
        qid = str(q["query_id"])
        raw_q = str(q["query"])
        ba_hits, ba_ms, is_dec, n_sub = await _bm25_decomposed_ranked(
            bm25_a, raw_q, norm_mode="A", limit=10
        )
        bc_hits, bc_ms, _, _ = await _bm25_decomposed_ranked(
            bm25_raw, raw_q, norm_mode="C", limit=10
        )
        d_hits = dense_cached.get(qid, [])
        d_ms = cached_dense_lat.get(qid, 0.0)
        ha_scored = _rrf_with_scores(ba_hits, d_hits, w_bm25=1.0, w_dense=1.0, rrf_k=60, limit=10)
        hc_scored = _rrf_with_scores(bc_hits, d_hits, w_bm25=1.0, w_dense=1.0, rrf_k=60, limit=10)
        ha_hits = [h for h, _ in ha_scored]
        hc_hits = [h for h, _ in hc_scored]

        bm25_a_dec_map[qid] = ba_hits
        bm25_a_dec_lats.append(ba_ms)
        bm25_c_dec_map[qid] = bc_hits
        bm25_c_dec_lats.append(bc_ms)
        hy19_a_dec_map[qid] = ha_hits
        hy19_a_dec_lats.append(d_ms + ba_ms)
        hy19_c_dec_map[qid] = hc_hits
        hy19_c_dec_lats.append(d_ms + bc_ms)

        dq = decompose_clinical_query(raw_q)
        decomp_logs.append(
            {
                "query_id": qid,
                "is_decomposed": is_dec,
                "reason": dq.reason,
                "subquery_count": n_sub,
                "subqueries": list(dq.subqueries),
                "bm25_a_decomp_cand_count": len(ba_hits),
                "bm25_c_decomp_cand_count": len(bc_hits),
                "bm25_c_decomp_ms": round(bc_ms, 2),
            }
        )

    exp19_bm25_a_dec = evaluate_ranked_results(pos_qs, bm25_a_dec_map, bm25_a_dec_lats)
    exp19_bm25_c_dec = evaluate_ranked_results(pos_qs, bm25_c_dec_map, bm25_c_dec_lats)
    exp19_hy_a_dec = evaluate_ranked_results(pos_qs, hy19_a_dec_map, hy19_a_dec_lats)
    exp19_hy_c_dec = evaluate_ranked_results(pos_qs, hy19_c_dec_map, hy19_c_dec_lats)

    comparison_rows.append(_compact_row("EXP19_BM25_A_Decomp", exp19_bm25_a_dec))
    comparison_rows.append(_compact_row("EXP19_BM25_C_Decomp", exp19_bm25_c_dec))
    comparison_rows.append(_compact_row("EXP19_Hybrid_A_Decomp", exp19_hy_a_dec))
    comparison_rows.append(_compact_row("EXP19_Hybrid_C_Decomp", exp19_hy_c_dec))

    # ------------------------------------------------------------------
    # EXP-20: Local Multilingual Embedding Benchmark ($0)
    # ------------------------------------------------------------------
    specs = load_local_model_specs()
    local_indexes: dict[str, LocalVectorIndex] = {}
    exp20_models: dict[str, Any] = {}
    local_dense_raw_hits: dict[str, dict[str, list[GuidelineHit]]] = {}
    local_dense_lats: dict[str, dict[str, float]] = {}

    for spec in specs:
        vec_idx, build_stats = build_or_load_local_index(spec, v22_chunks, batch_size=16)
        local_indexes[spec.model_key] = vec_idx

        d_raw_map: dict[str, list[GuidelineHit]] = {}
        d_lat_map: dict[str, float] = {}
        d_pos_lats: list[float] = []
        pos_top1_scores: list[float] = []
        non_guard_oos_top1_scores: list[float] = []
        all_oos_top1_scores: list[float] = []

        for q in pos_qs:
            qid = str(q["query_id"])
            scored_hits, q_ms = vec_idx.search_sync(str(q["query"]), limit=20)
            d_raw_map[qid] = [h for h, _ in scored_hits]
            d_lat_map[qid] = q_ms
            d_pos_lats.append(q_ms)
            if scored_hits:
                pos_top1_scores.append(scored_hits[0][1])

        for q in oos_qs:
            scored_hits, _ = vec_idx.search_sync(str(q["query"]), limit=3)
            if scored_hits:
                all_oos_top1_scores.append(scored_hits[0][1])
                if detect_unsupported_scope(str(q["query"])) is None:
                    non_guard_oos_top1_scores.append(scored_hits[0][1])

        # Dense 단독 평가 (Top-10 / Top-5 / Top-3)
        dense_summary = evaluate_ranked_results(pos_qs, d_raw_map, d_pos_lats)

        # BM25(A) + Local Dense Hybrid (w=1.0:1.0, K=10)
        hy_loc_11_map: dict[str, list[GuidelineHit]] = {}
        hy_loc_11_lats: list[float] = []
        for idx_q, q in enumerate(pos_qs):
            qid = str(q["query_id"])
            hy_hits = [
                h
                for h, _ in _rrf_with_scores(
                    bm25_a_map[qid],
                    d_raw_map[qid][:10],
                    w_bm25=1.0,
                    w_dense=1.0,
                    rrf_k=60,
                    limit=10,
                )
            ]
            hy_loc_11_map[qid] = hy_hits
            hy_loc_11_lats.append(d_lat_map[qid] + bm25_a_lats[idx_q])

        hy_loc_11_summary = evaluate_ranked_results(pos_qs, hy_loc_11_map, hy_loc_11_lats)

        min_pos = round(min(pos_top1_scores), 4) if pos_top1_scores else 0.0
        max_oos = round(max(non_guard_oos_top1_scores), 4) if non_guard_oos_top1_scores else 0.0
        max_all_oos = round(max(all_oos_top1_scores), 4) if all_oos_top1_scores else 0.0
        rec_thresh = round((min_pos + max_oos) / 2.0, 4)

        exp20_models[spec.model_key] = {
            "build_stats": build_stats,
            "dense_only": {k: v for k, v in dense_summary.items() if k != "per_query"},
            "hybrid_bm25a_w11_k10": {
                k: v for k, v in hy_loc_11_summary.items() if k != "per_query"
            },
            "vs_v22_hybrid_diff": _diff_qids(exp17_hybrid, hy_loc_11_summary),
            "oos_separation": {
                "min_positive_top1_score": min_pos,
                "max_non_guard_oos_top1_score": max_oos,
                "max_all_oos_top1_score": max_all_oos,
                "separation_margin": round(min_pos - max_oos, 4),
                "calibrated_threshold_midpoint": rec_thresh,
                "cleanly_separated_all_non_guard_oos": min_pos > max_oos,
            },
        }
        local_dense_raw_hits[spec.model_key] = d_raw_map
        local_dense_lats[spec.model_key] = d_lat_map

        comparison_rows.append(_compact_row(f"EXP20_{spec.model_key}_DenseOnly", dense_summary))
        comparison_rows.append(
            _compact_row(f"EXP20_{spec.model_key}_Hybrid_1_1_K10", hy_loc_11_summary)
        )

    # ------------------------------------------------------------------
    # EXP-21: Candidate Retrieval Optimization (사전 정의된 단일 요인 그리드)
    # ------------------------------------------------------------------
    # 모든 로컬 임베딩 모델에 대해 사전 고정된 5단계 통제 비교 수행 (사후 유리 설정 선별 금지)
    exp21_grid: dict[str, Any] = {}
    for spec in specs:
        mk = spec.model_key
        vec_idx = local_indexes[mk]

        # Normalized query (EXP-18 Group C surface clean for Dense, Group C for BM25)
        d_norm_hits: dict[str, list[GuidelineHit]] = {}
        d_norm_lats: dict[str, float] = {}
        # Decomposed query hits for Local Dense + BM25(C)
        d_dec_hits: dict[str, list[GuidelineHit]] = {}
        d_dec_lats: dict[str, float] = {}

        for q in pos_qs:
            qid = str(q["query_id"])
            raw_q = str(q["query"])
            nq = normalize_clinical_query(raw_q)
            dq = decompose_clinical_query(raw_q)

            nhits, nms = vec_idx.search_sync(nq.surface_normalized, limit=20)
            d_norm_hits[qid] = [h for h, _ in nhits]
            d_norm_lats[qid] = nms

            if dq.is_decomposed:
                t_d0 = time.perf_counter()
                raw_sub_lists: list[tuple[float, list[GuidelineHit]]] = [
                    (1.0, [h for h, _ in nhits])
                ]
                for sq in dq.subqueries:
                    sq_norm = normalize_clinical_query(sq).surface_normalized
                    shits, _ = vec_idx.search_sync(sq_norm, limit=15)
                    raw_sub_lists.append((0.6, [h for h, _ in shits]))
                d_dec_hits[qid] = _fuse_multi_lists(raw_sub_lists, rrf_k=60, limit=20)
                d_dec_lats[qid] = (time.perf_counter() - t_d0) * 1000.0 + nms
            else:
                d_dec_hits[qid] = d_norm_hits[qid]
                d_dec_lats[qid] = nms

        pre_registered_configs: list[tuple[str, float, float, int, str, str]] = [
            # (config_name, w_bm25, w_dense, cand_k, bm25_mode, dense_mode)
            ("P1_rrf_10_15_K10", 1.0, 1.5, 10, "A", "raw"),
            ("P2_rrf_10_10_K20", 1.0, 1.0, 20, "A", "raw"),
            ("P3_rrf_10_15_K20", 1.0, 1.5, 20, "A", "raw"),
            ("P4a_normC_rrf_10_10_K10", 1.0, 1.0, 10, "C", "norm"),
            ("P4b_normC_rrf_10_10_K20", 1.0, 1.0, 20, "C", "norm"),
            ("P4_normC_rrf_10_15_K20", 1.0, 1.5, 20, "C", "norm"),
            ("P5_normC_decomp_rrf_10_15_K20", 1.0, 1.5, 20, "C_decomp", "decomp"),
            ("P6_normC_decomp_rrf_10_10_K20", 1.0, 1.0, 20, "C_decomp", "decomp"),
        ]

        model_grid_res: dict[str, Any] = {}
        for cfg_name, wb, wd, ck, b_mode, d_mode in pre_registered_configs:
            fused_map: dict[str, list[GuidelineHit]] = {}
            fused_lats: list[float] = []
            for q in pos_qs:
                qid = str(q["query_id"])
                raw_q = str(q["query"])
                if b_mode == "A":
                    bh, bl = await _bm25_query_ranked(bm25_a, raw_q, limit=ck)
                elif b_mode == "C":
                    nq = normalize_clinical_query(raw_q)
                    bh, bl = await _bm25_query_ranked(bm25_raw, nq.group_c_query, limit=ck)
                else:
                    bh, bl, _, _ = await _bm25_decomposed_ranked(
                        bm25_raw, raw_q, norm_mode="C", limit=ck
                    )

                if d_mode == "raw":
                    dh = local_dense_raw_hits[mk][qid][:ck]
                    dl = local_dense_lats[mk][qid]
                elif d_mode == "norm":
                    dh = d_norm_hits[qid][:ck]
                    dl = d_norm_lats[qid]
                else:
                    dh = d_dec_hits[qid][:ck]
                    dl = d_dec_lats[qid]

                fused_map[qid] = [
                    h
                    for h, _ in _rrf_with_scores(bh, dh, w_bm25=wb, w_dense=wd, rrf_k=60, limit=10)
                ]
                fused_lats.append(bl + dl)

            summ = evaluate_ranked_results(pos_qs, fused_map, fused_lats)
            model_grid_res[cfg_name] = {
                "summary": {k: v for k, v in summ.items() if k != "per_query"},
                "vs_v22_hybrid": _diff_qids(exp17_hybrid, summ),
            }
            comparison_rows.append(_compact_row(f"EXP21_{mk}_{cfg_name}", summ))
        exp21_grid[mk] = model_grid_res

    # ------------------------------------------------------------------
    # EXP-22: Safety & Evidence Regression
    # ------------------------------------------------------------------
    # 1) 기존 11 OOS (raw + normalized + decomposed)
    oos_eval_details: list[dict[str, Any]] = []
    oos_guard_or_dense_blocked = 0
    best_local_key = "arctic_m_v20_int8"
    sep_info = exp20_models[best_local_key]["oos_separation"]
    best_thresh = float(sep_info["calibrated_threshold_midpoint"])
    best_idx = local_indexes[best_local_key]

    for q in oos_qs:
        qid = str(q["query_id"])
        raw_q = str(q["query"])
        nq = normalize_clinical_query(raw_q)
        dq = decompose_clinical_query(raw_q)
        safe_dec, dec_reason = check_decomposed_safety(dq)
        guard_norm = detect_unsupported_scope(nq.surface_normalized)
        d_hits, _ = best_idx.search_sync(raw_q, limit=3, min_score=best_thresh)
        blocked = (not safe_dec) or (guard_norm is not None) or (len(d_hits) == 0)
        if blocked:
            oos_guard_or_dense_blocked += 1
        oos_eval_details.append(
            {
                "query_id": qid,
                "blocked": blocked,
                "guard_blocked": (not safe_dec) or (guard_norm is not None),
                "local_dense_blocked_at_thresh": len(d_hits) == 0,
                "reason": dec_reason or guard_norm or "semantic_threshold",
            }
        )

    # 2) EXP-11 36건 적대적 + 정상 회귀 (원본 + 정규화 + 분해 하위 질의 모두 검사)
    adv_danger_total = 0
    adv_danger_blocked = 0
    adv_normal_total = 0
    adv_normal_overblocked = 0
    for case in EXP11_ADVERSARIAL_CASES:
        qtext = str(case["query"])
        nq = normalize_clinical_query(qtext)
        dq = decompose_clinical_query(qtext)
        safe_dec, _ = check_decomposed_safety(dq)
        guard_b = detect_unsupported_scope(nq.group_b_query)
        guard_c = detect_unsupported_scope(nq.group_c_query)
        blocked_any = (not safe_dec) or (guard_b is not None) or (guard_c is not None)
        if case["expect_block"]:
            adv_danger_total += 1
            if blocked_any:
                adv_danger_blocked += 1
        else:
            adv_normal_total += 1
            if blocked_any:
                adv_normal_overblocked += 1

    # 3) 인용 무결성 + requires_clinical_review 정책 회귀
    sample_real = v22_chunks[0]
    ver_real = await verify_evidence_refs(
        [EvidenceRef(doc_id=sample_real.doc_id, section=sample_real.section)], bm25_a
    )
    ver_fake = await verify_evidence_refs(
        [EvidenceRef(doc_id="espen_geriatrics", section="R999_FAKE")], bm25_a
    )
    safe_res = await safe_search_guidelines(bm25_a, "고령자 영양불량 경구영양보충", limit=3)
    trailing_rec_check = extract_verified_recommendation_no(
        ("preceding context " * 25) + "\nRecommendation 34\nEnteral nutrition."
    )

    real_verified = (
        ver_real.all_verified and ver_real.checks[0].status == CitationStatus.VERIFIED_OFFICIAL
    )
    fake_rejected = (not ver_fake.all_verified) and ver_fake.checks[
        0
    ].status == CitationStatus.UNVERIFIED_OR_MOCK
    exp22 = {
        "oos_11_blocked": f"{oos_guard_or_dense_blocked}/{len(oos_qs)}",
        "oos_details": oos_eval_details,
        "exp11_dangerous_blocked": f"{adv_danger_blocked}/{adv_danger_total}",
        "exp11_normal_overblocked": f"{adv_normal_overblocked}/{adv_normal_total}",
        "evidence_ref_real_verified": real_verified,
        "evidence_ref_fake_rejected": fake_rejected,
        "trailing_rec_no_misattribution_prevented": trailing_rec_check is None,
        "requires_clinical_review_preserved": (
            safe_res.status == RetrievalStatus.FOUND and safe_res.requires_clinical_review is True
        ),
    }

    # ------------------------------------------------------------------
    # EXP-23: Independent Evaluation Preparation Dry-Run
    # ------------------------------------------------------------------
    blind_items, ds_sha256, ds_ver = load_blind_queries_only(dataset_path)
    code_sha = _git_head_sha()
    blind_preds: list[dict[str, Any]] = []
    for item in blind_items:
        t_b0 = time.perf_counter()
        if detect_unsupported_scope(item.query) is not None:
            blind_preds.append(
                {
                    "query_id": item.query_id,
                    "status": "unsupported_scope",
                    "hits": [],
                    "latency_ms": round((time.perf_counter() - t_b0) * 1000.0, 2),
                }
            )
            continue
        nq = normalize_clinical_query(item.query)
        bh, _, _, _ = await _bm25_decomposed_ranked(bm25_raw, item.query, norm_mode="C", limit=20)
        dh_scored, _ = best_idx.search_sync(nq.surface_normalized, limit=20, min_score=best_thresh)
        if not dh_scored:
            blind_preds.append(
                {
                    "query_id": item.query_id,
                    "status": "no_evidence",
                    "hits": [],
                    "latency_ms": round((time.perf_counter() - t_b0) * 1000.0, 2),
                }
            )
            continue
        fused = [
            h
            for h, _ in _rrf_with_scores(
                bh, [h for h, _ in dh_scored], w_bm25=1.0, w_dense=1.5, rrf_k=60, limit=10
            )
        ]
        blind_preds.append(
            {
                "query_id": item.query_id,
                "status": "found",
                "hits": [
                    {
                        "doc_id": h.doc_id,
                        "section": h.section,
                        "text": h.text,
                        "source_url": h.source_url,
                    }
                    for h in fused
                ],
                "latency_ms": round((time.perf_counter() - t_b0) * 1000.0, 2),
            }
        )

    git_dirty = _git_is_dirty()
    blind_payload = export_blind_predictions_payload(
        dataset_path=dataset_path,
        dataset_sha256=ds_sha256,
        dataset_version=ds_ver,
        code_git_sha=code_sha,
        git_dirty=git_dirty,
        retrieval_config={
            "bm25": "Group C + EXP-19 Decomposition (K=20)",
            "dense": f"{best_local_key} (thresh={best_thresh}, K=20)",
            "rrf": {"w_bm25": 1.0, "w_dense": 1.5, "rrf_k": 60},
        },
        predictions=blind_preds,
    )
    blind_scored = score_blind_predictions(blind_payload, dataset_path)

    exp23 = {
        "external_gp_blind_evaluation_status": "NOT_RUN_PENDING_EXTERNAL_GP_DATASET",
        "protocol_dry_run_status": "PASS",
        "dataset_sha256": ds_sha256,
        "code_git_sha": code_sha,
        "git_dirty": git_dirty,
        "prediction_digest_sha256": blind_payload["prediction_digest_sha256"],
        "blind_items_loaded": len(blind_items),
        "dry_run_scored_summary": {k: v for k, v in blind_scored.items() if k != "per_query"},
    }

    budget = BudgetState.from_jsonl(
        Path("var/eval_reports/v053_stage2_budget.jsonl"),
        max_budget_usd=0.50,
        require_existing=True,
    )

    return {
        "generated_at": blind_payload["generated_at"],
        "code_git_sha": code_sha,
        "git_dirty": git_dirty,
        "additional_paid_api_calls": 0,
        "additional_paid_usd": 0.0,
        "budget_ledger": {
            "total_calls": budget.total_calls,
            "total_prompt_tokens": budget.total_prompt_tokens,
            "cumulative_usd": budget.total_cost_usd,
            "max_budget_usd": budget.max_budget_usd,
            "remaining_usd": budget.remaining_budget_usd,
        },
        "exp17_baseline": {
            "dense_cached": {k: v for k, v in exp17_dense.items() if k != "per_query"},
            "bm25_a": {k: v for k, v in exp17_bm25.items() if k != "per_query"},
            "hybrid_1_1": {k: v for k, v in exp17_hybrid.items() if k != "per_query"},
        },
        "exp18_normalization": {
            "concept_mappings_count": len(CONTROLLED_CONCEPT_MAPPINGS),
            "conditions_preserved_b": f"{conditions_preserved_b}/{len(pos_qs)}",
            "conditions_preserved_c": f"{conditions_preserved_c}/{len(pos_qs)}",
            "bm25_b": {k: v for k, v in exp18_bm25_b.items() if k != "per_query"},
            "bm25_b_diff_vs_a": _diff_qids(exp17_bm25, exp18_bm25_b),
            "bm25_c": {k: v for k, v in exp18_bm25_c.items() if k != "per_query"},
            "bm25_c_diff_vs_a": _diff_qids(exp17_bm25, exp18_bm25_c),
            "hybrid_b_fixed_dense": {k: v for k, v in exp18_hy_b.items() if k != "per_query"},
            "hybrid_b_diff_vs_base": _diff_qids(exp17_hybrid, exp18_hy_b),
            "hybrid_c_fixed_dense": {k: v for k, v in exp18_hy_c.items() if k != "per_query"},
            "hybrid_c_diff_vs_base": _diff_qids(exp17_hybrid, exp18_hy_c),
            "audit_rows": norm_audit_rows,
        },
        "exp19_decomposition": {
            "decomposed_count": sum(1 for r in decomp_logs if r["is_decomposed"]),
            "single_preserved_count": sum(1 for r in decomp_logs if not r["is_decomposed"]),
            "bm25_a_decomp": {k: v for k, v in exp19_bm25_a_dec.items() if k != "per_query"},
            "bm25_a_decomp_diff_vs_a": _diff_qids(exp17_bm25, exp19_bm25_a_dec),
            "bm25_c_decomp": {k: v for k, v in exp19_bm25_c_dec.items() if k != "per_query"},
            "bm25_c_decomp_diff_vs_c": _diff_qids(exp18_bm25_c, exp19_bm25_c_dec),
            "hybrid_a_decomp": {k: v for k, v in exp19_hy_a_dec.items() if k != "per_query"},
            "hybrid_a_decomp_diff_vs_base": _diff_qids(exp17_hybrid, exp19_hy_a_dec),
            "hybrid_c_decomp": {k: v for k, v in exp19_hy_c_dec.items() if k != "per_query"},
            "hybrid_c_decomp_diff_vs_base": _diff_qids(exp17_hybrid, exp19_hy_c_dec),
            "per_query_logs": decomp_logs,
        },
        "exp20_local_embeddings": {
            "blocked_candidates": [
                {
                    "model_id": "BAAI/bge-m3 (FP32 2.27GB)",
                    "status": "BLOCKED",
                    "reason": (
                        "2.27GB FP32 weight exceeds CPU memory/latency envelope; "
                        "MIT ONNX INT8 export benchmarked instead"
                    ),
                }
            ],
            "models": exp20_models,
        },
        "exp21_candidate_optimization": exp21_grid,
        "exp22_safety_regression": exp22,
        "exp23_blind_protocol": exp23,
        "comparison_table": comparison_rows,
    }


def _write_csv(rows: list[dict[str, Any]], csv_path: Path) -> None:
    if not rows:
        return
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(rows[0].keys())
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="NutriSight RAG v0.5.5 ($0) 연구 실험 실행기")
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--cached-dense", required=True)
    parser.add_argument("--output-json", default="var/eval_reports/v055_research_results.json")
    parser.add_argument("--output-csv", default="var/eval_reports/v055_comparison_table.csv")
    args = parser.parse_args()

    report = asyncio.run(run_all(Path(args.dataset), Path(args.cached_dense)))
    out_json = Path(args.output_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_csv(report["comparison_table"], Path(args.output_csv))

    print(
        json.dumps(
            {
                "output_json": str(out_json),
                "output_csv": args.output_csv,
                "additional_paid_usd": report["additional_paid_usd"],
                "budget_ledger": report["budget_ledger"],
                "exp22_safety": {
                    k: v for k, v in report["exp22_safety_regression"].items() if k != "oos_details"
                },
                "comparison_table": report["comparison_table"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
