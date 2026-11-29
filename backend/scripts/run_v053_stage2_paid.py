"""NutriSight RAG v0.5.3 2단계 유료 실험 러너 (승인 예산 $0.50 하드 가드).

실행 대상:
- 기존 v2.2 색인(900/180) Live Dense Top-10 기준선 (재색인 없음, 38질의 1회 임베딩 공유)
- EXP-02a: chunk_size=750, overlap=150 격리 재색인 (`var/exp_v053/exp02a_750`)
- EXP-02b: 권고/표 경계 구조 청킹 750/120 격리 재색인 (`var/exp_v053/exp02b_structured_750`)
- EXP-03: Parent-Child (Child 400/80 색인 → Parent <=750 반환, `var/exp_v053/exp03_parent_child`)

원칙:
- 기존 활성 Chroma 색인(`var/chroma_guidelines`, `var/eval_chroma_final`)은 일체 변경하지 않는다.
- 모든 OpenAI 임베딩 호출은 `BudgetCappedEmbeddingBackend(max_budget_usd=0.50)`를 거치며
  JSONL 실행 로그(`var/eval_reports/v053_stage2_budget.jsonl`)에 토큰·누적 비용을 기록한다.
- API 키는 절대 출력·저장하지 않는다.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from collections.abc import Sequence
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
    EmbeddingUsageTracker,
    OpenAIEmbeddingBackend,
    resolve_active_version_dir,
)
from app.recommender.guideline_types import GuidelineHit  # noqa: E402
from app.recommender.query_expander import expand_bilingual_query  # noqa: E402
from app.recommender.rag_sources import (  # noqa: E402
    DEFAULT_SOURCES_DIR,
    GuidelineChunk,
    chunk_text,
    load_guideline_chunks,
)
from scripts.eval_retrieval_upgrade import SPLITS  # noqa: E402
from scripts.run_v053_experiments import (  # noqa: E402
    DEFAULT_MAX_BUDGET_USD,
    HIT_TEXT_MAX,
    LARGE_USD_PER_1M_TOKENS,
    BudgetCappedEmbeddingBackend,
    BudgetState,
    _percentile,
    _structure_chunk_text,
    weighted_fuse_rrf,
)


def _read_api_key(key_file: Path) -> str:
    raw = key_file.read_text(encoding="utf-8").strip()
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if "=" in s:
            k, v = s.split("=", 1)
            if "OPENAI" in k.upper():
                val = v.strip().strip('"').strip("'")
                if val.startswith("sk-"):
                    return val
        if s.startswith("sk-"):
            return s
    raise ValueError("유효한 OpenAI API 키를 key_file에서 찾지 못했습니다.")


def _extract_page_or_table_tag(section: str) -> str:
    """원문 위치 기준 대조용 페이지/표/섹션 접두부를 추출한다 (예: p.12, xml:tbl:..., xml:s3)."""
    if "#" in section:
        return section.split("#", 1)[0]
    return section


def _eval_source_position(
    questions: list[dict[str, Any]],
    ranked_by_qid: dict[str, list[GuidelineHit]],
    latencies_ms: list[float],
    *,
    eval_top_k: int = 3,
) -> dict[str, Any]:
    """청크 ID 변경 시에도 공정하게 비교하는 원문 위치 + 필수 키워드 기준 평가."""
    pos_qs = [q for q in questions if not q.get("is_out_of_scope")]
    doc_hit1 = 0
    doc_hit3 = 0
    mrr_sum = 0.0
    pos_ev_at_k = 0
    kw_full_at_k = 0
    top_hits_total = 0
    top_hits_over_800 = 0
    kw_loss_at_800 = 0
    failed_qids: list[str] = []

    for q in pos_qs:
        qid = q["query_id"]
        expected_docs = set(q.get("expected_doc_ids", []))
        gold_kws = [kw.lower() for kw in q.get("gold_keywords", [])]
        groups = q.get("passage_groups") or []
        hits = ranked_by_qid.get(qid, [])

        top_k = hits[:eval_top_k]
        top_docs = [h.doc_id for h in top_k]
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

        # 원문 위치(페이지/표) + doc_id 매칭
        top_doc_loc = {(h.doc_id, _extract_page_or_table_tag(h.section)) for h in top_k}
        if groups:
            all_groups_ok = True
            for group in groups:
                group_matched = False
                for g_doc, g_sec in group:
                    g_loc = _extract_page_or_table_tag(g_sec)
                    if g_sec.startswith("table:"):
                        g_loc = "xml:tbl:" + g_sec.split(":", 1)[1]
                    if (g_doc, g_loc) in top_doc_loc:
                        group_matched = True
                        break
                if not group_matched:
                    all_groups_ok = False
                    break
        else:
            all_groups_ok = any(d in expected_docs for d in top_docs)

        if all_groups_ok:
            pos_ev_at_k += 1
        else:
            failed_qids.append(qid)

        full_joined = " ".join(h.text.lower() for h in hits[:3])
        trunc_joined = " ".join(h.text[:HIT_TEXT_MAX].lower() for h in hits[:3])
        if gold_kws and all(kw in full_joined for kw in gold_kws):
            kw_full_at_k += 1
        for h in hits[:3]:
            top_hits_total += 1
            if len(h.text) > HIT_TEXT_MAX:
                top_hits_over_800 += 1
        if gold_kws:
            p_full = {kw for kw in gold_kws if kw in full_joined}
            p_trunc = {kw for kw in gold_kws if kw in trunc_joined}
            if p_full - p_trunc:
                kw_loss_at_800 += 1

    n_pos = len(pos_qs)
    return {
        "n_positive": n_pos,
        "doc_hit_at_1": f"{doc_hit1}/{n_pos} ({round(100 * doc_hit1 / n_pos, 1)}%)",
        "doc_hit_at_3": f"{doc_hit3}/{n_pos} ({round(100 * doc_hit3 / n_pos, 1)}%)",
        "mrr": round(mrr_sum / n_pos, 4),
        f"source_pos_evidence_at_{eval_top_k}": (
            f"{pos_ev_at_k}/{n_pos} ({round(100 * pos_ev_at_k / n_pos, 1)}%)"
        ),
        "gold_kw_all_hit_at_3": f"{kw_full_at_k}/{n_pos} ({round(100 * kw_full_at_k / n_pos, 1)}%)",
        "top3_truncation_rate": (
            f"{top_hits_over_800}/{top_hits_total} "
            f"({round(100 * top_hits_over_800 / max(1, top_hits_total), 1)}%)"
        ),
        "top3_kw_loss_at_800": f"{kw_loss_at_800}/{n_pos}",
        "mean_ms": round(statistics.mean(latencies_ms), 2) if latencies_ms else 0.0,
        "p95_ms": _percentile(latencies_ms, 95),
        "failed_qids": failed_qids,
    }


def _build_isolated_chroma(
    persist_dir: Path,
    items: Sequence[tuple[str, str, dict[str, Any]]],
    backend: BudgetCappedEmbeddingBackend,
    *,
    batch_size: int = 64,
) -> tuple[Any, int, float]:
    """격리된 실험 디렉터리에 Chroma 코사인 컬렉션을 구축하고 (collection, tokens, usd)를 반환."""
    import chromadb

    persist_dir.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(persist_dir))
    existing = [c.name for c in client.list_collections()]
    if COLLECTION_NAME in existing:
        col = client.get_collection(name=COLLECTION_NAME)
        if col.count() == len(items):
            return col, 0, 0.0
        client.delete_collection(name=COLLECTION_NAME)

    col = client.create_collection(name=COLLECTION_NAME, metadata={"hnsw:space": "cosine"})
    tokens_before = backend.state.total_prompt_tokens
    for i in range(0, len(items), batch_size):
        batch = items[i : i + batch_size]
        docs = [doc_text for _, doc_text, _ in batch]
        vecs = backend.embed_texts(docs)
        col.add(
            ids=[cid for cid, _, _ in batch],
            embeddings=[list(v) for v in vecs],
            documents=docs,
            metadatas=[md for _, _, md in batch],
        )
    delta_tokens = backend.state.total_prompt_tokens - tokens_before
    delta_usd = round((delta_tokens / 1_000_000.0) * LARGE_USD_PER_1M_TOKENS, 5)
    return col, delta_tokens, delta_usd


def _query_chroma_top_k(
    col: Any,
    qvecs_by_qid: dict[str, list[float]],
    questions: list[dict[str, Any]],
    *,
    limit: int = 10,
    min_score: float = 0.40,
    parent_map: dict[str, GuidelineHit] | None = None,
) -> tuple[dict[str, list[GuidelineHit]], list[float]]:
    ranked: dict[str, list[GuidelineHit]] = {}
    lats: list[float] = []
    for q in questions:
        qid = q["query_id"]
        t0 = time.perf_counter()
        raw = col.query(
            query_embeddings=[qvecs_by_qid[qid]],
            n_results=min(limit * 2 if parent_map else limit, col.count()),
            include=["metadatas", "distances"],
        )
        lats.append((time.perf_counter() - t0) * 1000.0)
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
                    source_url=str(md["source_url"]),
                )
            key = (hit.doc_id, hit.section)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            hits.append(hit)
            if len(hits) >= limit:
                break
        ranked[qid] = hits
    return ranked, lats


def _make_structured_chunks(base_chunks: Sequence[GuidelineChunk]) -> list[GuidelineChunk]:
    out: list[GuidelineChunk] = []
    for c in base_chunks:
        pieces = _structure_chunk_text(c.text, chunk_size=750, chunk_overlap=120)
        base_loc = _extract_page_or_table_tag(c.locator)
        for idx, piece in enumerate(pieces, start=1):
            sec = f"{base_loc}#s{c.locator.split('#')[-1]}p{idx}"
            out.append(
                GuidelineChunk(
                    chunk_id=f"{c.artifact_id}::{sec}",
                    doc_id=c.doc_id,
                    artifact_id=c.artifact_id,
                    section=sec,
                    locator=sec,
                    verified_recommendation_no=None,
                    text=piece,
                    source_url=c.source_url,
                    document_title=c.document_title,
                    publisher=c.publisher,
                    published_year_or_edition=c.published_year_or_edition,
                    actual_source_file=c.actual_source_file,
                    source_format=c.source_format,
                    language=c.language,
                    file_sha256=c.file_sha256,
                    review_status=c.review_status,
                )
            )
    return out


async def main_async(args: argparse.Namespace) -> dict[str, Any]:
    import chromadb

    api_key = _read_api_key(Path(args.key_file))
    budget_log = Path("var/eval_reports/v053_stage2_budget.jsonl")
    budget_state = BudgetState.from_jsonl(budget_log, max_budget_usd=args.max_budget_usd)
    usage = EmbeddingUsageTracker()
    raw_backend = OpenAIEmbeddingBackend(
        api_key=api_key,
        model=DEFAULT_EMBEDDING_MODEL,
        usage_tracker=usage,
    )
    guarded = BudgetCappedEmbeddingBackend(raw_backend, budget_state)

    dataset = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    questions: list[dict[str, Any]] = [
        q for s in SPLITS for q in (dataset.get(f"{s}_queries") or [])
    ]

    # 1) 38문항 확장 질의 1회 임베딩 (전 실험 공유, ~$0.0003)
    expanded_queries = [expand_bilingual_query(q["query"]) for q in questions]
    q_tokens_before = budget_state.total_prompt_tokens
    t0 = time.perf_counter()
    q_vecs = guarded.embed_texts(expanded_queries)
    q_embed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    q_tokens = budget_state.total_prompt_tokens - q_tokens_before
    qvecs_by_qid = {q["query_id"]: q_vecs[i] for i, q in enumerate(questions)}

    # 2) 기존 v2.2 색인 Live Dense Top-10 기준선 (재색인 0원, 기존 색인 읽기 전용)
    base_chunks, _ = load_guideline_chunks(DEFAULT_SOURCES_DIR, chunk_size=900, chunk_overlap=180)
    bm25_base = Bm25GuidelineSearch(base_chunks, enable_bilingual_expand=True)
    bm25_base_res = {q["query_id"]: list(await bm25_base.search(q["query"], 10)) for q in questions}

    v22_dir, _ = resolve_active_version_dir("var/eval_chroma_final/text-embedding-3-large")
    v22_col = chromadb.PersistentClient(path=str(v22_dir)).get_collection(name=COLLECTION_NAME)
    v22_dense_top10, v22_lats = _query_chroma_top_k(v22_col, qvecs_by_qid, questions, limit=10)
    v22_hybrid = {
        q["query_id"]: weighted_fuse_rrf(
            bm25_base_res[q["query_id"]],
            v22_dense_top10[q["query_id"]],
            w_bm25=1.0,
            w_dense=1.5,
            rrf_k=60,
            limit=10,
        )
        for q in questions
    }

    # 3) EXP-02a: chunk_size=750, overlap=150 격리 재색인
    exp02a_chunks, _ = load_guideline_chunks(DEFAULT_SOURCES_DIR, chunk_size=750, chunk_overlap=150)
    exp02a_items = [
        (
            c.chunk_id,
            f"{c.document_title} ({c.section})\n{c.text}",
            {
                "doc_id": c.doc_id,
                "section": c.section,
                "text": c.text,
                "source_url": c.source_url,
            },
        )
        for c in exp02a_chunks
    ]
    col_02a, tok_02a, usd_02a = _build_isolated_chroma(
        Path("var/exp_v053/exp02a_750"), exp02a_items, guarded
    )
    bm25_02a = Bm25GuidelineSearch(exp02a_chunks, enable_bilingual_expand=True)
    bm25_02a_res = {q["query_id"]: list(await bm25_02a.search(q["query"], 10)) for q in questions}
    dense_02a, lats_02a = _query_chroma_top_k(col_02a, qvecs_by_qid, questions, limit=10)
    hybrid_02a = {
        q["query_id"]: weighted_fuse_rrf(
            bm25_02a_res[q["query_id"]],
            dense_02a[q["query_id"]],
            w_bm25=1.0,
            w_dense=1.5,
            rrf_k=60,
            limit=10,
        )
        for q in questions
    }

    # 4) EXP-02b: 권고/표 구조 경계 청킹 (750/120) 격리 재색인
    exp02b_chunks = _make_structured_chunks(base_chunks)
    exp02b_items = [
        (
            c.chunk_id,
            f"{c.document_title} ({c.section})\n{c.text}",
            {
                "doc_id": c.doc_id,
                "section": c.section,
                "text": c.text,
                "source_url": c.source_url,
            },
        )
        for c in exp02b_chunks
    ]
    col_02b, tok_02b, usd_02b = _build_isolated_chroma(
        Path("var/exp_v053/exp02b_structured_750"), exp02b_items, guarded
    )
    bm25_02b = Bm25GuidelineSearch(exp02b_chunks, enable_bilingual_expand=True)
    bm25_02b_res = {q["query_id"]: list(await bm25_02b.search(q["query"], 10)) for q in questions}
    dense_02b, lats_02b = _query_chroma_top_k(col_02b, qvecs_by_qid, questions, limit=10)
    hybrid_02b = {
        q["query_id"]: weighted_fuse_rrf(
            bm25_02b_res[q["query_id"]],
            dense_02b[q["query_id"]],
            w_bm25=1.0,
            w_dense=1.5,
            rrf_k=60,
            limit=10,
        )
        for q in questions
    }

    # 5) EXP-03: Parent-Child (Child 400/80 색인 → Parent <=750 반환) 격리 재색인
    parent_map: dict[str, GuidelineHit] = {}
    child_items: list[tuple[str, str, dict[str, Any]]] = []
    for p in exp02a_chunks:
        parent_map[p.chunk_id] = GuidelineHit(
            doc_id=p.doc_id, section=p.section, text=p.text, source_url=p.source_url
        )
        for c_idx, piece in enumerate(chunk_text(p.text, chunk_size=400, chunk_overlap=80), 1):
            child_items.append(
                (
                    f"{p.chunk_id}::ch{c_idx}",
                    f"{p.document_title} ({p.section})\n{piece}",
                    {"parent_id": p.chunk_id, "doc_id": p.doc_id, "section": p.section},
                )
            )
    col_03, tok_03, usd_03 = _build_isolated_chroma(
        Path("var/exp_v053/exp03_parent_child"), child_items, guarded
    )
    dense_03, lats_03 = _query_chroma_top_k(
        col_03, qvecs_by_qid, questions, limit=10, parent_map=parent_map
    )
    hybrid_03 = {
        q["query_id"]: weighted_fuse_rrf(
            bm25_02a_res[q["query_id"]],
            dense_03[q["query_id"]],
            w_bm25=1.0,
            w_dense=1.5,
            rrf_k=60,
            limit=10,
        )
        for q in questions
    }

    return {
        "executed_at_utc": datetime.now(UTC).isoformat(),
        "model": DEFAULT_EMBEDDING_MODEL,
        "budget_cap_usd": args.max_budget_usd,
        "actual_total_api_calls": budget_state.total_calls,
        "actual_total_prompt_tokens": budget_state.total_prompt_tokens,
        "actual_total_cost_usd": budget_state.total_cost_usd,
        "query_embed_38q": {"tokens": q_tokens, "elapsed_ms": q_embed_ms},
        "v22_live_top10_baseline": {
            "chunks": len(base_chunks),
            "reindex_tokens": 0,
            "reindex_usd": 0.0,
            "dense_top3": _eval_source_position(questions, v22_dense_top10, v22_lats, eval_top_k=3),
            "hybrid_top3": _eval_source_position(questions, v22_hybrid, v22_lats, eval_top_k=3),
            "hybrid_top5": _eval_source_position(questions, v22_hybrid, v22_lats, eval_top_k=5),
        },
        "exp02a_750": {
            "chunks": len(exp02a_chunks),
            "reindex_tokens": tok_02a,
            "reindex_usd": usd_02a,
            "dense_top3": _eval_source_position(questions, dense_02a, lats_02a, eval_top_k=3),
            "hybrid_top3": _eval_source_position(questions, hybrid_02a, lats_02a, eval_top_k=3),
            "hybrid_top5": _eval_source_position(questions, hybrid_02a, lats_02a, eval_top_k=5),
        },
        "exp02b_structured_750": {
            "chunks": len(exp02b_chunks),
            "reindex_tokens": tok_02b,
            "reindex_usd": usd_02b,
            "dense_top3": _eval_source_position(questions, dense_02b, lats_02b, eval_top_k=3),
            "hybrid_top3": _eval_source_position(questions, hybrid_02b, lats_02b, eval_top_k=3),
            "hybrid_top5": _eval_source_position(questions, hybrid_02b, lats_02b, eval_top_k=5),
        },
        "exp03_parent_child": {
            "parent_chunks": len(exp02a_chunks),
            "child_chunks": len(child_items),
            "reindex_tokens": tok_03,
            "reindex_usd": usd_03,
            "dense_top3": _eval_source_position(questions, dense_03, lats_03, eval_top_k=3),
            "hybrid_top3": _eval_source_position(questions, hybrid_03, lats_03, eval_top_k=3),
            "hybrid_top5": _eval_source_position(questions, hybrid_03, lats_03, eval_top_k=5),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="NutriSight RAG v0.5.3 2단계 유료 실험")
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--max-budget-usd", type=float, default=DEFAULT_MAX_BUDGET_USD)
    parser.add_argument("--out-json", default="var/eval_reports/v053_stage2_results.json")
    args = parser.parse_args()

    result = asyncio.run(main_async(args))
    out_path = Path(args.out_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
