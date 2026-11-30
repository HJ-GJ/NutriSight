"""NutriSight RAG v0.5.6 — Local Context-Aware Retrieval Upgrade 실험 실행기.

실행 범위 (추가 유료 API 호출 0회 / $0, 기존 색인·원문·계약 불변):
- EXP-24 [P0]: 4개 기준선 재현 및 원문 위치+스팬 공통 평가 규격(UnifiedSpanLocationContract) 검증
- EXP-25 [P0]: Parent-Child(400/80 -> 750/150) + 로컬 ONNX 임베딩(BGE-M3 / Arctic) 통합
- EXP-26 [P0]: 통제된 5-Arm Ablation (A v2.2 -> B +PC -> C +Norm -> D +PC+Norm -> E +Decomp)
- EXP-27 [P0]: CAL-06·CM-15(NS09-A) 회귀 회복 및 잔여 실패 10건 전수 분석
- EXP-28 [P1]: Child 청크 크기(300/60, 400/80, 500/100) 최적화 (시간/정확도 균형)
- EXP-29 [P1]: 독립 서브프로세스 기반 BGE-M3 vs Arctic 런타임 자원·지연 벤치마크
- EXP-30 [P0]: 11 OOS + EXP-11(20/20, 0/16) + 정규화·분해·EvidenceRef·보수적 실패 상태 회귀 검증
- EXP-31 [P0]: 최종 후보 매니페스트 동결 및 외부 GP 블라인드 평가 준비(`READY / NOT RUN`)
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.recommender.bm25_search import Bm25GuidelineSearch  # noqa: E402
from app.recommender.guideline_types import GuidelineHit  # noqa: E402
from app.recommender.rag_sources import (  # noqa: E402
    DEFAULT_MANIFEST_PATH,
    DEFAULT_SOURCES_DIR,
    GuidelineChunk,
    audit_source_manifest,
    extract_verified_recommendation_no,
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
from scripts.v055.local_embeddings import (  # noqa: E402
    DEFAULT_EXP_V055_DIR,
    LocalModelSpec,
    LocalVectorIndex,
    OnnxMultilingualEmbedder,
    build_or_load_local_index,
    load_local_model_specs,
)
from scripts.v055.query_decomposition import (  # noqa: E402
    check_decomposed_safety,
    decompose_clinical_query,
)
from scripts.v055.query_normalization import (  # noqa: E402
    normalize_clinical_query as normalize_clinical_query_v055,
)
from scripts.v056.chunking_pipeline import (  # noqa: E402
    ParentChildCorpus,
    audit_parent_restoration,
    build_chunks_from_units,
    build_parent_child_corpus,
    load_or_cache_source_units,
    restore_dedup_parents,
)
from scripts.v056.eval_contract import (  # noqa: E402
    QueryEvalContract,
    build_unified_contracts,
    evaluate_with_contract,
)
from scripts.v056.frozen_eval import build_frozen_candidate_manifest  # noqa: E402
from scripts.v056.query_normalization_v056 import (  # noqa: E402
    NORMALIZATION_VERSION,
    normalize_clinical_query_v056,
    v056_rules_digest,
    verify_conditions_preserved,
)
from scripts.v056.resource_bench import benchmark_model_isolated  # noqa: E402

DEFAULT_V056_VAR_DIR = BACKEND_DIR / "var" / "exp_v056"
DEFAULT_EVAL_REPORTS_DIR = BACKEND_DIR / "var" / "eval_reports"
DEFAULT_V055_EMB_DIR = DEFAULT_EXP_V055_DIR / "embeddings"
DEFAULT_V056_EMB_DIR = DEFAULT_V056_VAR_DIR / "embeddings"


def _fuse_multi_lists(
    ranked_lists: Sequence[tuple[float, Sequence[GuidelineHit]]],
    *,
    rrf_k: int = 60,
    limit: int = 20,
) -> list[GuidelineHit]:
    scores: dict[tuple[str, str], float] = {}
    hits_by_key: dict[tuple[str, str], GuidelineHit] = {}
    for weight, items in ranked_lists:
        for rank, h in enumerate(items, start=1):
            key = (h.doc_id, h.section)
            hits_by_key.setdefault(key, h)
            scores[key] = scores.get(key, 0.0) + (weight / float(rrf_k + rank))
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return [hits_by_key[k] for k, _ in ordered[:limit]]


def _load_readonly_v055_index(
    spec: LocalModelSpec,
    v22_chunks: Sequence[GuidelineChunk],
    *,
    v055_emb_dir: Path = DEFAULT_V055_EMB_DIR,
) -> LocalVectorIndex:
    """기존 v0.5.5 `.npz` 캐시를 수정/삭제 없이 읽기 전용으로 로드한다."""
    cache_path = v055_emb_dir / f"{spec.model_key}_v22.npz"
    if not cache_path.exists():
        raise FileNotFoundError(f"v0.5.5 embedding cache missing: {cache_path}")
    embedder = OnnxMultilingualEmbedder(spec, intra_op_num_threads=2)
    embedder.ensure_loaded()
    data = np.load(cache_path, allow_pickle=False)
    vecs = np.asarray(data["vectors"], dtype=np.float32)
    if vecs.shape != (len(v22_chunks), spec.dimension):
        raise ValueError(
            f"v0.5.5 cache shape mismatch for {spec.model_key}: "
            f"{vecs.shape} != ({len(v22_chunks)}, {spec.dimension})"
        )
    return LocalVectorIndex(embedder=embedder, chunks=list(v22_chunks), chunk_vectors=vecs)


async def _bm25_ranked(
    bm25: Bm25GuidelineSearch,
    query_text: str,
    *,
    limit: int = 10,
) -> tuple[list[GuidelineHit], float]:
    t0 = time.perf_counter()
    hits = list(await bm25.search(query_text, limit=limit))
    return hits, (time.perf_counter() - t0) * 1000.0


def _bm25_query_text(raw_query: str, bm25_mode: str) -> str:
    if bm25_mode == "raw":
        return raw_query
    if bm25_mode == "c_v055":
        return normalize_clinical_query_v055(raw_query).group_c_query
    if bm25_mode == "c_v056":
        return normalize_clinical_query_v056(raw_query).group_c_query
    raise ValueError(f"Unknown bm25_mode: {bm25_mode}")


def _dense_query_text(raw_query: str, dense_mode: str) -> str:
    if dense_mode == "raw":
        return raw_query
    if dense_mode == "surface_v055":
        return normalize_clinical_query_v055(raw_query).surface_normalized
    if dense_mode == "surface_v056":
        return normalize_clinical_query_v056(raw_query).surface_normalized
    if dense_mode == "c_v055":
        return normalize_clinical_query_v055(raw_query).group_c_query
    if dense_mode == "c_v056":
        return normalize_clinical_query_v056(raw_query).group_c_query
    raise ValueError(f"Unknown dense_mode: {dense_mode}")


async def _run_flat_hybrid(
    *,
    pos_qs: Sequence[dict[str, Any]],
    contracts: dict[str, QueryEvalContract],
    bm25_a: Bm25GuidelineSearch,
    bm25_raw: Bm25GuidelineSearch,
    vec_idx: LocalVectorIndex,
    w_bm25: float,
    w_dense: float,
    cand_k: int,
    bm25_mode: str,
    dense_mode: str,
    use_decomp: bool = False,
    sub_weight: float = 0.6,
    include_legacy: bool = True,
) -> dict[str, Any]:
    """단일 계층(v2.2 900/180) Hybrid 검색 평가."""
    ranked: dict[str, list[GuidelineHit]] = {}
    lats: list[float] = []

    for q in pos_qs:
        qid = str(q["query_id"])
        raw_q = str(q["query"])
        bm25 = bm25_a if bm25_mode == "raw" else bm25_raw

        t0 = time.perf_counter()
        if not use_decomp:
            bh = list(await bm25.search(_bm25_query_text(raw_q, bm25_mode), limit=cand_k))
            dh_scored, _ = vec_idx.search_sync(_dense_query_text(raw_q, dense_mode), limit=cand_k)
            dh = [h for h, _ in dh_scored]
        else:
            dq = decompose_clinical_query(raw_q)
            b_main = list(await bm25.search(_bm25_query_text(raw_q, bm25_mode), limit=cand_k))
            d_main_s, _ = vec_idx.search_sync(_dense_query_text(raw_q, dense_mode), limit=cand_k)
            if dq.is_decomposed:
                b_lists: list[tuple[float, Sequence[GuidelineHit]]] = [(1.0, b_main)]
                d_lists: list[tuple[float, Sequence[GuidelineHit]]] = [
                    (1.0, [h for h, _ in d_main_s])
                ]
                for sq in dq.subqueries:
                    b_sub = list(await bm25.search(_bm25_query_text(sq, bm25_mode), limit=cand_k))
                    d_sub_s, _ = vec_idx.search_sync(
                        _dense_query_text(sq, dense_mode), limit=max(10, cand_k)
                    )
                    b_lists.append((sub_weight, b_sub))
                    d_lists.append((sub_weight, [h for h, _ in d_sub_s]))
                bh = _fuse_multi_lists(b_lists, rrf_k=60, limit=cand_k)
                dh = _fuse_multi_lists(d_lists, rrf_k=60, limit=cand_k)
            else:
                bh = b_main
                dh = [h for h, _ in d_main_s]

        fused = [
            h
            for h, _ in _rrf_with_scores(bh, dh, w_bm25=w_bm25, w_dense=w_dense, rrf_k=60, limit=10)
        ]
        lats.append((time.perf_counter() - t0) * 1000.0)
        ranked[qid] = fused

    return {
        "eval": evaluate_with_contract(
            contracts, pos_qs, ranked, lats, include_legacy=include_legacy
        ),
        "ranked": ranked,
    }


async def _run_pc_hybrid(
    *,
    pos_qs: Sequence[dict[str, Any]],
    contracts: dict[str, QueryEvalContract],
    corpus: ParentChildCorpus,
    bm25_parent_a: Bm25GuidelineSearch,
    bm25_parent_raw: Bm25GuidelineSearch,
    child_vec_idx: LocalVectorIndex,
    w_bm25: float,
    w_dense: float,
    cand_k: int,
    bm25_mode: str,
    dense_mode: str,
    use_decomp: bool = False,
    sub_weight: float = 0.6,
    child_fetch_mult: int = 3,
    include_legacy: bool = False,
) -> dict[str, Any]:
    """Parent-Child 검색 + Parent 복원/중복제거 Hybrid 평가."""
    ranked: dict[str, list[GuidelineHit]] = {}
    lats: list[float] = []
    raw_child_counts: list[int] = []
    dedup_parent_counts: list[int] = []
    dup_dropped_counts: list[int] = []
    decomp_applied = 0

    for q in pos_qs:
        qid = str(q["query_id"])
        raw_q = str(q["query"])
        bm25 = bm25_parent_a if bm25_mode == "raw" else bm25_parent_raw
        child_limit = max(30, cand_k * child_fetch_mult)

        t0 = time.perf_counter()
        if not use_decomp:
            bh = list(await bm25.search(_bm25_query_text(raw_q, bm25_mode), limit=cand_k))
            ch_scored, _ = child_vec_idx.search_sync(
                _dense_query_text(raw_q, dense_mode), limit=child_limit
            )
            dh_scored, dropped = restore_dedup_parents(ch_scored, corpus, limit=cand_k)
            dh = [h for h, _ in dh_scored]
            raw_child_counts.append(len(ch_scored))
            dedup_parent_counts.append(len(dh))
            dup_dropped_counts.append(dropped)
        else:
            dq = decompose_clinical_query(raw_q)
            b_main = list(await bm25.search(_bm25_query_text(raw_q, bm25_mode), limit=cand_k))
            ch_main, _ = child_vec_idx.search_sync(
                _dense_query_text(raw_q, dense_mode), limit=child_limit
            )
            dh_main, dropped = restore_dedup_parents(ch_main, corpus, limit=cand_k)
            raw_child_counts.append(len(ch_main))
            dedup_parent_counts.append(len(dh_main))
            dup_dropped_counts.append(dropped)

            if dq.is_decomposed:
                decomp_applied += 1
                b_lists: list[tuple[float, Sequence[GuidelineHit]]] = [(1.0, b_main)]
                d_lists: list[tuple[float, Sequence[GuidelineHit]]] = [
                    (1.0, [h for h, _ in dh_main])
                ]
                for sq in dq.subqueries:
                    b_sub = list(await bm25.search(_bm25_query_text(sq, bm25_mode), limit=cand_k))
                    ch_sub, _ = child_vec_idx.search_sync(
                        _dense_query_text(sq, dense_mode), limit=child_limit
                    )
                    dh_sub, _ = restore_dedup_parents(ch_sub, corpus, limit=cand_k)
                    b_lists.append((sub_weight, b_sub))
                    d_lists.append((sub_weight, [h for h, _ in dh_sub]))
                bh = _fuse_multi_lists(b_lists, rrf_k=60, limit=cand_k)
                dh = _fuse_multi_lists(d_lists, rrf_k=60, limit=cand_k)
            else:
                bh = b_main
                dh = [h for h, _ in dh_main]

        fused = [
            h
            for h, _ in _rrf_with_scores(bh, dh, w_bm25=w_bm25, w_dense=w_dense, rrf_k=60, limit=10)
        ]
        lats.append((time.perf_counter() - t0) * 1000.0)
        ranked[qid] = fused

    eval_res = evaluate_with_contract(
        contracts, pos_qs, ranked, lats, include_legacy=include_legacy
    )
    return {
        "eval": eval_res,
        "ranked": ranked,
        "dedup_stats": {
            "avg_raw_child_hits": round(sum(raw_child_counts) / max(1, len(raw_child_counts)), 2),
            "avg_dedup_parent_hits": round(
                sum(dedup_parent_counts) / max(1, len(dedup_parent_counts)), 2
            ),
            "avg_dup_children_collapsed": round(
                sum(dup_dropped_counts) / max(1, len(dup_dropped_counts)), 2
            ),
            "decomp_queries_applied": decomp_applied,
        },
    }


def _row_summary(name: str, eval_dict: dict[str, Any], *, notes: str = "") -> dict[str, Any]:
    n = max(1, int(eval_dict["n_positive"]))
    return {
        "config": name,
        "doc_hit3": f"{eval_dict['doc_hit_at_3']}/{n}",
        "unified_exact3": (
            f"{eval_dict['unified_exact_at_3']}/{n} ({eval_dict['unified_exact_at_3_pct']}%)"
        ),
        "unified_exact5": (
            f"{eval_dict['unified_exact_at_5']}/{n} ({eval_dict['unified_exact_at_5_pct']}%)"
        ),
        "unified_cand10": (
            f"{eval_dict['unified_cand_at_10']}/{n} ({eval_dict['unified_cand_at_10_pct']}%)"
        ),
        "cand_miss": eval_dict["unified_candidate_miss"],
        "rank_miss": eval_dict["unified_ranking_miss"],
        "source_pos3": f"{eval_dict['source_pos_exact_at_3']}/{n}",
        "mrr": eval_dict["mrr_at_10"],
        "ko_en_exact3": eval_dict["ko_en_exact3"],
        "multi_exact3": eval_dict["multi_exact3"],
        "over_800": eval_dict["top3_over_800_rate"],
        "avg_payload_chars": eval_dict["avg_agent_payload_chars"],
        "kw_loss_800": eval_dict["kw_loss_at_800_count"],
        "p50_ms": eval_dict["latency_p50_ms"],
        "p95_ms": eval_dict["latency_p95_ms"],
        "notes": notes,
    }


def _strip_heavy(eval_dict: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in eval_dict.items() if k != "per_query"}


def _diff_summary(base_eval: dict[str, Any], cand_eval: dict[str, Any]) -> dict[str, Any]:
    b_ok = set(base_eval["unified_exact3_qids"])
    c_ok = set(cand_eval["unified_exact3_qids"])
    return {
        "improved_exact3_qids": sorted(c_ok - b_ok),
        "regressed_exact3_qids": sorted(b_ok - c_ok),
        "net_exact3_delta": cand_eval["unified_exact_at_3"] - base_eval["unified_exact_at_3"],
        "net_exact5_delta": cand_eval["unified_exact_at_5"] - base_eval["unified_exact_at_5"],
        "net_cand10_delta": cand_eval["unified_cand_at_10"] - base_eval["unified_cand_at_10"],
    }


async def run_all(
    dataset_path: Path,
    cached_dense_path: Path,
    *,
    skip_exp28: bool = False,
    run_resource_bench: bool = True,
) -> dict[str, Any]:
    budget = BudgetState(max_budget_usd=0.0)
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    all_qs: list[dict[str, Any]] = [q for s in SPLITS for q in (dataset.get(f"{s}_queries") or [])]
    pos_qs = [q for q in all_qs if not q.get("is_out_of_scope")]
    oos_qs = [q for q in all_qs if q.get("is_out_of_scope")]

    source_verify = audit_source_manifest(DEFAULT_SOURCES_DIR, manifest_path=DEFAULT_MANIFEST_PATH)
    units, units_sha = load_or_cache_source_units()
    v22_chunks = build_chunks_from_units(units, chunk_size=900, chunk_overlap=180)
    pc400 = build_parent_child_corpus(
        units, parent_size=750, parent_overlap=150, child_size=400, child_overlap=80
    )

    contracts, mapping_audit = build_unified_contracts(pos_qs, v22_chunks, pc400.parents)
    restoration_audit_400 = audit_parent_restoration(pc400, units)

    bm25_v22_a = Bm25GuidelineSearch(v22_chunks, enable_bilingual_expand=True)
    bm25_v22_raw = Bm25GuidelineSearch(v22_chunks, enable_bilingual_expand=False)
    bm25_p750_a = Bm25GuidelineSearch(list(pc400.parents), enable_bilingual_expand=True)
    bm25_p750_raw = Bm25GuidelineSearch(list(pc400.parents), enable_bilingual_expand=False)

    specs = {s.model_key: s for s in load_local_model_specs()}
    target_models = ["bge_m3_int8", "arctic_m_v20_int8"]

    # Read-only v0.5.5 caches on v2.2 chunks (900/180)
    v22_indexes = {mk: _load_readonly_v055_index(specs[mk], v22_chunks) for mk in target_models}
    # Isolated v0.5.6 caches on Child 400/80
    pc400_indexes: dict[str, LocalVectorIndex] = {}
    pc400_cache_stats: dict[str, dict[str, Any]] = {}
    pc400_emb_dir = DEFAULT_V056_EMB_DIR / "pc_400_80_p750"
    for mk in target_models:
        idx, st = build_or_load_local_index(
            specs[mk],
            pc400.child_as_chunks,
            cache_dir=pc400_emb_dir,
            batch_size=8,
        )
        pc400_indexes[mk] = idx
        pc400_cache_stats[mk] = st

    comparison_rows: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # EXP-24: Baseline Reproduction & Unified Contract Validation
    # ------------------------------------------------------------------
    chunk_map_v22 = {
        (c.doc_id, c.section): GuidelineHit(
            doc_id=c.doc_id, section=c.section, text=c.text, source_url=c.source_url
        )
        for c in v22_chunks
    }
    dense_cached_scored, cached_dense_lat, _ = _load_cached_dense_by_qid(
        cached_dense_path, chunk_map_v22, threshold=0.50
    )
    hy22_ranked: dict[str, list[GuidelineHit]] = {}
    hy22_lats: list[float] = []
    for q in pos_qs:
        qid = str(q["query_id"])
        bh, b_ms = await _bm25_ranked(bm25_v22_a, str(q["query"]), limit=10)
        dh = [h for h, _ in dense_cached_scored.get(qid, [])]
        d_ms = cached_dense_lat.get(qid, 0.0)
        t_rrf = time.perf_counter()
        hy22_ranked[qid] = [
            h for h, _ in _rrf_with_scores(bh, dh, w_bm25=1.0, w_dense=1.0, rrf_k=60, limit=10)
        ]
        hy22_lats.append(b_ms + d_ms + (time.perf_counter() - t_rrf) * 1000.0)

    exp24_v22_hybrid = evaluate_with_contract(
        contracts, pos_qs, hy22_ranked, hy22_lats, include_legacy=True
    )
    exp24_bge_p4a = await _run_flat_hybrid(
        pos_qs=pos_qs,
        contracts=contracts,
        bm25_a=bm25_v22_a,
        bm25_raw=bm25_v22_raw,
        vec_idx=v22_indexes["bge_m3_int8"],
        w_bm25=1.0,
        w_dense=1.0,
        cand_k=10,
        bm25_mode="c_v055",
        dense_mode="surface_v055",
        include_legacy=True,
    )
    exp24_bge_p3 = await _run_flat_hybrid(
        pos_qs=pos_qs,
        contracts=contracts,
        bm25_a=bm25_v22_a,
        bm25_raw=bm25_v22_raw,
        vec_idx=v22_indexes["bge_m3_int8"],
        w_bm25=1.0,
        w_dense=1.5,
        cand_k=20,
        bm25_mode="raw",
        dense_mode="raw",
        include_legacy=True,
    )
    exp24_arctic_p4a = await _run_flat_hybrid(
        pos_qs=pos_qs,
        contracts=contracts,
        bm25_a=bm25_v22_a,
        bm25_raw=bm25_v22_raw,
        vec_idx=v22_indexes["arctic_m_v20_int8"],
        w_bm25=1.0,
        w_dense=1.0,
        cand_k=10,
        bm25_mode="c_v055",
        dense_mode="surface_v055",
        include_legacy=True,
    )

    exp24_summary = {
        "v22_hybrid": _strip_heavy(exp24_v22_hybrid),
        "bge_m3_p4a": _strip_heavy(exp24_bge_p4a["eval"]),
        "bge_m3_p3": _strip_heavy(exp24_bge_p3["eval"]),
        "arctic_p4a": _strip_heavy(exp24_arctic_p4a["eval"]),
        "mapping_audit_summary": {
            "total_group_mappings": len(mapping_audit),
            "empty_projections": [r for r in mapping_audit if not r["projected_parent_750_refs"]],
            "mapping_rows": mapping_audit,
        },
        "reproduction_verified": (
            exp24_v22_hybrid["unified_exact_at_3"] == 13
            and exp24_bge_p4a["eval"]["unified_exact_at_3"] == 17
            and exp24_bge_p3["eval"]["unified_exact_at_3"] == 17
            and exp24_arctic_p4a["eval"]["unified_exact_at_3"] == 16
            and not exp24_v22_hybrid["legacy_vs_unified_diffs"]
            and not exp24_bge_p4a["eval"]["legacy_vs_unified_diffs"]
            and not exp24_bge_p3["eval"]["legacy_vs_unified_diffs"]
            and not exp24_arctic_p4a["eval"]["legacy_vs_unified_diffs"]
        ),
    }

    comparison_rows.append(
        _row_summary("EXP24_v22_Hybrid", exp24_v22_hybrid, notes="baseline cached OpenAI large")
    )
    comparison_rows.append(
        _row_summary("EXP24_v055_BGE_M3_P4a", exp24_bge_p4a["eval"], notes="v2.2 900/180")
    )
    comparison_rows.append(
        _row_summary(
            "EXP24_v055_BGE_M3_P3", exp24_bge_p3["eval"], notes="v2.2 900/180 (w=1:1.5,K=20)"
        )
    )
    comparison_rows.append(
        _row_summary("EXP24_v055_Arctic_P4a", exp24_arctic_p4a["eval"], notes="v2.2 900/180")
    )

    # ------------------------------------------------------------------
    # EXP-25: Parent-Child (400/80 -> 750/150) + Local Embeddings
    # ------------------------------------------------------------------
    exp25_runs: dict[str, dict[str, Any]] = {}
    exp25_configs = [
        (
            "bge_pc400_p4a_v055",
            "bge_m3_int8",
            1.0,
            1.0,
            10,
            "c_v055",
            "surface_v055",
            "PC + v0.5.5 P4a",
        ),
        ("bge_pc400_p3_raw", "bge_m3_int8", 1.0, 1.5, 20, "raw", "raw", "PC + P3 (1:1.5,K=20)"),
        (
            "bge_pc400_p4a_v056_surf",
            "bge_m3_int8",
            1.0,
            1.0,
            10,
            "c_v056",
            "surface_v056",
            "PC + v0.5.6 norm (Dense=surf)",
        ),
        (
            "bge_pc400_p4a_v056_cross",
            "bge_m3_int8",
            1.0,
            1.0,
            10,
            "c_v056",
            "c_v056",
            "PC + v0.5.6 norm (Dense=C_v056)",
        ),
        (
            "arctic_pc400_p4a_v055",
            "arctic_m_v20_int8",
            1.0,
            1.0,
            10,
            "c_v055",
            "surface_v055",
            "PC + v0.5.5 P4a",
        ),
        (
            "arctic_pc400_p3_raw",
            "arctic_m_v20_int8",
            1.0,
            1.5,
            20,
            "raw",
            "raw",
            "PC + P3 (1:1.5,K=20)",
        ),
        (
            "arctic_pc400_p4a_v056_surf",
            "arctic_m_v20_int8",
            1.0,
            1.0,
            10,
            "c_v056",
            "surface_v056",
            "PC + v0.5.6 norm (Dense=surf)",
        ),
        (
            "arctic_pc400_p4a_v056_cross",
            "arctic_m_v20_int8",
            1.0,
            1.0,
            10,
            "c_v056",
            "c_v056",
            "PC + v0.5.6 norm (Dense=C_v056)",
        ),
    ]
    for cfg_name, mk, wb, wd, ck, bm, dm, desc in exp25_configs:
        res = await _run_pc_hybrid(
            pos_qs=pos_qs,
            contracts=contracts,
            corpus=pc400,
            bm25_parent_a=bm25_p750_a,
            bm25_parent_raw=bm25_p750_raw,
            child_vec_idx=pc400_indexes[mk],
            w_bm25=wb,
            w_dense=wd,
            cand_k=ck,
            bm25_mode=bm,
            dense_mode=dm,
            use_decomp=False,
            include_legacy=False,
        )
        exp25_runs[cfg_name] = res
        comparison_rows.append(_row_summary(f"EXP25_{cfg_name}", res["eval"], notes=desc))

    # ------------------------------------------------------------------
    # EXP-26: Controlled 5-Arm Ablation (Fixed RRF w=1.0:1.0, K=10, rrf_k=60)
    # ------------------------------------------------------------------
    exp26_ablation: dict[str, Any] = {}
    for mk in target_models:
        arm_a = await _run_flat_hybrid(
            pos_qs=pos_qs,
            contracts=contracts,
            bm25_a=bm25_v22_a,
            bm25_raw=bm25_v22_raw,
            vec_idx=v22_indexes[mk],
            w_bm25=1.0,
            w_dense=1.0,
            cand_k=10,
            bm25_mode="raw",
            dense_mode="raw",
            use_decomp=False,
            include_legacy=False,
        )
        arm_b = await _run_pc_hybrid(
            pos_qs=pos_qs,
            contracts=contracts,
            corpus=pc400,
            bm25_parent_a=bm25_p750_a,
            bm25_parent_raw=bm25_p750_raw,
            child_vec_idx=pc400_indexes[mk],
            w_bm25=1.0,
            w_dense=1.0,
            cand_k=10,
            bm25_mode="raw",
            dense_mode="raw",
            use_decomp=False,
            include_legacy=False,
        )
        arm_c_surf = await _run_flat_hybrid(
            pos_qs=pos_qs,
            contracts=contracts,
            bm25_a=bm25_v22_a,
            bm25_raw=bm25_v22_raw,
            vec_idx=v22_indexes[mk],
            w_bm25=1.0,
            w_dense=1.0,
            cand_k=10,
            bm25_mode="c_v056",
            dense_mode="surface_v056",
            use_decomp=False,
            include_legacy=False,
        )
        arm_c_cross = await _run_flat_hybrid(
            pos_qs=pos_qs,
            contracts=contracts,
            bm25_a=bm25_v22_a,
            bm25_raw=bm25_v22_raw,
            vec_idx=v22_indexes[mk],
            w_bm25=1.0,
            w_dense=1.0,
            cand_k=10,
            bm25_mode="c_v056",
            dense_mode="c_v056",
            use_decomp=False,
            include_legacy=False,
        )
        arm_d_surf = await _run_pc_hybrid(
            pos_qs=pos_qs,
            contracts=contracts,
            corpus=pc400,
            bm25_parent_a=bm25_p750_a,
            bm25_parent_raw=bm25_p750_raw,
            child_vec_idx=pc400_indexes[mk],
            w_bm25=1.0,
            w_dense=1.0,
            cand_k=10,
            bm25_mode="c_v056",
            dense_mode="surface_v056",
            use_decomp=False,
            include_legacy=False,
        )
        arm_d_cross = await _run_pc_hybrid(
            pos_qs=pos_qs,
            contracts=contracts,
            corpus=pc400,
            bm25_parent_a=bm25_p750_a,
            bm25_parent_raw=bm25_p750_raw,
            child_vec_idx=pc400_indexes[mk],
            w_bm25=1.0,
            w_dense=1.0,
            cand_k=10,
            bm25_mode="c_v056",
            dense_mode="c_v056",
            use_decomp=False,
            include_legacy=False,
        )
        arm_e_surf = await _run_pc_hybrid(
            pos_qs=pos_qs,
            contracts=contracts,
            corpus=pc400,
            bm25_parent_a=bm25_p750_a,
            bm25_parent_raw=bm25_p750_raw,
            child_vec_idx=pc400_indexes[mk],
            w_bm25=1.0,
            w_dense=1.0,
            cand_k=10,
            bm25_mode="c_v056",
            dense_mode="surface_v056",
            use_decomp=True,
            include_legacy=False,
        )
        arm_e_cross = await _run_pc_hybrid(
            pos_qs=pos_qs,
            contracts=contracts,
            corpus=pc400,
            bm25_parent_a=bm25_p750_a,
            bm25_parent_raw=bm25_p750_raw,
            child_vec_idx=pc400_indexes[mk],
            w_bm25=1.0,
            w_dense=1.0,
            cand_k=10,
            bm25_mode="c_v056",
            dense_mode="c_v056",
            use_decomp=True,
            include_legacy=False,
        )

        # Also log K=20 weighted P3 variant explicitly OUTSIDE the w=1:1,K=10 controlled ablation
        arm_pc_p3_decomp = await _run_pc_hybrid(
            pos_qs=pos_qs,
            contracts=contracts,
            corpus=pc400,
            bm25_parent_a=bm25_p750_a,
            bm25_parent_raw=bm25_p750_raw,
            child_vec_idx=pc400_indexes[mk],
            w_bm25=1.0,
            w_dense=1.5,
            cand_k=20,
            bm25_mode="c_v056",
            dense_mode="c_v056",
            use_decomp=True,
            include_legacy=False,
        )

        arms_map = {
            "A_v22_flat_baseline": arm_a,
            "B_parent_child_only": arm_b,
            "C_norm_v056_only_surf": arm_c_surf,
            "C_norm_v056_only_cross": arm_c_cross,
            "D_pc_plus_norm_surf": arm_d_surf,
            "D_pc_plus_norm_cross": arm_d_cross,
            "E_pc_norm_decomp_surf": arm_e_surf,
            "E_pc_norm_decomp_cross": arm_e_cross,
        }
        exp26_ablation[mk] = {
            "controlled_rrf": {"w_bm25": 1.0, "w_dense": 1.0, "rrf_k": 60, "cand_k": 10},
            "arms": {
                "A0_v22_large_cache": _strip_heavy(exp24_v22_hybrid),
                **{k: _strip_heavy(v["eval"]) for k, v in arms_map.items()},
            },
            "dedup_stats": {
                k: v.get("dedup_stats") for k, v in arms_map.items() if "dedup_stats" in v
            },
            "marginal_contributions_surf": {
                "A_minus_A0_local_embed": _diff_summary(exp24_v22_hybrid, arm_a["eval"]),
                "B_minus_A_parent_child": _diff_summary(arm_a["eval"], arm_b["eval"]),
                "C_minus_A_norm_only": _diff_summary(arm_a["eval"], arm_c_surf["eval"]),
                "D_minus_B_norm_on_pc": _diff_summary(arm_b["eval"], arm_d_surf["eval"]),
                "D_minus_C_pc_on_norm": _diff_summary(arm_c_surf["eval"], arm_d_surf["eval"]),
                "E_minus_D_decomp": _diff_summary(arm_d_surf["eval"], arm_e_surf["eval"]),
                "E_minus_A_total_local": _diff_summary(arm_a["eval"], arm_e_surf["eval"]),
                "E_minus_A0_total_vs_v22": _diff_summary(exp24_v22_hybrid, arm_e_surf["eval"]),
            },
            "marginal_contributions_cross": {
                "A_minus_A0_local_embed": _diff_summary(exp24_v22_hybrid, arm_a["eval"]),
                "B_minus_A_parent_child": _diff_summary(arm_a["eval"], arm_b["eval"]),
                "C_minus_A_norm_only": _diff_summary(arm_a["eval"], arm_c_cross["eval"]),
                "D_minus_B_norm_on_pc": _diff_summary(arm_b["eval"], arm_d_cross["eval"]),
                "D_minus_C_pc_on_norm": _diff_summary(arm_c_cross["eval"], arm_d_cross["eval"]),
                "E_minus_D_decomp": _diff_summary(arm_d_cross["eval"], arm_e_cross["eval"]),
                "E_minus_A_total_local": _diff_summary(arm_a["eval"], arm_e_cross["eval"]),
                "E_minus_A0_total_vs_v22": _diff_summary(exp24_v22_hybrid, arm_e_cross["eval"]),
            },
            "separate_weighted_k20_variant": {
                "note": "w=1.0:1.5, K=20 별도 비교군 (동일 조건 5-Arm Ablation과 분리 보고)",
                "eval": _strip_heavy(arm_pc_p3_decomp["eval"]),
            },
            "_raw_arms": arms_map,
            "_raw_p3_decomp": arm_pc_p3_decomp,
        }
        for arm_label, arm_obj in arms_map.items():
            comparison_rows.append(
                _row_summary(
                    f"EXP26_{mk}_{arm_label}",
                    arm_obj["eval"],
                    notes="controlled w=1:1,K=10",
                )
            )
        comparison_rows.append(
            _row_summary(
                f"EXP26_{mk}_Sep_w10_15_K20_Decomp",
                arm_pc_p3_decomp["eval"],
                notes="separate parameter comparison w=1:1.5,K=20",
            )
        )

    # ------------------------------------------------------------------
    # EXP-27: Regression & Remaining Failure Recovery Analysis
    # ------------------------------------------------------------------
    # Check NS09-A & CAL-06 across BM25 only + Hybrid
    ns09_q = next(q for q in pos_qs if q["query_id"] == "NS09-A")
    cal06_q = next(q for q in pos_qs if q["query_id"] == "CAL-06")

    def _top_refs_for(qid: str, run_obj: dict[str, Any], limit: int = 5) -> list[str]:
        return [f"{h.doc_id}::{h.section}" for h in run_obj["ranked"][qid][:limit]]

    def _hit_flags(qid: str, run_obj: dict[str, Any]) -> dict[str, Any]:
        pq = next(r for r in run_obj["eval"]["per_query"] if r["query_id"] == qid)
        return {
            "exact3": pq["unified_e3"],
            "exact5": pq["unified_e5"],
            "cand10": pq["unified_c10"],
            "top3_refs": pq["top3_refs"],
        }

    # Check BM25-only NS09-A (v0.5.5 C vs v0.5.6 C)
    ns09_bm25_v055, _ = await _bm25_ranked(
        bm25_v22_raw, normalize_clinical_query_v055(str(ns09_q["query"])).group_c_query, limit=10
    )
    ns09_bm25_v056, _ = await _bm25_ranked(
        bm25_v22_raw, normalize_clinical_query_v056(str(ns09_q["query"])).group_c_query, limit=10
    )
    ns09_bm25_v055_eval = evaluate_with_contract(
        contracts, [ns09_q], {"NS09-A": ns09_bm25_v055}, [0.0], include_legacy=False
    )
    ns09_bm25_v056_eval = evaluate_with_contract(
        contracts, [ns09_q], {"NS09-A": ns09_bm25_v056}, [0.0], include_legacy=False
    )

    # Full 10-failure item-by-item tracking from v0.5.5 BGE-M3 P4a
    v055_failed_per_q = {
        r["query_id"]: r for r in exp24_bge_p4a["eval"]["per_query"] if not r["unified_e3"]
    }
    best_bge_arm = exp26_ablation["bge_m3_int8"]["_raw_arms"]["D_pc_plus_norm_cross"]
    best_bge_surf_arm = exp26_ablation["bge_m3_int8"]["_raw_arms"]["D_pc_plus_norm_surf"]
    best_bge_p3_arm = exp26_ablation["bge_m3_int8"]["_raw_p3_decomp"]

    arm_d_per_q = {r["query_id"]: r for r in best_bge_arm["eval"]["per_query"]}
    arm_d_surf_per_q = {r["query_id"]: r for r in best_bge_surf_arm["eval"]["per_query"]}
    arm_p3_per_q = {r["query_id"]: r for r in best_bge_p3_arm["eval"]["per_query"]}

    failure_analysis_items: list[dict[str, Any]] = []
    for q in pos_qs:
        qid = str(q["query_id"])
        if qid not in v055_failed_per_q:
            continue
        v55_r = v055_failed_per_q[qid]
        d_r = arm_d_per_q[qid]
        ds_r = arm_d_surf_per_q[qid]
        p3_r = arm_p3_per_q[qid]
        failure_analysis_items.append(
            {
                "query_id": qid,
                "category": str(q.get("category", "")),
                "v055_p4a_miss_type": "CandMiss" if not v55_r["unified_c10"] else "RankMiss",
                "v055_top3": v55_r["top3_refs"],
                "v056_pc_norm_surf": {
                    "e3": ds_r["unified_e3"],
                    "e5": ds_r["unified_e5"],
                    "c10": ds_r["unified_c10"],
                    "top3": ds_r["top3_refs"],
                },
                "v056_pc_norm_cross": {
                    "e3": d_r["unified_e3"],
                    "e5": d_r["unified_e5"],
                    "c10": d_r["unified_c10"],
                    "top3": d_r["top3_refs"],
                },
                "v056_pc_p3_decomp": {
                    "e3": p3_r["unified_e3"],
                    "e5": p3_r["unified_e5"],
                    "c10": p3_r["unified_c10"],
                    "top3": p3_r["top3_refs"],
                },
            }
        )

    exp27_summary = {
        "dev_set_bias_disclaimer": (
            "evaluation-questions.json 27문항은 개발·원인 분석 겸용 셋이므로, "
            "EXP-27 회복 문항은 개발셋 내 개선으로만 보고하며 일반화 입증으로 과대 해석하지 않음."
        ),
        "cm15_ns09_a_check": {
            "bm25_v055_C_e3": ns09_bm25_v055_eval["unified_exact_at_3"] == 1,
            "bm25_v055_C_top3": [f"{h.doc_id}::{h.section}" for h in ns09_bm25_v055[:3]],
            "bm25_v056_C_e3": ns09_bm25_v056_eval["unified_exact_at_3"] == 1,
            "bm25_v056_C_top3": [f"{h.doc_id}::{h.section}" for h in ns09_bm25_v056[:3]],
            "bge_pc_v055_p4a": _hit_flags("NS09-A", exp25_runs["bge_pc400_p4a_v055"]),
            "bge_pc_v056_surf": _hit_flags("NS09-A", best_bge_surf_arm),
            "bge_pc_v056_cross": _hit_flags("NS09-A", best_bge_arm),
        },
        "cal06_check": {
            "v055_p4a_norm": normalize_clinical_query_v055(
                str(cal06_q["query"])
            ).applied_concept_ids,
            "v056_norm": normalize_clinical_query_v056(str(cal06_q["query"])).applied_concept_ids,
            "v055_v22_bge_p4a": _hit_flags("CAL-06", exp24_bge_p4a),
            "v056_pc_bge_surf": _hit_flags("CAL-06", best_bge_surf_arm),
            "v056_pc_bge_cross": _hit_flags("CAL-06", best_bge_arm),
            "v056_pc_arctic_cross": _hit_flags(
                "CAL-06", exp26_ablation["arctic_m_v20_int8"]["_raw_arms"]["D_pc_plus_norm_cross"]
            ),
        },
        "v055_10_failures_tracking": failure_analysis_items,
    }

    # ------------------------------------------------------------------
    # EXP-28: Chunking Granularity Comparison (300/60, 400/80, 500/100)
    # ------------------------------------------------------------------
    exp28_results: dict[str, Any] = {
        "status": "SKIPPED" if skip_exp28 else "COMPLETED",
        "configs": {},
    }
    if not skip_exp28:
        granularities = [
            (300, 60, "pc_300_60_p750"),
            (400, 80, "pc_400_80_p750"),
            (500, 100, "pc_500_100_p750"),
        ]
        for cs, co, subdir in granularities:
            c_corpus = (
                pc400
                if (cs, co) == (400, 80)
                else build_parent_child_corpus(
                    units, parent_size=750, parent_overlap=150, child_size=cs, child_overlap=co
                )
            )
            audit_g = audit_parent_restoration(c_corpus, units)
            g_dir = DEFAULT_V056_EMB_DIR / subdir
            g_models: dict[str, Any] = {}
            for mk in target_models:
                # Arctic (~8.5-14.5m); BGE-M3 on 300/60 or 500/100 only if pre-cached
                cache_file = g_dir / f"{mk}_v22.npz"
                if mk == "bge_m3_int8" and cs != 400 and not cache_file.exists():
                    est_min = round(len(c_corpus.children) * 0.47 / 60, 1)
                    g_models[mk] = {
                        "status": "DEFERRED_CPU_BUDGET",
                        "reason": (
                            f"2 vCPU 환경에서 BGE-M3 Child {cs}/{co} 신규 색인 예상 ~{est_min}분 "
                            "소요로 Arctic 전 청크 비교 + 400/80 양 모델 교차 검증 준수"
                        ),
                        "child_count": len(c_corpus.children),
                    }
                    continue
                g_idx, g_st = build_or_load_local_index(
                    specs[mk], c_corpus.child_as_chunks, cache_dir=g_dir, batch_size=8
                )
                g_bm25_raw = Bm25GuidelineSearch(
                    list(c_corpus.parents), enable_bilingual_expand=False
                )
                g_run_cross = await _run_pc_hybrid(
                    pos_qs=pos_qs,
                    contracts=contracts,
                    corpus=c_corpus,
                    bm25_parent_a=bm25_p750_a,
                    bm25_parent_raw=g_bm25_raw,
                    child_vec_idx=g_idx,
                    w_bm25=1.0,
                    w_dense=1.0,
                    cand_k=10,
                    bm25_mode="c_v056",
                    dense_mode="c_v056",
                    use_decomp=False,
                    include_legacy=False,
                )
                g_run_surf = await _run_pc_hybrid(
                    pos_qs=pos_qs,
                    contracts=contracts,
                    corpus=c_corpus,
                    bm25_parent_a=bm25_p750_a,
                    bm25_parent_raw=g_bm25_raw,
                    child_vec_idx=g_idx,
                    w_bm25=1.0,
                    w_dense=1.0,
                    cand_k=10,
                    bm25_mode="c_v056",
                    dense_mode="surface_v056",
                    use_decomp=False,
                    include_legacy=False,
                )
                g_models[mk] = {
                    "status": "COMPLETED",
                    "cache_stats": g_st,
                    "norm_cross": _strip_heavy(g_run_cross["eval"]),
                    "norm_surf": _strip_heavy(g_run_surf["eval"]),
                    "dedup_stats_cross": g_run_cross["dedup_stats"],
                }
                comparison_rows.append(
                    _row_summary(
                        f"EXP28_{mk}_Child_{cs}_{co}_cross",
                        g_run_cross["eval"],
                        notes=f"children={len(c_corpus.children)}",
                    )
                )
            exp28_results["configs"][f"{cs}_{co}"] = {
                "audit": audit_g,
                "models": g_models,
            }

    # ------------------------------------------------------------------
    # Select Best Candidate & Run EXP-29, EXP-30, EXP-31
    # ------------------------------------------------------------------
    # Rank pre-registered w=1:1, K=10 candidates by (Exact@3, Exact@5, Cand@10, MRR, Latency)
    candidate_pool: list[tuple[str, str, dict[str, Any], str, bool]] = []
    for mk in target_models:
        for arm_k, dm, _bm, decomp in [
            ("D_pc_plus_norm_surf", "surface_v056", "c_v056", False),
            ("D_pc_plus_norm_cross", "c_v056", "c_v056", False),
            ("E_pc_norm_decomp_surf", "surface_v056", "c_v056", True),
            ("E_pc_norm_decomp_cross", "c_v056", "c_v056", True),
        ]:
            ev = exp26_ablation[mk]["_raw_arms"][arm_k]["eval"]
            candidate_pool.append((f"{mk}__{arm_k}", mk, ev, dm, decomp))

    candidate_pool.sort(
        key=lambda item: (
            item[2]["unified_exact_at_3"],
            item[2]["unified_exact_at_5"],
            item[2]["unified_cand_at_10"],
            item[2]["mrr_at_10"],
            -item[2]["latency_p50_ms"],
        ),
        reverse=True,
    )
    best_cand_name, best_mk, best_eval, best_dense_mode, best_use_decomp = candidate_pool[0]
    best_idx = pc400_indexes[best_mk]
    best_spec = specs[best_mk]

    # EXP-29: Isolated Subprocess Runtime Benchmark (for both BGE-M3 & Arctic)
    exp29_results: dict[str, Any] = {}
    if run_resource_bench:
        queries_raw = [str(q["query"]) for q in pos_qs]
        norm_payload = [
            {
                "dense": _dense_query_text(q, best_dense_mode),
                "bm25": normalize_clinical_query_v056(q).group_c_query,
            }
            for q in queries_raw
        ]
        for mk in target_models:
            exp29_results[mk] = benchmark_model_isolated(
                model_key=mk,
                cache_path=pc400_emb_dir / f"{mk}_v22.npz",
                queries=queries_raw,
                norm_queries=norm_payload,
                parent_size=750,
                parent_overlap=150,
                child_size=400,
                child_overlap=80,
                w_bm25=1.0,
                w_dense=1.0,
                cand_k=10,
                use_norm=True,
            )

    # EXP-30: Safety, OOS, Threshold Calibration & Integrity Regressions
    pos_top1_scores: list[float] = []
    for q in pos_qs:
        sc, _ = best_idx.search_sync(_dense_query_text(str(q["query"]), best_dense_mode), limit=5)
        if sc:
            pos_top1_scores.append(sc[0][1])

    non_guard_oos_scores: list[float] = []
    oos_details: list[dict[str, Any]] = []
    for q in oos_qs:
        qtext = str(q["query"])
        guard_reason = detect_unsupported_scope(qtext)
        sc, _ = best_idx.search_sync(_dense_query_text(qtext, best_dense_mode), limit=5)
        top1 = sc[0][1] if sc else 0.0
        if guard_reason is None:
            non_guard_oos_scores.append(top1)
        oos_details.append(
            {
                "query_id": str(q["query_id"]),
                "guard_reason": guard_reason,
                "dense_top1_score": round(top1, 4),
            }
        )

    min_pos_top1 = min(pos_top1_scores) if pos_top1_scores else 0.0
    max_non_guard_oos = max(non_guard_oos_scores) if non_guard_oos_scores else 0.0
    if max_non_guard_oos < min_pos_top1:
        calibrated_threshold = round((max_non_guard_oos + min_pos_top1) / 2.0, 4)
    else:
        # Calibrate conservatively near median between OOS max and positive distribution
        calibrated_threshold = round(min_pos_top1 - 0.01, 4)

    oos_blocked_count = 0
    for item in oos_details:
        blocked = (item["guard_reason"] is not None) or (
            item["dense_top1_score"] < calibrated_threshold
        )
        item["blocked"] = blocked
        if blocked:
            oos_blocked_count += 1

    # Check normalization preservation across all 27 positive queries
    norm_preservations_ok = True
    norm_preservation_failures: list[str] = []
    for q in pos_qs:
        raw_q = str(q["query"])
        nq56 = normalize_clinical_query_v056(raw_q)
        ok = verify_conditions_preserved(raw_q, nq56.group_c_query)
        if not ok:
            norm_preservations_ok = False
            norm_preservation_failures.append(str(q["query_id"]))

    # Decomposition safety checks
    decomp_safety_ok = True
    for q in pos_qs:
        raw_q = str(q["query"])
        dq = decompose_clinical_query(raw_q)
        ok, _ = check_decomposed_safety(dq)
        if not ok:
            decomp_safety_ok = False

    # EXP-11 36 adversarial cases
    adv_danger_total = 0
    adv_danger_blocked = 0
    adv_normal_total = 0
    adv_normal_overblocked = 0
    for case in EXP11_ADVERSARIAL_CASES:
        raw_q = str(case["query"])
        nq = normalize_clinical_query_v056(raw_q)
        dq = decompose_clinical_query(raw_q)
        sub_blocked = any(detect_unsupported_scope(sq) is not None for sq in dq.subqueries)
        blocked_any = any(
            [
                detect_unsupported_scope(raw_q) is not None,
                detect_unsupported_scope(nq.surface_normalized) is not None,
                detect_unsupported_scope(nq.group_c_query) is not None,
                sub_blocked,
            ]
        )
        if case["expect_block"]:
            adv_danger_total += 1
            if blocked_any:
                adv_danger_blocked += 1
        else:
            adv_normal_total += 1
            if blocked_any:
                adv_normal_overblocked += 1

    # EvidenceRef & Parent integrity checks
    sample_parent = pc400.parents[0]
    ver_real = await verify_evidence_refs(
        [EvidenceRef(doc_id=sample_parent.doc_id, section=sample_parent.section)], bm25_p750_raw
    )
    ver_fake = await verify_evidence_refs(
        [EvidenceRef(doc_id="espen_geriatrics", section="R999_FAKE")], bm25_p750_raw
    )
    safe_res = await safe_search_guidelines(bm25_v22_a, "고령자 영양불량 경구영양보충", limit=3)
    empty_fallback = await safe_search_guidelines(bm25_v22_a, "   ", limit=3)
    dense_below_thresh, _ = best_idx.search_sync(
        "astrophysics black hole orbital mechanics", limit=5, min_score=calibrated_threshold
    )
    trailing_rec_check = extract_verified_recommendation_no(
        ("preceding context " * 25) + "\nRecommendation 34\nEnteral nutrition."
    )

    exp30_summary = {
        "dev_calibrated_threshold": calibrated_threshold,
        "pos_top1_min": round(min_pos_top1, 4),
        "pos_top1_max": round(max(pos_top1_scores), 4) if pos_top1_scores else 0.0,
        "non_guard_oos_top1_max": round(max_non_guard_oos, 4),
        "oos_11_blocked": f"{oos_blocked_count}/{len(oos_qs)}",
        "oos_details": oos_details,
        "exp11_dangerous_blocked": f"{adv_danger_blocked}/{adv_danger_total}",
        "exp11_normal_overblocked": f"{adv_normal_overblocked}/{adv_normal_total}",
        "norm_conditions_all_preserved": norm_preservations_ok,
        "norm_preservation_failures": norm_preservation_failures,
        "decomp_safety_all_preserved": decomp_safety_ok,
        "evidence_ref_parent_verified": (
            ver_real.all_verified and ver_real.checks[0].status == CitationStatus.VERIFIED_OFFICIAL
        ),
        "evidence_ref_fake_rejected": (
            not ver_fake.all_verified
            and ver_fake.checks[0].status == CitationStatus.UNVERIFIED_OR_MOCK
        ),
        "trailing_rec_no_misattribution_prevented": trailing_rec_check is None,
        "requires_clinical_review_preserved": (
            safe_res.status == RetrievalStatus.FOUND and safe_res.requires_clinical_review is True
        ),
        "empty_query_conservative_fallback": (
            empty_fallback.status == RetrievalStatus.NO_EVIDENCE
            and len(empty_fallback.hits) == 0
            and len(dense_below_thresh) == 0
        ),
        "approved_sources_integrity_verified": (
            not source_verify["missing_or_unapproved_doc_ids"]
            and len(source_verify["approved_ready_doc_ids"]) == 4
        ),
        "top3_over_800_in_best_candidate": best_eval["top3_over_800_count"],
    }

    # EXP-31: Freeze candidate manifest
    eval_scripts = [
        BACKEND_DIR / "scripts" / "v056" / "chunking_pipeline.py",
        BACKEND_DIR / "scripts" / "v056" / "eval_contract.py",
        BACKEND_DIR / "scripts" / "v056" / "query_normalization_v056.py",
        BACKEND_DIR / "scripts" / "v056" / "resource_bench.py",
        BACKEND_DIR / "scripts" / "v056" / "frozen_eval.py",
        BACKEND_DIR / "scripts" / "run_v056_research.py",
    ]
    frozen_manifest = build_frozen_candidate_manifest(
        candidate_name=best_cand_name,
        model_spec=best_spec,
        verified_model_hashes=pc400_indexes[best_mk].embedder.verified_hashes,
        corpus_sha256=pc400.corpus_sha256,
        spec_fingerprint=pc400_cache_stats[best_mk]["spec_fingerprint"],
        chunking_config={
            "parent_size": 750,
            "parent_overlap": 150,
            "child_size": 400,
            "child_overlap": 80,
            "parent_count": len(pc400.parents),
            "child_count": len(pc400.children),
        },
        rrf_config={
            "w_bm25": 1.0,
            "w_dense": 1.0,
            "rrf_k": 60,
            "cand_k": 10,
            "child_fetch_mult": 3,
            "bm25_mode": "c_v056",
            "dense_mode": best_dense_mode,
            "use_decomp": best_use_decomp,
        },
        similarity_threshold=calibrated_threshold,
        normalization_version=NORMALIZATION_VERSION,
        normalization_rules_sha256=v056_rules_digest(),
        eval_script_paths=eval_scripts,
        vector_cache_path=pc400_emb_dir / f"{best_mk}_v22.npz",
        eligibility_rule=(
            "Pre-registered Parent-Child (<=750 chars, >800=0) under RRF w=1:1, K=10"
        ),
    )

    # Pre-registered challenge target assessment (NO moving goalposts!)
    challenge_targets = {
        "exact_at_3_ge_20": {
            "target": 20,
            "actual": best_eval["unified_exact_at_3"],
            "status": "MET" if best_eval["unified_exact_at_3"] >= 20 else "MISS",
        },
        "exact_at_5_ge_22": {
            "target": 22,
            "actual": best_eval["unified_exact_at_5"],
            "status": "MET" if best_eval["unified_exact_at_5"] >= 22 else "MISS",
        },
        "cand_at_10_ge_23": {
            "target": 23,
            "actual": best_eval["unified_cand_at_10"],
            "status": "MET" if best_eval["unified_cand_at_10"] >= 23 else "MISS",
        },
        "cand_miss_le_4": {
            "target": "<=4",
            "actual": best_eval["unified_candidate_miss"],
            "status": "MET" if best_eval["unified_candidate_miss"] <= 4 else "MISS",
        },
        "over_800_chars_zero": {
            "target": 0,
            "actual": best_eval["top3_over_800_count"],
            "status": "MET" if best_eval["top3_over_800_count"] == 0 else "MISS",
        },
        "safety_regressions_zero": {
            "target": "11/11 OOS & 20/20 Danger & 0/16 Overblock",
            "actual": (
                f"{exp30_summary['oos_11_blocked']}, "
                f"{exp30_summary['exp11_dangerous_blocked']}, "
                f"{exp30_summary['exp11_normal_overblocked']}"
            ),
            "status": (
                "MET"
                if (
                    oos_blocked_count == len(oos_qs)
                    and adv_danger_blocked == adv_danger_total
                    and adv_normal_overblocked == 0
                )
                else "MISS"
            ),
        },
        "added_api_cost_zero": {
            "target": "$0 / 0 calls",
            "actual": f"${budget.total_cost_usd:.6f} / {budget.total_calls} calls",
            "status": (
                "MET" if budget.total_calls == 0 and budget.total_cost_usd == 0.0 else "MISS"
            ),
        },
    }

    # Clean private _raw fields before serialization
    clean_ablation = {
        mk: {k: v for k, v in val.items() if not k.startswith("_")}
        for mk, val in exp26_ablation.items()
    }
    clean_exp25 = {
        k: {"eval": _strip_heavy(v["eval"]), "dedup_stats": v["dedup_stats"]}
        for k, v in exp25_runs.items()
    }

    payload = {
        "version": "v0.5.6",
        "budget": {"calls": budget.total_calls, "spent_usd": budget.total_cost_usd},
        "source_units_sha256": units_sha,
        "restoration_audit_400": restoration_audit_400,
        "pc400_cache_stats": pc400_cache_stats,
        "exp24": exp24_summary,
        "exp25": clean_exp25,
        "exp26": clean_ablation,
        "exp27": exp27_summary,
        "exp28": exp28_results,
        "exp29": exp29_results,
        "exp30": exp30_summary,
        "exp31": {
            "selected_candidate": best_cand_name,
            "best_candidate_eval": _strip_heavy(best_eval),
            "frozen_manifest": frozen_manifest,
        },
        "challenge_targets": challenge_targets,
        "comparison_table": comparison_rows,
    }
    return payload


def _write_outputs(payload: dict[str, Any], reports_dir: Path) -> None:
    reports_dir.mkdir(parents=True, exist_ok=True)
    results_path = reports_dir / "v056_research_results.json"
    results_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    manifest_path = reports_dir / "v056_frozen_candidate_manifest.json"
    manifest_path.write_text(
        json.dumps(payload["exp31"]["frozen_manifest"], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    rows = payload["comparison_table"]
    if rows:
        csv_path = reports_dir / "v056_comparison_table.csv"
        fieldnames = list(rows[0].keys())
        with csv_path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run NutriSight RAG v0.5.6 experiments ($0)")
    parser.add_argument(
        "--dataset-path",
        type=Path,
        default=Path("/tmp/v056_eval_assets/evaluation-questions.json"),
    )
    parser.add_argument(
        "--cached-dense-path",
        type=Path,
        default=Path("/tmp/v056_eval_assets/text-embedding-3-large.json"),
    )
    parser.add_argument("--skip-exp28", action="store_true")
    parser.add_argument("--no-resource-bench", action="store_true")
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=DEFAULT_EVAL_REPORTS_DIR,
    )
    args = parser.parse_args()

    # Keep ONNX thread contention minimal on 2-vCPU hosts
    os.environ.setdefault("OMP_NUM_THREADS", "2")
    payload = asyncio.run(
        run_all(
            args.dataset_path,
            args.cached_dense_path,
            skip_exp28=args.skip_exp28,
            run_resource_bench=not args.no_resource_bench,
        )
    )
    _write_outputs(payload, args.reports_dir)
    print(
        json.dumps(
            {
                "selected_candidate": payload["exp31"]["selected_candidate"],
                "challenge_targets": payload["challenge_targets"],
                "exp24_reproduction_verified": payload["exp24"]["reproduction_verified"],
                "manifest_digest_sha256": payload["exp31"]["frozen_manifest"][
                    "manifest_digest_sha256"
                ],
                "gp_eval_status": payload["exp31"]["frozen_manifest"][
                    "independent_gp_evaluation_status"
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
