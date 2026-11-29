"""v0.5.3 예산 상한 가드(`BudgetCappedEmbeddingBackend`) 및 실험 유틸리티 회귀 테스트."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from app.recommender.chroma_search import EmbeddingUsageTracker
from app.recommender.guideline_types import GuidelineHit
from scripts.run_v053_experiments import (
    BudgetCappedEmbeddingBackend,
    BudgetExceededError,
    BudgetState,
    weighted_fuse_rrf,
)


class _CountingStubBackend:
    def __init__(self, tokens_per_call: int = 100_000) -> None:
        self.calls = 0
        self.tokens_per_call = tokens_per_call
        self.usage = EmbeddingUsageTracker()

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        self.usage.prompt_tokens += self.tokens_per_call
        return [[0.1, 0.2, 0.3, 0.4] for _ in texts]


def test_budget_cap_blocks_before_exceeding_limit_and_logs_jsonl(tmp_path: Path) -> None:
    log_path = tmp_path / "api_budget.jsonl"
    # $0.02 상한: text-embedding-3-large ($0.13 / 1M tokens) 기준 약 153,846 토큰
    state = BudgetState(max_budget_usd=0.02, log_path=log_path)
    inner = _CountingStubBackend(tokens_per_call=100_000)
    guarded = BudgetCappedEmbeddingBackend(inner, state)

    # 1회차: 100K 토큰($0.013) → 허용
    vecs = guarded.embed_texts(["short text"])
    assert len(vecs) == 1
    assert inner.calls == 1
    assert state.total_prompt_tokens == 100_000
    assert state.total_cost_usd == pytest.approx(0.013, abs=1e-5)

    # 2회차: 대량 배치(예상 > 100K 토큰 → 누적 > $0.02) → 호출 전 차단
    big_batch = ["x" * 200_000]
    with pytest.raises(BudgetExceededError, match="예산 상한 초과 차단"):
        guarded.embed_texts(big_batch)
    # 차단되었으므로 내부 API 호출 횟수가 증가하지 않아야 한다.
    assert inner.calls == 1

    lines = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 1
    assert lines[0]["cumulative_tokens"] == 100_000
    assert lines[0]["cumulative_usd"] == pytest.approx(0.013, abs=1e-5)


def test_weighted_fuse_rrf_respects_weights_and_deduplicates() -> None:
    h1 = GuidelineHit("doc_a", "p.1#c1", "alpha", "https://example.org/a")
    h2 = GuidelineHit("doc_b", "p.2#c1", "beta", "https://example.org/b")
    h3 = GuidelineHit("doc_c", "p.3#c1", "gamma", "https://example.org/c")

    # Dense 가중치가 더 높으면 Dense 1위(h2)가 BM25 1위(h1)보다 앞서야 한다.
    fused = weighted_fuse_rrf([h1, h3], [h2, h3], w_bm25=1.0, w_dense=1.5, rrf_k=60, limit=3)
    assert fused[0] == h3  # 양쪽 모두 2위 → 합산 점수 최고
    assert fused[1] == h2  # Dense 1위 (1.5/61) > BM25 1위 (1.0/61)
    assert fused[2] == h1
