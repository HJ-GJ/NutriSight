"""EXP-29: BGE-M3 및 Snowflake Arctic 독립 서브프로세스 런타임 자원·지연 벤치마크.

설계 원칙:
- v0.5.5에서 동일 프로세스 내 순차 로드 시 누적되던 `ru_maxrss`와 달리,
  모델별로 **완전히 분리된 독립 Python 서브프로세스**를 기동해 순수 독립 RAM(Peak RSS),
  CPU user/sys 시간, 모델 초기 로딩 시간, 캐시 로드 시간, Cold-start 및 Warm-query
  지연(Mean / P50 / P95), 질의당 반환 문맥 크기를 실측한다.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _worker_code() -> str:
    return r"""
import json, resource, statistics, sys, time
from pathlib import Path
import numpy as np
from app.recommender.bm25_search import Bm25GuidelineSearch
from scripts.run_v054_research import _rrf_with_scores
from scripts.v055.local_embeddings import (
    LocalVectorIndex,
    OnnxMultilingualEmbedder,
    load_local_model_specs,
)
from scripts.v056.chunking_pipeline import (
    build_parent_child_corpus,
    load_or_cache_source_units,
    restore_dedup_parents,
)

payload = json.loads(sys.stdin.read())
model_key = payload["model_key"]
cache_path = Path(payload["cache_path"])
queries = payload["queries"]
norm_queries = payload["norm_queries"]
parent_size = int(payload["parent_size"])
parent_overlap = int(payload["parent_overlap"])
child_size = int(payload["child_size"])
child_overlap = int(payload["child_overlap"])
rrf_w_b = float(payload["w_bm25"])
rrf_w_d = float(payload["w_dense"])
cand_k = int(payload["cand_k"])
use_norm = bool(payload["use_norm"])

error_msg = None
try:
    ru_start = resource.getrusage(resource.RUSAGE_SELF)
    t0_cpu = time.process_time()
    units, _ = load_or_cache_source_units()
    corpus = build_parent_child_corpus(
        units,
        parent_size=parent_size,
        parent_overlap=parent_overlap,
        child_size=child_size,
        child_overlap=child_overlap,
    )
    bm25 = Bm25GuidelineSearch(list(corpus.parents), enable_bilingual_expand=not use_norm)

    spec = next(s for s in load_local_model_specs() if s.model_key == model_key)
    embedder = OnnxMultilingualEmbedder(spec, intra_op_num_threads=2)
    t_load0 = time.perf_counter()
    embedder.ensure_loaded()
    model_load_seconds = round(time.perf_counter() - t_load0, 3)

    t_cache0 = time.perf_counter()
    npz = np.load(cache_path, allow_pickle=False)
    expected_keys = [f"{c.doc_id}::{c.section}" for c in corpus.child_as_chunks]
    cached_keys = [str(x) for x in npz["keys"].tolist()]
    if cached_keys != expected_keys:
        raise ValueError("Vector cache key mismatch with child corpus")
    vecs = np.asarray(npz["vectors"], dtype=np.float32)
    build_seconds = float(npz["build_seconds"][0]) if "build_seconds" in npz.files else 0.0
    cache_load_seconds = round(time.perf_counter() - t_cache0, 3)

    index = LocalVectorIndex(embedder=embedder, chunks=corpus.child_as_chunks, chunk_vectors=vecs)

    # First post-load query (BM25 + ONNX encode + Parent dedup + RRF)
    q0_dense = (
        (norm_queries[0].get("dense") or norm_queries[0].get("surface") or queries[0])
        if use_norm
        else queries[0]
    )
    b0_text = norm_queries[0]["bm25"] if use_norm else queries[0]
    import asyncio
    t_c0 = time.perf_counter()
    bh0 = asyncio.run(bm25.search(b0_text, limit=cand_k))
    ch0, _ = index.search_sync(q0_dense, limit=cand_k * 3)
    dh0, _ = restore_dedup_parents(ch0, corpus, limit=cand_k)
    _ = _rrf_with_scores(
        list(bh0), [h for h, _ in dh0], w_bm25=rrf_w_b, w_dense=rrf_w_d, rrf_k=60, limit=10
    )
    cold_start_ms = round((time.perf_counter() - t_c0) * 1000.0, 2)

    # Warm pass over all positive queries
    warm_ms = []
    ctx_chars = []
    for i, q in enumerate(queries):
        qt = (
            (norm_queries[i].get("dense") or norm_queries[i].get("surface") or q)
            if use_norm
            else q
        )
        bt = norm_queries[i]["bm25"] if use_norm else q
        tw0 = time.perf_counter()
        bh = asyncio.run(bm25.search(bt, limit=cand_k))
        ch, _ = index.search_sync(qt, limit=cand_k * 3)
        dh, _ = restore_dedup_parents(ch, corpus, limit=cand_k)
        fused = [
            h
            for h, _ in _rrf_with_scores(
                list(bh), [h for h, _ in dh], w_bm25=rrf_w_b, w_dense=rrf_w_d, rrf_k=60, limit=10
            )
        ]
        warm_ms.append((time.perf_counter() - tw0) * 1000.0)
        ctx_chars.append(sum(len(h.text) for h in fused[:3]))

    ordered = sorted(warm_ms)
    p50 = round(statistics.median(ordered), 2)
    p95 = round(ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))], 2)
    ru = resource.getrusage(resource.RUSAGE_SELF)
    peak_rss_kib = ru.ru_maxrss
    status_path = Path("/proc/self/status")
    if status_path.exists():
        for line in status_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmHWM:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    peak_rss_kib = int(parts[1])
                break
    rss_mib = round(peak_rss_kib / 1024.0, 2)
    cache_mib = round(cache_path.stat().st_size / (1024 * 1024), 2)
    out = {
        "status": "ok",
        "model_key": model_key,
        "independent_peak_rss_mb": rss_mib,
        "independent_peak_rss_mib": rss_mib,
        "cpu_time_seconds": round(time.process_time() - t0_cpu, 3),
        "cpu_user_seconds": round(ru.ru_utime - ru_start.ru_utime, 3),
        "cpu_sys_seconds": round(ru.ru_stime - ru_start.ru_stime, 3),
        "model_load_seconds": model_load_seconds,
        "cache_load_seconds": cache_load_seconds,
        "index_build_seconds": round(build_seconds, 3),
        "cold_start_query_ms": cold_start_ms,
        "warm_mean_ms": round(statistics.mean(warm_ms), 2),
        "warm_p50_ms": p50,
        "warm_p95_ms": p95,
        "avg_top3_context_chars": round(statistics.mean(ctx_chars), 1),
        "cache_size_mb": cache_mib,
        "cache_size_mib": cache_mib,
        "search_errors": 0,
        "memory_errors": 0,
    }
except Exception as exc:
    out = {
        "status": "error",
        "model_key": model_key,
        "error": f"{type(exc).__name__}: {exc}",
        "search_errors": 1,
        "memory_errors": 1 if isinstance(exc, MemoryError) else 0,
    }
print(json.dumps(out, ensure_ascii=False))
"""


def benchmark_model_isolated(
    *,
    model_key: str,
    cache_path: Path,
    queries: Sequence[str],
    norm_queries: Sequence[dict[str, str]],
    parent_size: int = 750,
    parent_overlap: int = 150,
    child_size: int = 400,
    child_overlap: int = 80,
    w_bm25: float = 1.0,
    w_dense: float = 1.0,
    cand_k: int = 10,
    use_norm: bool = True,
) -> dict[str, Any]:
    """단일 모델 벤치마크를 독립 서브프로세스로 실행해 순수 RSS·지연·CPU 사용량을 측정한다."""
    payload = {
        "model_key": model_key,
        "cache_path": str(cache_path),
        "queries": list(queries),
        "norm_queries": list(norm_queries),
        "parent_size": parent_size,
        "parent_overlap": parent_overlap,
        "child_size": child_size,
        "child_overlap": child_overlap,
        "w_bm25": w_bm25,
        "w_dense": w_dense,
        "cand_k": cand_k,
        "use_norm": use_norm,
    }
    t_wall0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _worker_code()],
            input=json.dumps(payload, ensure_ascii=False),
            cwd=str(BACKEND_DIR),
            capture_output=True,
            text=True,
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        return {
            "status": "error",
            "model_key": model_key,
            "error": "TimeoutExpired: subprocess exceeded 300s",
            "wall_seconds": round(time.perf_counter() - t_wall0, 3),
            "search_errors": 1,
            "memory_errors": 0,
        }
    wall_s = round(time.perf_counter() - t_wall0, 3)
    if proc.returncode != 0:
        return {
            "status": "error",
            "model_key": model_key,
            "returncode": proc.returncode,
            "stderr": proc.stderr[-500:],
            "wall_seconds": wall_s,
            "search_errors": 1,
            "memory_errors": 0,
        }
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if not lines:
        return {
            "status": "error",
            "model_key": model_key,
            "error": "Empty stdout from benchmark subprocess",
            "wall_seconds": wall_s,
            "search_errors": 1,
            "memory_errors": 0,
        }
    try:
        res = json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        return {
            "status": "error",
            "model_key": model_key,
            "error": f"Malformed JSON output: {exc}",
            "wall_seconds": wall_s,
            "search_errors": 1,
            "memory_errors": 0,
        }
    res["wall_seconds"] = wall_s
    return res
