"""v0.5.6 `GUIDELINE_SEARCH=local_hybrid` 엔드투엔드 통합 준비성 검증 테스트.

가상 환자(SQLite 시드 + 모의 섭취 기록) → 추천 Agent 도구(`get_intake_summary` ·
`search_guidelines`) → 신규 로컬 RAG(`LocalHybridGuidelineSearch`) → `EvidenceRef` 역조회 →
추천 카드 생성기(`AgentRecommendationGenerator` with scripted mock LLM, 유료 API 호출 $0) →
기존 HTTP API (`/api/patients`, `/api/recommendations`, `/confirm`) 호환성과 의사 수동 확정
정책 유지를 일괄 검증한다.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from app.config import DEFAULT_SEED_PATH, Settings, storage_paths
from app.main import create_app
from app.nutrition.engine import RuleBasedNutritionEngine
from app.recommender.agent.graph import build_chat_agent
from app.recommender.agent.tools import (
    HIT_TEXT_MAX,
    SEARCH_TOOL,
    SUMMARY_TOOL,
    PatientScope,
    build_patient_tools,
)
from app.recommender.agent_generator import AgentRecommendationGenerator
from app.recommender.local_hybrid_search import (
    LocalHybridGuidelineSearch,
    index_local_guideline_sources,
)
from app.recommender.retrieval_guard import CitationStatus, verify_evidence_refs
from app.services.chat import SqliteChatCards
from app.services.fake_patient_data import FakePatientData
from app.services.ports import EvidenceRef
from app.storage.seed import build_database, load_seed_file
from tests.agent.payloads import mocked_real_model, text_reply, tool_reply
from tests.agent.support import ScriptedModel, body, tool_call_message
from tests.conftest import disable_dotenv
from tests.storage.demo import DEMO
from tests.test_chroma_search import _seed_sample_xml_sources
from tests.test_local_hybrid_search import _StubLocalEmbeddingBackend


@pytest.fixture
def local_hybrid_env(
    clean_settings_env: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[tuple[Settings, _StubLocalEmbeddingBackend]]:
    disable_dotenv()
    var_dir = tmp_path / "var"
    var_dir.mkdir(parents=True)
    app_db = var_dir / "app.db"
    build_database(app_db, load_seed_file(DEFAULT_SEED_PATH), DEMO, RuleBasedNutritionEngine())

    sources_dir = tmp_path / "rag_sources"
    manifest_path = tmp_path / "manifest.json"
    local_idx_dir = var_dir / "local_guidelines"
    _seed_sample_xml_sources(sources_dir, manifest_path=manifest_path)

    stub_backend = _StubLocalEmbeddingBackend(dimension=64)
    index_local_guideline_sources(
        sources_dir=sources_dir,
        persist_dir=local_idx_dir,
        manifest_path=manifest_path,
        embedding_backend=stub_backend,
    )
    clean_settings_env.setenv("VAR_DIR", str(var_dir))
    clean_settings_env.setenv("DEMO_DATE", DEMO.isoformat())
    clean_settings_env.setenv("INTAKE_ADAPTER", "fake")
    clean_settings_env.setenv("NUTRITION_ENGINE", "rule")
    clean_settings_env.setenv("PATIENT_DATA", "sqlite")
    clean_settings_env.setenv("GUIDELINE_SEARCH", "local_hybrid")
    clean_settings_env.setenv("RAG_SOURCES_DIR", str(sources_dir))
    clean_settings_env.setenv("RAG_MANIFEST_PATH", str(manifest_path))
    clean_settings_env.setenv("RAG_LOCAL_INDEX_DIR", str(local_idx_dir))
    clean_settings_env.setenv("RAG_LOCAL_MIN_SCORE", "0.05")
    yield Settings(_env_file=None), stub_backend


async def test_e2e_mock_patient_tray_agent_tools_card_generator_and_confirm_flow(
    local_hybrid_env: tuple[Settings, _StubLocalEmbeddingBackend],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1.백엔드 기동 → 2.섭취 조회 → 3.search_guidelines → 4.로컬RAG → 5.EvidenceRef →
    6.추천생성기(모의 LLM) → 7.API/UI 호환 → 8.의료진 검토·수동 확정 흐름 통합 검증."""
    import json

    from app.recommender import local_hybrid_search

    settings, stub_backend = local_hybrid_env
    monkeypatch.setattr(
        local_hybrid_search,
        "OnnxLocalEmbeddingModel",
        lambda spec, **_: stub_backend,
    )

    # 1. FastAPI 기동 (`GUIDELINE_SEARCH=local_hybrid`)
    app = create_app(settings)
    assert isinstance(app.state.guideline_search, LocalHybridGuidelineSearch)
    searcher: LocalHybridGuidelineSearch = app.state.guideline_search

    with TestClient(app) as client:
        # 2. 모의 식판 섭취 요약/환자 API 조회
        health = client.get("/api/health")
        assert health.status_code == 200
        patients_resp = client.get("/api/patients")
        assert patients_resp.status_code == 200
        patients = patients_resp.json()
        assert isinstance(patients, list) and patients
        target_patient_id = patients[0]["patient_id"]

        # 3~4. Agent 도구(`get_intake_summary` → `search_guidelines`) 호출 + 5. EvidenceRef 검증
        cards = SqliteChatCards(
            app.state.runtime,
            target_patient_id,
            "e2e-v056-thread",
        )
        scope = PatientScope(
            patient_id=target_patient_id,
            thread_id="e2e-v056-thread",
            on=DEMO,
            patient_data=app.state.patient_data,
            guideline_search=searcher,
            cards=cards,
        )
        tools = build_patient_tools(scope)
        tools_by_name = {t.name: t for t in tools}

        summary_raw = await tools_by_name[SUMMARY_TOOL].ainvoke({"days": 7})
        assert "daily" in str(summary_raw)

        search_raw = await tools_by_name[SEARCH_TOOL].ainvoke(
            {"query": "노인 단백질 섭취 부족 식사 강화 경구영양보충"}
        )
        search_payload = json.loads(search_raw) if isinstance(search_raw, str) else body(search_raw)
        assert search_payload["status"] == "found"
        assert "requires_clinical_review" not in search_payload
        assert search_payload["hits"]
        first_hit = search_payload["hits"][0]
        assert len(first_hit["text"]) <= HIT_TEXT_MAX

        audit = await verify_evidence_refs(
            [EvidenceRef(doc_id=first_hit["doc_id"], section=first_hit["section"])],
            searcher,
        )
        assert audit.can_display_as_official is True
        assert audit.checks[0].status is CitationStatus.VERIFIED_OFFICIAL

        # 6. 모의 LLM 기반 AgentRecommendationGenerator 및 /recommendation/regenerate API 호출
        card_payload = {
            "items": [
                {
                    "item_id": "local_fortify_1",
                    "type": "food_fortification",
                    "title": "식사 강화 7일",
                    "detail": "식사 및 경구영양보충으로 단백질 섭취를 보완한다.",
                    "duration_days": 7,
                    "review_date": None,
                    "evidence": [{"doc_id": first_hit["doc_id"], "section": first_hit["section"]}],
                }
            ],
            "cautions": ["초안 권고는 의료진 검토 후 화면에서 수동 확정합니다."],
        }
        mock_card_llm, _ = mocked_real_model(
            (
                tool_reply(
                    "sig-1",
                    ("tc_1", SUMMARY_TOOL, {"days": 7}),
                    (
                        "tc_2",
                        SEARCH_TOOL,
                        {"query": "노인 단백질 섭취 부족 식사 강화 경구영양보충"},
                    ),
                ),
                text_reply("sig-2", json.dumps(card_payload, ensure_ascii=False)),
            )
        )
        gen = AgentRecommendationGenerator(
            model=mock_card_llm,
            patient_data=app.state.patient_data,
            guideline_search=searcher,
        )
        from dataclasses import replace

        monkeypatch.setattr(
            app.state,
            "recommendation_deps",
            replace(app.state.recommendation_deps, generator=gen),
        )
        regen_resp = client.post(f"/api/patients/{target_patient_id}/recommendation/regenerate")
        assert regen_resp.status_code == 201
        saved_card = regen_resp.json()
        assert saved_card["status"] == "active"
        assert saved_card["items"][0]["evidence"] == [
            {"doc_id": first_hit["doc_id"], "section": first_hit["section"]}
        ]

        # 7~8. 기존 API 호환 조회 & 의사 수동 확정(Prescription 생성, 201)
        detail = client.get(f"/api/patients/{target_patient_id}")
        assert detail.status_code == 200
        rec_resp = client.get(f"/api/patients/{target_patient_id}/recommendation")
        assert rec_resp.status_code == 200
        rec = rec_resp.json()
        assert rec["recommendation_id"] == saved_card["recommendation_id"]
        assert rec["status"] == "active"

        confirm_resp = client.post(
            f"/api/recommendations/{saved_card['recommendation_id']}/confirm",
            json={
                "item_ids": ["local_fortify_1"],
                "expected_updated_at": rec["updated_at"],
            },
        )
        assert confirm_resp.status_code == 201
        assert confirm_resp.json()["patient_id"] == target_patient_id

        # 8b. 검색 장애(SEARCH_ERROR) 시 Agent 대화 흐름이 오류를 인지하고 보류 응답을 내는지 확인
        searcher_err = LocalHybridGuidelineSearch(
            persist_dir=storage_paths(settings).app_db.parent / "local_guidelines",
            embedding_backend=_StubLocalEmbeddingBackend(dimension=64, fail_query=True),
        )
        err_scope = PatientScope(
            patient_id="NS01",
            thread_id="err-check",
            on=DEMO,
            patient_data=FakePatientData(),
            guideline_search=searcher_err,
            cards=cards,
        )
        from langgraph.checkpoint.memory import InMemorySaver

        chat_agent = build_chat_agent(
            ScriptedModel(
                script=[
                    (None, tool_call_message(("tc_err", SEARCH_TOOL, {"query": "노인 식사 강화"}))),
                    (
                        None,
                        AIMessage(
                            "가이드라인 검색 오류가 발생해 "
                            "가짜 근거 없이 의료진 확인으로 보류합니다."
                        ),
                    ),
                ]
            ),
            build_patient_tools(err_scope),
            checkpointer=InMemorySaver(),
        )
        state = await chat_agent.ainvoke(
            {"messages": [{"role": "user", "content": "가이드라인 찾아줘"}]},
            config={"configurable": {"thread_id": "err-thread"}},
        )
        tool_msgs = [m for m in state["messages"] if getattr(m, "type", "") == "tool"]
        assert tool_msgs
        assert body(tool_msgs[0])["status"] == "search_error"
        assert "보류" in state["messages"][-1].content
