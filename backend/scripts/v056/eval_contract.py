"""EXP-24: v2.2 청크와 신규 Parent-Child 간 공정 비교를 위한 원문 위치 + 필수 근거 스팬
공통 평가 규격.

설계 원칙:
- 신규 Parent-Child 검색 결과를 일절 보지 않고, 오직 v2.2 평가셋(`evaluation-questions.json`)과
  v2.2 정답 청크 원문만으로 사전에 공통 평가 규격을 고정한다.
- 평가 계층 3종을 병행 측정해 투명성을 보장한다:
  1) `legacy_v22`: 기존 v2.2 `(doc_id, section)` 정확 일치 (`GLIM Table 5` 매핑 포함)
  2) `unified_span_loc`: 원문 위치(페이지/XML 섹션/표 태그) + 연속 근거 스팬
     (`LCS >= min(210, 0.45*min_len)`) / 표 필수 스팬 일치 (청크 크기 변경에 공정·불변)
  3) `source_pos`: 원문 위치(`doc_id` + 페이지/표 태그) 일치 (v0.5.3 연속성 비교용)
- v2.2 -> Parent(<=750) 사전 라벨 투영 및 차이 발생 문항(있는 경우 이유/전후 라벨)을 모두 기록한다.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from app.recommender.guideline_types import GuidelineHit
from app.recommender.rag_sources import GuidelineChunk
from scripts.eval_retrieval_upgrade import evaluate_passage_groups
from scripts.run_v053_experiments import HIT_TEXT_MAX, _percentile

_SPACE_RE = re.compile(r"\s+")


def canonical_location(doc_id: str, section: str) -> str:
    """청크 섹션 ID에서 청크 분할 번호(`#cN`)를 제거한 원문 위치 태그를 반환한다."""
    if section.startswith("table:"):
        return f"xml:tbl:{section.split(':', 1)[1]}"
    if "#" in section:
        return section.split("#", 1)[0]
    return section


def _norm_ws(text: str) -> str:
    return _SPACE_RE.sub(" ", text).strip()


def _longest_common_chars(a: str, b: str) -> int:
    if not a or not b:
        return 0
    return SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b)).size


@dataclass(frozen=True)
class UnifiedGroupContract:
    """단일 passage_group에 대한 청크 크기 비의존 원문 위치 + 필수 스팬 계약."""

    group_index: int
    legacy_refs: tuple[tuple[str, str], ...]
    allowed_locations: tuple[tuple[str, str], ...]
    gold_texts: tuple[str, ...]
    table_required_terms: tuple[str, ...]
    projected_parent_refs: tuple[tuple[str, str], ...]
    bound_targets: tuple[tuple[str, str, str, tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class QueryEvalContract:
    """질의 1건에 대한 다중 규격 평가 계약."""

    query_id: str
    query: str
    category: str
    expected_doc_ids: tuple[str, ...]
    gold_keywords: tuple[str, ...]
    legacy_groups: tuple[tuple[tuple[str, str], ...], ...]
    unified_groups: tuple[UnifiedGroupContract, ...]


def build_unified_contracts(
    pos_qs: Sequence[dict[str, Any]],
    v22_chunks: Sequence[GuidelineChunk],
    parent_chunks: Sequence[GuidelineChunk],
) -> tuple[dict[str, QueryEvalContract], list[dict[str, Any]]]:
    """검색 실행 전 v2.2 원문 청크만으로 공통 평가 규격 및 Parent 라벨 투영표를 생성한다."""
    v22_map: dict[tuple[str, str], GuidelineChunk] = {(c.doc_id, c.section): c for c in v22_chunks}
    parents_by_loc: dict[tuple[str, str], list[GuidelineChunk]] = {}
    for p in parent_chunks:
        loc = canonical_location(p.doc_id, p.section)
        parents_by_loc.setdefault((p.doc_id, loc), []).append(p)

    contracts: dict[str, QueryEvalContract] = {}
    mapping_audit_rows: list[dict[str, Any]] = []

    for q in pos_qs:
        qid = str(q["query_id"])
        raw_groups = q.get("passage_groups") or []
        kws = tuple(str(k) for k in q.get("gold_keywords", []) or [])
        legacy_groups = tuple(tuple((str(r[0]), str(r[1])) for r in grp) for grp in raw_groups)
        u_groups: list[UnifiedGroupContract] = []

        for g_idx, grp in enumerate(legacy_groups):
            allowed_locs_list: list[tuple[str, str]] = []
            gold_texts_list: list[str] = []
            bound_targets_list: list[tuple[str, str, str, tuple[str, ...]]] = []
            table_terms: tuple[str, ...] = ()
            proj_refs: list[tuple[str, str]] = []

            for g_doc, g_sec in grp:
                loc = canonical_location(g_doc, g_sec)
                if (g_doc, loc) not in allowed_locs_list:
                    allowed_locs_list.append((g_doc, loc))

                if g_sec.startswith("table:"):
                    # GLIM Table 5 (50% 섭취 감소 기준 표 행 필수 스팬; table 참조에만 결합)
                    ref_terms = ("50%", "reduced")
                    table_terms = ref_terms
                    bound_targets_list.append((g_doc, loc, "", ref_terms))
                    for cand_p in parents_by_loc.get((g_doc, loc), []):
                        low = cand_p.text.lower()
                        if all(t.lower() in low for t in ref_terms):
                            ref = (cand_p.doc_id, cand_p.section)
                            if ref not in proj_refs:
                                proj_refs.append(ref)
                    continue

                c22 = v22_map.get((g_doc, g_sec))
                if c22 is not None:
                    norm_gt = _norm_ws(c22.text)
                    gold_texts_list.append(norm_gt)
                    bound_targets_list.append((g_doc, loc, norm_gt, ()))
                    for cand_p in parents_by_loc.get((g_doc, loc), []):
                        norm_pt = _norm_ws(cand_p.text)
                        min_req = max(20, min(210, int(0.45 * min(len(norm_gt), len(norm_pt)))))
                        if _longest_common_chars(norm_gt, norm_pt) >= min_req:
                            ref = (cand_p.doc_id, cand_p.section)
                            if ref not in proj_refs:
                                proj_refs.append(ref)

            u_groups.append(
                UnifiedGroupContract(
                    group_index=g_idx,
                    legacy_refs=grp,
                    allowed_locations=tuple(allowed_locs_list),
                    gold_texts=tuple(gold_texts_list),
                    table_required_terms=table_terms,
                    projected_parent_refs=tuple(proj_refs),
                    bound_targets=tuple(bound_targets_list),
                )
            )
            mapping_audit_rows.append(
                {
                    "query_id": qid,
                    "group_index": g_idx,
                    "legacy_v22_refs": [f"{d}::{s}" for d, s in grp],
                    "allowed_locations": [f"{d}::{loc_tag}" for d, loc_tag in allowed_locs_list],
                    "projected_parent_750_refs": [f"{d}::{s}" for d, s in proj_refs],
                    "mapping_reason": (
                        "GLIM Table 5 XML 표 위치 + '50%'/'reduced' 스팬 일치 투영"
                        if table_terms
                        else (
                            "동일 원문 위치(페이지/XML섹션) + "
                            "900/180->750/150 연속 스팬(LCS>=210자) 투영"
                        )
                    ),
                }
            )

        contracts[qid] = QueryEvalContract(
            query_id=qid,
            query=str(q["query"]),
            category=str(q.get("category", "")),
            expected_doc_ids=tuple(str(d) for d in q.get("expected_doc_ids", [])),
            gold_keywords=kws,
            legacy_groups=legacy_groups,
            unified_groups=tuple(u_groups),
        )
    return contracts, mapping_audit_rows


def _text_satisfies_bound_targets(
    doc_id: str,
    loc: str,
    text: str,
    group: UnifiedGroupContract,
) -> bool:
    if (doc_id, loc) not in group.allowed_locations:
        return False
    norm_ht = _norm_ws(text)
    if not norm_ht:
        return False
    if group.bound_targets:
        for t_doc, t_loc, t_gold, t_terms in group.bound_targets:
            if (doc_id, loc) != (t_doc, t_loc):
                continue
            if t_terms:
                low = text.lower()
                if all(t.lower() in low for t in t_terms):
                    return True
                continue
            if t_gold:
                min_req = max(20, min(210, int(0.45 * min(len(t_gold), len(norm_ht)))))
                if _longest_common_chars(t_gold, norm_ht) >= min_req:
                    return True
        return False
    return False


def _hit_satisfies_unified_group(hit: GuidelineHit, group: UnifiedGroupContract) -> bool:
    loc = canonical_location(hit.doc_id, hit.section)
    return _text_satisfies_bound_targets(hit.doc_id, loc, hit.text, group)


def _hit_satisfies_delivered_group(hit: GuidelineHit, group: UnifiedGroupContract) -> bool:
    loc = canonical_location(hit.doc_id, hit.section)
    return _text_satisfies_bound_targets(hit.doc_id, loc, hit.text[:HIT_TEXT_MAX], group)


def _hit_satisfies_source_pos_group(hit: GuidelineHit, group: UnifiedGroupContract) -> bool:
    loc = canonical_location(hit.doc_id, hit.section)
    return (hit.doc_id, loc) in group.allowed_locations


def evaluate_with_contract(
    contracts: dict[str, QueryEvalContract],
    pos_qs: Sequence[dict[str, Any]],
    ranked_by_qid: dict[str, list[GuidelineHit]],
    latencies_ms: Sequence[float],
    *,
    include_legacy: bool = True,
) -> dict[str, Any]:
    """공통 규격(`unified_span_loc`), `source_pos`, 선택적 `legacy_v22`를 동시 집계한다."""
    n = len(pos_qs)
    doc_hit3 = 0
    mrr_sum = 0.0

    u_exact3 = 0
    u_exact5 = 0
    u_cand10 = 0
    u_cand_miss = 0
    u_rank_miss = 0
    deliv_exact3 = 0

    sp_exact3 = 0
    sp_exact5 = 0
    sp_cand10 = 0

    leg_exact3 = 0
    leg_exact5 = 0
    leg_cand10 = 0

    ko_en_total = 0
    ko_en_u_exact3 = 0
    multi_total = 0
    multi_u_exact3 = 0

    top3_over_800 = 0
    top3_total = 0
    payload_chars: list[int] = []
    kw_loss_800 = 0

    u_exact3_qids: list[str] = []
    u_failed3_qids: list[str] = []
    u_cand_miss_qids: list[str] = []
    u_rank_miss_qids: list[str] = []
    legacy_vs_unified_diffs: list[dict[str, Any]] = []
    per_query: list[dict[str, Any]] = []

    for q in pos_qs:
        qid = str(q["query_id"])
        ct = contracts[qid]
        hits = ranked_by_qid.get(qid, [])
        h10 = hits[:10]
        h5 = hits[:5]
        h3 = hits[:3]

        expected_docs = set(ct.expected_doc_ids)
        dh3 = any(h.doc_id in expected_docs for h in h3)
        if dh3:
            doc_hit3 += 1

        # Unified Span+Location evaluation (fail closed on empty groups)
        if not ct.unified_groups:
            u3 = u5 = u10 = d3 = False
        else:
            u3 = all(any(_hit_satisfies_unified_group(h, g) for h in h3) for g in ct.unified_groups)
            u5 = all(any(_hit_satisfies_unified_group(h, g) for h in h5) for g in ct.unified_groups)
            u10 = all(
                any(_hit_satisfies_unified_group(h, g) for h in h10) for g in ct.unified_groups
            )
            d3 = all(
                any(_hit_satisfies_delivered_group(h, g) for h in h3) for g in ct.unified_groups
            )
        if d3:
            deliv_exact3 += 1
        if u3:
            u_exact3 += 1
            u_exact3_qids.append(qid)
        else:
            u_failed3_qids.append(qid)
            if u10:
                u_rank_miss += 1
                u_rank_miss_qids.append(qid)
            else:
                u_cand_miss += 1
                u_cand_miss_qids.append(qid)
        if u5:
            u_exact5 += 1
        if u10:
            u_cand10 += 1

        # Source-Position only evaluation
        if not ct.unified_groups:
            sp3 = sp5 = sp10 = False
        else:
            sp3 = all(
                any(_hit_satisfies_source_pos_group(h, g) for h in h3) for g in ct.unified_groups
            )
            sp5 = all(
                any(_hit_satisfies_source_pos_group(h, g) for h in h5) for g in ct.unified_groups
            )
            sp10 = all(
                any(_hit_satisfies_source_pos_group(h, g) for h in h10) for g in ct.unified_groups
            )
        if sp3:
            sp_exact3 += 1
        if sp5:
            sp_exact5 += 1
        if sp10:
            sp_cand10 += 1

        # MRR@10 based on first hit satisfying any unified group
        rr = 0.0
        for idx, h in enumerate(h10, start=1):
            if any(_hit_satisfies_unified_group(h, g) for g in ct.unified_groups):
                rr = 1.0 / idx
                break
        mrr_sum += rr

        # Legacy v2.2 Chunk ID evaluation
        l3 = l5 = l10 = False
        if include_legacy:
            raw_grps = q.get("passage_groups") or []
            _, _, l3 = evaluate_passage_groups(
                [(h.doc_id, h.section) for h in h3], raw_grps, apply_glim_table5_mapping=True
            )
            _, _, l5 = evaluate_passage_groups(
                [(h.doc_id, h.section) for h in h5], raw_grps, apply_glim_table5_mapping=True
            )
            _, _, l10 = evaluate_passage_groups(
                [(h.doc_id, h.section) for h in h10], raw_grps, apply_glim_table5_mapping=True
            )
            if l3:
                leg_exact3 += 1
            if l5:
                leg_exact5 += 1
            if l10:
                leg_cand10 += 1
            if l3 != u3 or l5 != u5 or l10 != u10:
                legacy_vs_unified_diffs.append(
                    {
                        "query_id": qid,
                        "legacy": {"e3": l3, "e5": l5, "c10": l10},
                        "unified": {"e3": u3, "e5": u5, "c10": u10},
                    }
                )

        has_ko = any("\uac00" <= ch <= "\ud7a3" for ch in ct.query)
        if has_ko and expected_docs.intersection({"espen_geriatrics", "glim_2025"}):
            ko_en_total += 1
            if u3:
                ko_en_u_exact3 += 1
        if len(ct.unified_groups) >= 2 or len(expected_docs) >= 2:
            multi_total += 1
            if u3:
                multi_u_exact3 += 1

        top3_total += len(h3)
        top3_over_800 += sum(1 for h in h3 if len(h.text) > HIT_TEXT_MAX)
        payload_chars.append(sum(min(len(h.text), HIT_TEXT_MAX) for h in h3))
        if ct.gold_keywords:
            full_txt = " ".join(h.text.lower() for h in h3)
            trunc_txt = " ".join(h.text[:HIT_TEXT_MAX].lower() for h in h3)
            p_full = {kw.lower() for kw in ct.gold_keywords if kw.lower() in full_txt}
            p_trunc = {kw.lower() for kw in ct.gold_keywords if kw.lower() in trunc_txt}
            if p_full - p_trunc:
                kw_loss_800 += 1

        per_query.append(
            {
                "query_id": qid,
                "doc_hit3": dh3,
                "unified_e3": u3,
                "unified_e5": u5,
                "unified_c10": u10,
                "source_pos_e3": sp3,
                "legacy_e3": l3 if include_legacy else None,
                "top3_refs": [f"{h.doc_id}::{h.section}" for h in h3],
                "top3_chars": [len(h.text) for h in h3],
            }
        )

    lats = list(latencies_ms)
    res: dict[str, Any] = {
        "n_positive": n,
        "doc_hit_at_3": doc_hit3,
        "doc_hit_at_3_rate": round(doc_hit3 / max(1, n), 4),
        "unified_exact_at_3": u_exact3,
        "unified_exact_at_3_pct": round((100.0 * u_exact3) / max(1, n), 1),
        "delivered_exact_at_3": deliv_exact3,
        "delivered_exact_at_3_pct": round((100.0 * deliv_exact3) / max(1, n), 1),
        "unified_exact_at_5": u_exact5,
        "unified_exact_at_5_pct": round((100.0 * u_exact5) / max(1, n), 1),
        "unified_cand_at_10": u_cand10,
        "unified_cand_at_10_pct": round((100.0 * u_cand10) / max(1, n), 1),
        "unified_candidate_miss": u_cand_miss,
        "unified_ranking_miss": u_rank_miss,
        "source_pos_exact_at_3": sp_exact3,
        "source_pos_exact_at_5": sp_exact5,
        "source_pos_cand_at_10": sp_cand10,
        "mrr_at_10": round(mrr_sum / max(1, n), 4),
        "ko_en_exact3": f"{ko_en_u_exact3}/{ko_en_total}",
        "multi_exact3": f"{multi_u_exact3}/{multi_total}",
        "top3_over_800_count": top3_over_800,
        "top3_total_chunks": top3_total,
        "top3_over_800_rate": (
            f"{top3_over_800}/{top3_total} "
            f"({round((100.0 * top3_over_800) / max(1, top3_total), 1)}%)"
        ),
        "avg_agent_payload_chars": round(sum(payload_chars) / max(1, len(payload_chars)), 1),
        "kw_loss_at_800_count": kw_loss_800,
        "latency_mean_ms": round(sum(lats) / max(1, len(lats)), 2) if lats else 0.0,
        "latency_p50_ms": round(sorted(lats)[len(lats) // 2], 2) if lats else 0.0,
        "latency_p95_ms": _percentile(lats, 95.0),
        "unified_exact3_qids": u_exact3_qids,
        "unified_failed3_qids": u_failed3_qids,
        "unified_cand_miss_qids": u_cand_miss_qids,
        "unified_rank_miss_qids": u_rank_miss_qids,
        "per_query": per_query,
    }
    if include_legacy:
        res["legacy_exact_at_3"] = leg_exact3
        res["legacy_exact_at_5"] = leg_exact5
        res["legacy_cand_at_10"] = leg_cand10
        res["legacy_vs_unified_diffs"] = legacy_vs_unified_diffs
    return res
