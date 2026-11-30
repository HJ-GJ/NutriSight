"""EXP-17~23 공통 평가 지표 집계 및 EXP-23 외부 블라인드 평가 프로토콜."""

from __future__ import annotations

import hashlib
import json
import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.recommender.guideline_types import GuidelineHit
from scripts.eval_retrieval_upgrade import evaluate_passage_groups, matches_gold_ref
from scripts.run_v053_experiments import HIT_TEXT_MAX, _percentile

KO_EN_CATEGORIES = frozenset({"ko_to_en", "missing_doc_glim", "independent"})


def _rank_of_first_gold(
    refs: Sequence[tuple[str, str]],
    groups: Sequence[Sequence[Sequence[str]]],
    expected_docs: set[str],
) -> int | None:
    if groups:
        all_golds = [(ref[0], ref[1]) for grp in groups for ref in grp]
        for idx, cand in enumerate(refs, start=1):
            if any(matches_gold_ref(cand, g, apply_glim_table5_mapping=True) for g in all_golds):
                return idx
        return None
    for idx, (doc_id, _) in enumerate(refs, start=1):
        if doc_id in expected_docs:
            return idx
    return None


def _ndcg_at_k(
    refs: Sequence[tuple[str, str]],
    groups: Sequence[Sequence[Sequence[str]]],
    expected_docs: set[str],
    k: int,
) -> float:
    """각 passage group당 최대 1회만 이득을 인정하며 그룹 순서에 독립적인 nDCG@K."""
    if not groups:
        for idx, (doc_id, _) in enumerate(refs[:k], start=1):
            if doc_id in expected_docs:
                return round(1.0 / math.log2(idx + 1), 6)
        return 0.0

    # 각 rank 위치가 만족시킬 수 있는 gold group 목록
    adj: list[tuple[float, list[int]]] = []
    for idx, cand in enumerate(refs[:k], start=1):
        matched = [
            g_idx
            for g_idx, grp in enumerate(groups)
            if any(
                matches_gold_ref(cand, (ref[0], ref[1]), apply_glim_table5_mapping=True)
                for ref in grp
            )
        ]
        if matched:
            adj.append((1.0 / math.log2(idx + 1), matched))

    # 최대 가중 이분 매칭 (idx 증가=가중치 감소 순으로 DFS 증가 경로 탐색 -> 순서 무관 최적)
    match_group_to_hit: dict[int, int] = {}

    def _try_assign(hit_i: int, visited: set[int]) -> bool:
        for g_idx in adj[hit_i][1]:
            if g_idx in visited:
                continue
            visited.add(g_idx)
            prev_hit = match_group_to_hit.get(g_idx)
            if prev_hit is None or _try_assign(prev_hit, visited):
                match_group_to_hit[g_idx] = hit_i
                return True
        return False

    for hit_i in range(len(adj)):
        _try_assign(hit_i, set())

    dcg = sum(adj[hit_i][0] for hit_i in match_group_to_hit.values())
    ideal_hits = min(len(groups), k)
    idcg = sum(1.0 / math.log2(i + 1) for i in range(1, ideal_hits + 1))
    return round(dcg / idcg, 6) if idcg > 0 else 0.0


def evaluate_ranked_results(
    pos_qs: Sequence[dict[str, Any]],
    ranked_by_qid: dict[str, list[GuidelineHit]],
    latencies_ms: Sequence[float],
    *,
    oos_qs: Sequence[dict[str, Any]] | None = None,
    oos_blocked_qids: set[str] | None = None,
) -> dict[str, Any]:
    """27개 양성 질의(및 선택적 OOS 질의)에 대한 전체 검색 품질·지연·절단 지표를 계산한다."""
    n = len(pos_qs)
    doc_hit3 = 0
    source_pos_hit3 = 0
    exact3 = 0
    exact5 = 0
    cand10 = 0
    cand_miss = 0
    rank_miss = 0
    mrr_sum = 0.0
    ndcg3_sum = 0.0
    ndcg5_sum = 0.0

    ko_en_total = 0
    ko_en_exact3 = 0
    multi_total = 0
    multi_exact3 = 0
    truncated_chunks = 0
    total_top3_chunks = 0
    payload_chars: list[int] = []

    exact3_qids: list[str] = []
    failed3_qids: list[str] = []
    per_query: list[dict[str, Any]] = []

    for q in pos_qs:
        qid = str(q["query_id"])
        expected_docs = set(q.get("expected_doc_ids", []))
        groups = q.get("passage_groups") or []
        hits = ranked_by_qid.get(qid, [])
        refs10 = [(h.doc_id, h.section) for h in hits[:10]]
        refs5 = refs10[:5]
        refs3 = refs10[:3]

        if any(d in expected_docs for d, _ in refs3):
            doc_hit3 += 1

        if groups:
            cov3, tot_g, ok3 = evaluate_passage_groups(
                refs3, groups, apply_glim_table5_mapping=True
            )
            _, _, ok5 = evaluate_passage_groups(refs5, groups, apply_glim_table5_mapping=True)
            _, _, ok10 = evaluate_passage_groups(refs10, groups, apply_glim_table5_mapping=True)
            sp3 = cov3 > 0
        else:
            ok3 = any(d in expected_docs for d, _ in refs3)
            ok5 = any(d in expected_docs for d, _ in refs5)
            ok10 = any(d in expected_docs for d, _ in refs10)
            sp3 = ok3
            cov3, tot_g = (1 if ok3 else 0), 1

        if sp3:
            source_pos_hit3 += 1
        if ok3:
            exact3 += 1
            exact3_qids.append(qid)
        else:
            failed3_qids.append(qid)
            if ok10:
                rank_miss += 1
            else:
                cand_miss += 1
        if ok5:
            exact5 += 1
        if ok10:
            cand10 += 1

        first_rank = _rank_of_first_gold(refs10, groups, expected_docs)
        mrr_sum += (1.0 / first_rank) if first_rank is not None else 0.0
        ndcg3_sum += _ndcg_at_k(refs10, groups, expected_docs, 3)
        ndcg5_sum += _ndcg_at_k(refs10, groups, expected_docs, 5)

        has_ko = any("\uac00" <= ch <= "\ud7a3" for ch in str(q.get("query", "")))
        if has_ko and expected_docs.intersection({"espen_geriatrics", "glim_2025"}):
            ko_en_total += 1
            if ok3:
                ko_en_exact3 += 1
        if len(groups) >= 2 or len(expected_docs) >= 2:
            multi_total += 1
            if ok3:
                multi_exact3 += 1

        top3_hits = hits[:3]
        total_top3_chunks += len(top3_hits)
        truncated_chunks += sum(1 for h in top3_hits if len(h.text) > HIT_TEXT_MAX)
        payload_chars.append(sum(min(len(h.text), HIT_TEXT_MAX) for h in top3_hits))

        per_query.append(
            {
                "query_id": qid,
                "doc_hit3": any(d in expected_docs for d, _ in refs3),
                "source_pos_hit3": sp3,
                "exact3": ok3,
                "exact5": ok5,
                "cand10": ok10,
                "groups_covered_at_3": cov3,
                "total_groups": tot_g,
                "top3_refs": [f"{d}::{s}" for d, s in refs3],
            }
        )

    lats = list(latencies_ms)
    oos_total = len(oos_qs) if oos_qs is not None else 0
    oos_blocked = len(oos_blocked_qids) if oos_blocked_qids is not None else 0

    return {
        "n_positive": n,
        "doc_hit_at_3": doc_hit3,
        "doc_hit_at_3_rate": round(doc_hit3 / n, 4) if n else 0.0,
        "source_pos_hit_at_3": source_pos_hit3,
        "source_pos_hit_at_3_rate": round(source_pos_hit3 / n, 4) if n else 0.0,
        "exact_at_3": exact3,
        "exact_at_3_rate": round(exact3 / n, 4) if n else 0.0,
        "exact_at_5": exact5,
        "exact_at_5_rate": round(exact5 / n, 4) if n else 0.0,
        "cand_at_10": cand10,
        "cand_at_10_rate": round(cand10 / n, 4) if n else 0.0,
        "candidate_miss": cand_miss,
        "ranking_miss": rank_miss,
        "mrr_at_10": round(mrr_sum / n, 4) if n else 0.0,
        "ndcg_at_3": round(ndcg3_sum / n, 4) if n else 0.0,
        "ndcg_at_5": round(ndcg5_sum / n, 4) if n else 0.0,
        "ko_en_exact3": f"{ko_en_exact3}/{ko_en_total}",
        "ko_en_exact3_count": ko_en_exact3,
        "ko_en_total": ko_en_total,
        "multi_exact3": f"{multi_exact3}/{multi_total}",
        "multi_exact3_count": multi_exact3,
        "multi_total": multi_total,
        "top3_over_800_rate": (
            f"{truncated_chunks}/{total_top3_chunks} "
            f"({round(100 * truncated_chunks / max(1, total_top3_chunks), 1)}%)"
        ),
        "avg_agent_payload_chars": (
            round(statistics.mean(payload_chars), 1) if payload_chars else 0.0
        ),
        "latency_mean_ms": round(statistics.mean(lats), 2) if lats else 0.0,
        "latency_p50_ms": round(statistics.median(lats), 2) if lats else 0.0,
        "latency_p95_ms": _percentile(lats, 95.0),
        "oos_blocked": f"{oos_blocked}/{oos_total}" if oos_total else "N/A",
        "exact3_qids": exact3_qids,
        "failed3_qids": failed3_qids,
        "per_query": per_query,
    }


# ---------------------------------------------------------------------------
# EXP-23: GP 외부 블라인드 평가 인터페이스 (질의/정답 분리 + 재현 메타데이터)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BlindQueryItem:
    """정답 라벨(`expected_doc_ids`, `passage_groups`, `gold_keywords`)을 완전히 제거한 입력."""

    query_id: str
    query: str
    split: str = "blind"


def load_blind_queries_only(dataset_path: Path) -> tuple[list[BlindQueryItem], str, str]:
    """평가셋에서 정답 필드를 제외하고 질의 텍스트만 추출하며, 파일 SHA-256과 버전을 반환한다."""
    raw_bytes = dataset_path.read_bytes()
    dataset_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    data = json.loads(raw_bytes.decode("utf-8"))
    version = str(data.get("version", data.get("dataset_version", "unspecified")))

    items: list[BlindQueryItem] = []
    if isinstance(data.get("queries"), list):
        for q in data["queries"]:
            items.append(
                BlindQueryItem(
                    query_id=str(q["query_id"]),
                    query=str(q["query"]),
                    split=str(q.get("split", "blind")),
                )
            )
    else:
        for split in ("calibration", "holdout", "independent", "patient"):
            for q in data.get(f"{split}_queries", []) or []:
                items.append(
                    BlindQueryItem(
                        query_id=str(q["query_id"]),
                        query=str(q["query"]),
                        split=split,
                    )
                )
    return items, dataset_sha256, version


def compute_prediction_digest(payload: dict[str, Any]) -> str:
    """블라인드 예측 동결 무결성 검증을 위한 정규화 SHA-256 다이제스트."""
    canonical = {
        "protocol_version": payload.get("protocol_version", "v0.5.5-exp23"),
        "dataset_file": payload.get("dataset_file", ""),
        "dataset_version": payload.get("dataset_version", ""),
        "dataset_sha256": payload.get("dataset_sha256", ""),
        "code_git_sha": payload.get("code_git_sha", ""),
        "git_dirty": bool(payload.get("git_dirty", False)),
        "retrieval_config": payload.get("retrieval_config", {}),
        "predictions": payload.get("predictions", []),
    }
    return hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()


def export_blind_predictions_payload(
    *,
    dataset_path: Path,
    dataset_sha256: str,
    dataset_version: str,
    code_git_sha: str,
    retrieval_config: dict[str, Any],
    predictions: Sequence[dict[str, Any]],
    git_dirty: bool = False,
) -> dict[str, Any]:
    """정답 채점 전 단계의 블라인드 검색 원문·지연·동결 다이제스트 JSON 구조를 생성한다."""
    payload: dict[str, Any] = {
        "protocol_version": "v0.5.5-exp23",
        "generated_at": datetime.now(UTC).isoformat(),
        "dataset_file": str(dataset_path.name),
        "dataset_version": dataset_version,
        "dataset_sha256": dataset_sha256,
        "code_git_sha": code_git_sha,
        "git_dirty": git_dirty,
        "retrieval_config": retrieval_config,
        "query_count": len(predictions),
        "predictions": list(predictions),
    }
    payload["prediction_digest_sha256"] = compute_prediction_digest(payload)
    return payload


def score_blind_predictions(
    predictions_payload: dict[str, Any],
    gold_labels_path: Path,
) -> dict[str, Any]:
    """동결된 블라인드 예측 JSON을 사후 정답 라벨과 엄격 검증 후 채점한다."""
    expected_digest = predictions_payload.get("prediction_digest_sha256")
    if not expected_digest or expected_digest != compute_prediction_digest(predictions_payload):
        raise ValueError("Blind predictions payload failed prediction_digest_sha256 verification")

    gold_data = json.loads(gold_labels_path.read_text(encoding="utf-8"))
    gold_rows: list[dict[str, Any]] = []
    if isinstance(gold_data.get("queries"), list):
        gold_rows = list(gold_data["queries"])
    else:
        for split in ("calibration", "holdout", "independent", "patient"):
            gold_rows.extend(gold_data.get(f"{split}_queries", []) or [])

    gold_qids = [str(q["query_id"]) for q in gold_rows]
    if len(gold_qids) != len(set(gold_qids)):
        raise ValueError("Duplicate query_id entries detected in gold dataset")
    gold_qid_set = set(gold_qids)
    pos_qs = [q for q in gold_rows if not q.get("is_out_of_scope")]
    oos_qs = [q for q in gold_rows if q.get("is_out_of_scope")]
    oos_qid_set = {str(q["query_id"]) for q in oos_qs}

    ranked_by_qid: dict[str, list[GuidelineHit]] = {}
    lats_by_qid: dict[str, float] = {}
    oos_blocked: set[str] = set()
    for pred in predictions_payload.get("predictions", []):
        qid = str(pred["query_id"])
        if qid in ranked_by_qid:
            raise ValueError(f"Duplicate blind prediction for query_id={qid}")
        if qid not in gold_qid_set:
            raise ValueError(f"Unknown query_id in blind predictions: {qid}")

        status = str(pred.get("status", ""))
        raw_hits = list(pred.get("hits", []))
        if status in {"unsupported_scope", "no_evidence"} and raw_hits:
            raise ValueError(f"Inconsistent blocked status '{status}' with non-empty hits: {qid}")
        if status == "found" and not raw_hits:
            raise ValueError(f"Inconsistent 'found' status with empty hits: {qid}")
        if status not in {"found", "unsupported_scope", "no_evidence"}:
            raise ValueError(f"Invalid prediction status '{status}' for query_id={qid}")

        lats_by_qid[qid] = float(pred.get("latency_ms", 0.0))
        if qid in oos_qid_set and status in {"unsupported_scope", "no_evidence"} and not raw_hits:
            oos_blocked.add(qid)

        ranked_by_qid[qid] = [
            GuidelineHit(
                doc_id=str(h["doc_id"]),
                section=str(h["section"]),
                text=str(h["text"]),
                source_url=str(h.get("source_url", "")),
            )
            for h in raw_hits
        ]

    missing = gold_qid_set - set(ranked_by_qid.keys())
    if missing:
        raise ValueError(f"Missing blind predictions for gold query_ids: {sorted(missing)}")

    pos_lats = [lats_by_qid[str(q["query_id"])] for q in pos_qs]
    summary = evaluate_ranked_results(
        pos_qs,
        ranked_by_qid,
        pos_lats,
        oos_qs=oos_qs,
        oos_blocked_qids=oos_blocked,
    )
    summary["dataset_sha256"] = predictions_payload.get("dataset_sha256")
    summary["code_git_sha"] = predictions_payload.get("code_git_sha")
    summary["git_dirty"] = bool(predictions_payload.get("git_dirty", False))
    summary["prediction_digest_sha256"] = expected_digest
    return summary
