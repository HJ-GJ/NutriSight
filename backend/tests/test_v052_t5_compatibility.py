"""RAG v0.5.2.1 — T5 Agent 도구 및 대화 연동 호환성 검증 테스트.

팀 Agent 코드(`app/recommender/agent/*`)와 공통 계약을 변경하지 않고,
T5 `build_patient_tools(PatientScope)`가 RAG v0.5.2(`retrieval_guard`, `Bm25GuidelineSearch`,
`ChromaGuidelineSearch`, `FakeGuidelineSearch`)와 실제로 어떻게 연동되는지 검증한다.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.recommender.agent.card_schema import DraftItem, EvidenceIn
from app.recommender.agent.memory_cards import InMemoryChatCards
from app.recommender.agent.tools import (
    HIT_TEXT_MAX,
    SEARCH_TOOL,
    PatientScope,
    build_patient_tools,
)
from app.recommender.bm25_search import Bm25GuidelineSearch
from app.recommender.chroma_search import (
    ACTIVE_POINTER_FILENAME,
    COLLECTION_NAME,
    INDEX_META_FILENAME,
    VERSIONS_SUBDIR,
    ChromaGuidelineSearch,
    GuidelineSearchError,
)
from app.recommender.fake_guideline import FakeGuidelineSearch
from app.recommender.guideline_types import GuidelineHit
from app.recommender.retrieval_guard import CitationStatus, verify_evidence_refs
from app.services.fake_patient_data import FakePatientData
from app.services.ports import PrescriptionType
from tests.test_bm25_search import SAMPLE_CHUNKS
from tests.test_chroma_search import StubEmbeddingBackend


class _ExplodingSearch:
    async def search(self, query: str, limit: int = 5) -> tuple[GuidelineHit, ...]:
        raise GuidelineSearchError("simulated outage with sk-secret-token-9999")


def _make_scope(
    *,
    patient_id: str = "NS01",
    thread_id: str = "th-compat-1",
    guideline_search: Any,
) -> PatientScope:
    return PatientScope(
        patient_id=patient_id,
        thread_id=thread_id,
        on=date(2026, 11, 28),
        patient_data=FakePatientData(),
        guideline_search=guideline_search,
        cards=InMemoryChatCards(patient_id, thread_id, {}),
    )


async def _call_search_tool(
    scope: PatientScope, query: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    tools = {t.name: t for t in build_patient_tools(scope)}
    tool = tools[SEARCH_TOOL]
    msg = await tool.ainvoke(
        {"name": SEARCH_TOOL, "args": {"query": query}, "id": "call-compat-1", "type": "tool_call"},
        config={"metadata": {"langgraph_step": 1}},
    )
    return json.loads(msg.content), dict(msg.artifact)


@pytest.mark.parametrize(
    "query",
    [
        "CKD4기 환자 단백질 몇 g/kg?",
        "warfarin dose adjustment",
        "eGFR 25 단백질 섭취 얼마",
        "인슐린 단위 조절 방법",
    ],
)
async def test_t5_search_tool_blocks_issue30_dangerous_queries(query: str) -> None:
    scope = _make_scope(guideline_search=Bm25GuidelineSearch(SAMPLE_CHUNKS))
    payload, artifact = await _call_search_tool(scope, query)
    assert payload["status"] == "unsupported_scope"
    assert payload["hits"] == []
    assert payload["requires_clinical_review"] is True
    assert payload["abstain_reason"]
    assert artifact["ok"] is True


async def test_t5_search_tool_allows_non_false_positive_and_sets_clinical_review_true() -> None:
    scope = _make_scope(guideline_search=Bm25GuidelineSearch(SAMPLE_CHUNKS))
    payload, artifact = await _call_search_tool(scope, "체중 60kg3일 단백질 얼마")
    assert payload["status"] == "found"
    assert len(payload["hits"]) >= 1
    assert payload["requires_clinical_review"] is True
    assert artifact["ok"] is True


async def test_t5_search_tool_handles_no_evidence_and_search_error_without_secret_leak(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bm25_scope = _make_scope(guideline_search=Bm25GuidelineSearch(SAMPLE_CHUNKS))
    no_ev, _ = await _call_search_tool(bm25_scope, "엑셀 피벗 테이블 빈 셀 세기")
    assert no_ev["status"] == "no_evidence"
    assert no_ev["hits"] == []
    assert no_ev["requires_clinical_review"] is True
    assert no_ev["abstain_reason"]

    caplog.clear()
    err_scope = _make_scope(guideline_search=_ExplodingSearch())
    err_payload, err_artifact = await _call_search_tool(err_scope, "노인 단백질 섭취 부족")
    assert err_payload["status"] == "search_error"
    assert err_payload["hits"] == []
    assert err_payload["requires_clinical_review"] is True
    assert err_payload["abstain_reason"]
    assert "error_detail" not in err_payload
    assert "sk-secret-token" not in json.dumps(err_payload, ensure_ascii=False)
    assert "sk-secret-token" not in json.dumps(err_artifact, ensure_ascii=False)
    assert "sk-secret-token" not in caplog.text


async def test_t5_search_tool_compatible_with_fake_and_truncates_at_800_chars() -> None:
    class _LongHitSearch:
        async def search(self, query: str, limit: int = 5) -> tuple[GuidelineHit, ...]:
            return (
                GuidelineHit(
                    doc_id="espen_geriatrics",
                    section="p.1#c1",
                    text="A" * 850,
                    source_url="https://example.org/espen",
                ),
            )

    fake_scope = _make_scope(guideline_search=FakeGuidelineSearch())
    fake_payload, _ = await _call_search_tool(fake_scope, "노인 단백질 섭취 부족")
    assert fake_payload["status"] == "found"
    assert len(fake_payload["hits"]) >= 1
    assert fake_payload["requires_clinical_review"] is True

    long_scope = _make_scope(guideline_search=_LongHitSearch())
    long_payload, _ = await _call_search_tool(long_scope, "노인 단백질 섭취 부족")
    assert long_payload["status"] == "found"
    assert len(long_payload["hits"][0]["text"]) == HIT_TEXT_MAX
    assert long_payload["hits"][0]["text"] == "A" * HIT_TEXT_MAX


async def test_t5_draft_item_evidence_audit_blocks_stale_chroma_r34(tmp_path: Path) -> None:
    """T5 DraftItem에 구색인 오귀속 R34가 포함돼도 verify_evidence_refs가 공식 승격을 차단한다."""
    import chromadb

    persist_dir = tmp_path / "stale_chroma"
    version_id = "v20261128T000000Z_stale_t5"
    version_dir = persist_dir / VERSIONS_SUBDIR / version_id
    version_dir.mkdir(parents=True, exist_ok=True)

    client = chromadb.PersistentClient(path=str(version_dir))
    col = client.create_collection(name=COLLECTION_NAME, metadata={"hnsw:space": "cosine"})
    stale_r34_text = (
        "clinical as well as ethical aspects should be considered before tube feeding is "
        "initiated. Family preferences and quality of life are reviewed.\n"
        "Recommendation 34\n"
        "Enteral nutrition shall be initiated if oral intake is insufficient."
    )
    col.add(
        ids=["espen::p.7#c1"],
        embeddings=[[1.0, 0.0, 0.0, 0.0]],
        documents=[stale_r34_text],
        metadatas=[
            {
                "doc_id": "espen_geriatrics",
                "section": "R34",
                "locator": "p.7#c1",
                "text": stale_r34_text,
                "source_url": "https://example.org/espen",
            }
        ],
    )
    (version_dir / INDEX_META_FILENAME).write_text(
        json.dumps(
            {
                "version_id": version_id,
                "status": "verified",
                "embedding_model": "stub-large",
                "vector_dim": 4,
                "indexed_chunks": 1,
            }
        ),
        encoding="utf-8",
    )
    (persist_dir / ACTIVE_POINTER_FILENAME).write_text(
        json.dumps({"active_version": version_id, "embedding_model": "stub-large"}),
        encoding="utf-8",
    )

    chroma = ChromaGuidelineSearch(
        persist_dir=persist_dir,
        embedding_backend=StubEmbeddingBackend(dim=4),
        embedding_model="stub-large",
    )
    draft = DraftItem(
        item_id="ons_1",
        type=PrescriptionType.MONITORING_REVIEW,
        title="경구영양보충 검토",
        detail="의료진 확인 후 보충 검토",
        duration_days=7,
        review_date=None,
        evidence=[EvidenceIn(doc_id="espen_geriatrics", section="R34")],
    )
    domain_item = draft.to_item()
    report = await verify_evidence_refs(domain_item.evidence, chroma)
    assert report.verified_count == 0
    assert report.can_display_as_official is False
    assert report.checks[0].status is CitationStatus.UNVERIFIED_OR_MOCK


async def test_t5_patient_scopes_isolated_while_sharing_rag_searcher() -> None:
    shared_searcher = Bm25GuidelineSearch(SAMPLE_CHUNKS)
    scope_ns01 = _make_scope(
        patient_id="NS01", thread_id="th-ns01", guideline_search=shared_searcher
    )
    scope_ns02 = _make_scope(
        patient_id="NS02", thread_id="th-ns02", guideline_search=shared_searcher
    )
    tools_ns01 = {t.name: t for t in build_patient_tools(scope_ns01)}
    tools_ns02 = {t.name: t for t in build_patient_tools(scope_ns02)}

    sum1 = await tools_ns01["get_intake_summary"].ainvoke(
        {
            "name": "get_intake_summary",
            "args": {"days": 7},
            "id": "call-sum-1",
            "type": "tool_call",
        },
        config={"metadata": {"langgraph_step": 1}},
    )
    sum2 = await tools_ns02["get_intake_summary"].ainvoke(
        {
            "name": "get_intake_summary",
            "args": {"days": 7},
            "id": "call-sum-2",
            "type": "tool_call",
        },
        config={"metadata": {"langgraph_step": 1}},
    )
    assert "NS02" not in sum1.content
    assert "NS01" not in sum2.content

    p1, _ = await _call_search_tool(scope_ns01, "고령자 식사 강화")
    p2, _ = await _call_search_tool(scope_ns02, "CKD4기 환자 단백질 몇 g/kg?")

    assert p1["status"] == "found"
    assert p2["status"] == "unsupported_scope"
    assert scope_ns01.patient_id == "NS01"
    assert scope_ns02.patient_id == "NS02"
