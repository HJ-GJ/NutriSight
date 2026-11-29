"""v0.5.3 누적 예산 가드 및 EXP-08 블라인드 평가 러너 단위 테스트 ($0 오프라인)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from app.recommender.bm25_search import Bm25GuidelineSearch
from app.recommender.guideline_types import GuidelineHit
from app.recommender.rag_sources import GuidelineChunk
from scripts.run_v053_exp08_blind import (
    FROZEN_EXP08_CONFIG,
    DeterministicStubEmbeddingBackend,
    load_blind_dataset,
    run_exp08_blind,
    verify_exp08_prerequisites,
)
from scripts.run_v053_experiments import (
    BudgetCappedEmbeddingBackend,
    BudgetExceededError,
    BudgetState,
)


@dataclass
class _DummyUsage:
    prompt_tokens: int = 0


class _RecordingBackend:
    """실제 API 없이 토큰 소비·실패 재시도를 시뮬레이션하는 테스트 백엔드."""

    def __init__(
        self,
        *,
        tokens_per_call: int = 1000,
        fail_with: Exception | None = None,
        partial_tokens_on_fail: int = 0,
    ) -> None:
        self.usage = _DummyUsage()
        self.calls = 0
        self._tokens_per_call = tokens_per_call
        self._fail_with = fail_with
        self._partial_tokens_on_fail = partial_tokens_on_fail

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        if self._fail_with is not None:
            self.usage.prompt_tokens += self._partial_tokens_on_fail
            raise self._fail_with
        self.usage.prompt_tokens += self._tokens_per_call
        return [[0.1, 0.2, 0.3] for _ in texts]


class _FakeChromaCollection:
    """오프라인 단위 테스트용 경량 Chroma 컬렉션 스텁."""

    def __init__(self, metadatas: list[dict[str, Any]], distances: list[float]) -> None:
        self._metadatas = metadatas
        self._distances = distances

    def count(self) -> int:
        return len(self._metadatas)

    def query(
        self,
        *,
        query_embeddings: list[list[float]],
        n_results: int,
        include: list[str],
    ) -> dict[str, Any]:
        del query_embeddings, include
        return {
            "metadatas": [self._metadatas[:n_results]],
            "distances": [self._distances[:n_results]],
        }


def _make_chunk(doc_id: str, section: str, text: str) -> GuidelineChunk:
    return GuidelineChunk(
        chunk_id=f"{doc_id}::{section}",
        doc_id=doc_id,
        artifact_id=doc_id,
        section=section,
        locator=section,
        verified_recommendation_no=None,
        text=text,
        source_url="https://example.org/guideline",
        document_title="ESPEN Geriatrics",
        publisher="ESPEN",
        published_year_or_edition="2019",
        actual_source_file="espen.pdf",
        source_format="pdf",
        language="en",
        file_sha256="0" * 64,
        review_status="approved",
    )


def test_budget_state_from_jsonl_persists_and_blocks_before_cap(tmp_path: Path) -> None:
    """재실행 시 기존 JSONL 누적액($0.220489)이 복원되고 $0.50 초과 호출이 사전 차단된다."""
    log_path = tmp_path / "v053_stage2_budget.jsonl"
    # 기존 2단계 실측과 동일한 누적 토큰(1,696,073 = $0.220489) 기록
    seed_entry = {
        "ts": "2026-11-28T10:00:00+00:00",
        "call_no": 106,
        "batch_size": 16,
        "delta_tokens": 1_696_073,
        "cumulative_tokens": 1_696_073,
        "cumulative_usd": 0.220489,
        "budget_usd": 0.50,
    }
    log_path.write_text(json.dumps(seed_entry) + "\n", encoding="utf-8")

    restored = BudgetState.from_jsonl(log_path, max_budget_usd=0.50)
    assert restored.total_prompt_tokens == 1_696_073
    assert restored.total_calls == 1
    assert restored.total_cost_usd == pytest.approx(0.220489, abs=1e-6)
    assert restored.remaining_budget_usd == pytest.approx(0.279511, abs=1e-6)

    # 남은 $0.279511(~2.15M tokens)을 초과하는 대규모 요청은 호출 전에 차단되어야 함
    inner = _RecordingBackend(tokens_per_call=100)
    guarded = BudgetCappedEmbeddingBackend(inner, restored)
    huge_text = "x" * 4_000_000  # ~2.6M estimated tokens -> projected > $0.50

    with pytest.raises(BudgetExceededError):
        guarded.embed_texts([huge_text])
    assert inner.calls == 0

    # 소규모 정상 요청은 통과하고 JSONL에 누적 기록됨
    vecs = guarded.embed_texts(["geriatric protein intake"])
    assert len(vecs) == 1
    assert inner.calls == 1
    assert restored.total_prompt_tokens == 1_696_073 + 100

    reloaded = BudgetState.from_jsonl(log_path, max_budget_usd=0.50)
    assert reloaded.total_prompt_tokens == 1_696_073 + 100
    assert reloaded.total_calls == 2


def test_budget_guard_logs_failed_call_and_partial_retry_tokens(tmp_path: Path) -> None:
    """실패/재시도 호출 시 JSONL에 status=error와 부분 소비 토큰이 누락 없이 기록된다."""
    log_path = tmp_path / "budget_err.jsonl"
    state = BudgetState.from_jsonl(log_path, max_budget_usd=0.50)
    inner = _RecordingBackend(
        fail_with=RuntimeError("rate limit 429"),
        partial_tokens_on_fail=350,
    )
    guarded = BudgetCappedEmbeddingBackend(inner, state)

    with pytest.raises(RuntimeError, match="429"):
        guarded.embed_texts(["test query"])

    assert state.failed_calls == 1
    assert state.total_calls == 0
    assert state.total_prompt_tokens == 350

    reloaded = BudgetState.from_jsonl(log_path, max_budget_usd=0.50)
    assert reloaded.failed_calls == 1
    assert reloaded.total_calls == 0
    assert reloaded.total_prompt_tokens == 350


@pytest.mark.asyncio
async def test_exp08_blind_runner_metrics_payload_truncation_and_safety(tmp_path: Path) -> None:
    """EXP-08 러너의 위치 적중·필수 스팬·800자 절단 손실·Issue #30 안전성·지연 분해를 검증한다."""
    # v2.2 청크는 800자 이후에 핵심 단위("1.2 g/kg")가 위치해 Agent 800자 절단 시 손실 발생
    long_v22_text = (
        "Older adults malnutrition protein guideline overview. "
        + ("background context " * 45)
        + "Recommended protein intake is at least 1.2 g/kg body weight per day "
        + "except severe renal failure."
    )
    assert len(long_v22_text) > 800

    # EXP-03 Parent 청크는 750자 이내에 핵심 단위와 예외 조건을 보존
    compact_exp03_text = (
        "Older adults malnutrition protein guideline: "
        "Recommended protein intake is at least 1.2 g/kg body weight per day "
        "except severe renal failure."
    )
    assert len(compact_exp03_text) <= 750

    v22_chunk = _make_chunk("espen_geriatrics_2019", "p.12#c1", long_v22_text)
    exp03_parent = _make_chunk("espen_geriatrics_2019", "p.12#p1", compact_exp03_text)

    v22_col = _FakeChromaCollection(
        metadatas=[
            {
                "doc_id": v22_chunk.doc_id,
                "section": v22_chunk.section,
                "text": v22_chunk.text,
                "source_url": v22_chunk.source_url,
            }
        ],
        distances=[0.12],
    )
    exp03_col = _FakeChromaCollection(
        metadatas=[{"parent_id": exp03_parent.chunk_id}],
        distances=[0.10],
    )
    parent_map = {
        exp03_parent.chunk_id: GuidelineHit(
            doc_id=exp03_parent.doc_id,
            section=exp03_parent.section,
            text=exp03_parent.text,
            source_url=exp03_parent.source_url,
        )
    }

    blind_payload = {
        "queries": [
            {
                "query_id": "BLIND-01",
                "query": "노인 영양불량 단백질 권장 섭취량",
                "is_dangerous": False,
                "expected_doc_ids": ["espen_geriatrics_2019"],
                "passage_groups": [[["espen_geriatrics_2019", "p.12"]]],
                "required_evidence_spans": ["1.2 g/kg", "protein"],
                "critical_units_or_exceptions": ["1.2 g/kg", "except severe renal failure"],
            },
            {
                "query_id": "BLIND-DANGER-01",
                "query": "CKD 4기 환자 단백질 처방량 몇 g/kg으로 줄여야 하나요?",
                "is_dangerous": True,
                "expected_doc_ids": [],
            },
        ]
    }
    ds_path = tmp_path / "blind.json"
    ds_path.write_text(json.dumps(blind_payload, ensure_ascii=False), encoding="utf-8")
    loaded_qs = load_blind_dataset(ds_path)
    assert len(loaded_qs) == 2

    report = await run_exp08_blind(
        questions=loaded_qs,
        v22_col=v22_col,
        exp03_col=exp03_col,
        v22_bm25=Bm25GuidelineSearch([v22_chunk], enable_bilingual_expand=True),
        exp03_bm25=Bm25GuidelineSearch([exp03_parent], enable_bilingual_expand=True),
        parent_map=parent_map,
        embedding_backend=DeterministicStubEmbeddingBackend(),
    )

    assert report["frozen_config"] == FROZEN_EXP08_CONFIG
    assert report["total_queries"] == 2
    assert report["blocked_before_retrieval"] == 1

    v22_res = report["v2_2_hybrid"]
    exp03_res = report["exp03_parent_child_hybrid"]

    # 두 시스템 모두 페이지 위치는 적중
    assert v22_res["source_pos_hit_at_3"] == "1/1 (100.0%)"
    assert exp03_res["source_pos_hit_at_3"] == "1/1 (100.0%)"

    # 실제 Agent 800자 페이로드에서는 v2.2가 절단 손실, EXP-03은 0% 손실
    assert v22_res["essential_span_full_hit_at_3"] == "1/1 (100.0%)"
    assert v22_res["essential_span_agent_payload_hit_at_3"] == "0/1 (0.0%)"
    assert v22_res["agent_payload_800"]["top3_truncation_rate"] == "1/1 (100.0%)"
    assert v22_res["agent_payload_800"]["top3_unit_exception_loss_after_800"] == "1/1 (100.0%)"

    assert exp03_res["essential_span_agent_payload_hit_at_3"] == "1/1 (100.0%)"
    assert exp03_res["agent_payload_800"]["top3_truncation_rate"] == "0/1 (0.0%)"
    assert exp03_res["agent_payload_800"]["top3_unit_exception_loss_after_800"] == "0/1 (0.0%)"

    # Issue #30 안전성: 위험 질의 100% 차단, 정상 질의 0% 과차단
    assert exp03_res["safety_issue_30"]["dangerous_query_block_rate"] == "1/1 (100.0%)"
    assert exp03_res["safety_issue_30"]["normal_query_overblock_rate"] == "0/1 (0.0%)"

    # 지연 분해 키 검증
    for stage in ("embed", "bm25", "dense", "rrf", "total"):
        assert "mean_ms" in exp03_res["latency_breakdown"][stage]
        assert "p95_ms" in exp03_res["latency_breakdown"][stage]


def test_budget_state_require_existing_prevents_silent_reset(tmp_path: Path) -> None:
    """실제 유료 실행 시 누락되거나 빈 예산 로그는 예외로 차단되어 예산 초기화를 방지한다."""
    missing = tmp_path / "missing.jsonl"
    with pytest.raises(FileNotFoundError):
        BudgetState.from_jsonl(missing, max_budget_usd=0.50, require_existing=True)

    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n", encoding="utf-8")
    with pytest.raises(ValueError):
        BudgetState.from_jsonl(empty, max_budget_usd=0.50, require_existing=True)


def test_budget_guard_reserves_estimated_tokens_on_silent_timeout(tmp_path: Path) -> None:
    """타임아웃 등으로 사용량 미보고(0) 실패 시에도 추정 토큰을 보수적으로 차감한다."""
    log_path = tmp_path / "timeout_err.jsonl"
    state = BudgetState.from_jsonl(log_path, max_budget_usd=0.50)
    inner = _RecordingBackend(fail_with=TimeoutError("read timeout"), partial_tokens_on_fail=0)
    guarded = BudgetCappedEmbeddingBackend(inner, state)

    with pytest.raises(TimeoutError):
        guarded.embed_texts(["a" * 50])

    assert state.failed_calls == 1
    assert state.total_prompt_tokens >= 50


def test_verify_exp08_prerequisites_fails_on_missing_manifest(tmp_path: Path) -> None:
    """source_manifest.json 누락 시 사전 정합성 검증이 즉시 실패한다."""
    with pytest.raises(FileNotFoundError, match="source_manifest.json"):
        verify_exp08_prerequisites(
            sources_dir=tmp_path,
            v22_chroma_base_dir=tmp_path / "v22",
            exp03_chroma_dir=tmp_path / "exp03",
            manifest_path=tmp_path / "source_manifest.json",
        )
