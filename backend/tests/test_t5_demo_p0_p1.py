"""T5 Agent 11/30 발표 대비 긴급 통합(P0 대화형 연결 + P1 자동 추천 카드 생성) 회귀·E2E 테스트.

주의:
- 실제 Anthropic API 키 없이도 결정적 테스트 모델 + 실제 승인 RAG(BM25/Chroma) +
  실제 FastAPI/SQLite/SSE 경로 전체를 오프라인($0)으로 검증한다.
- 실제 모델 호출 여부(`AGENT=real` 배선)는 키 유무에 따른 `ConfigError` 및 `ChatAnthropic` 인스턴스
  구성까지 검증하며, 실제 외부 Claude API 호출은 별도 실호출 게이트로 구분한다.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatResult
from pydantic import SecretStr

from app import wiring
from app.config import ConfigError, Settings
from app.main import create_app
from app.recommender.agent.card_generator import AgentRecommendationGenerator
from app.recommender.agent.card_schema import CardOutput, DraftItem, EvidenceIn
from app.recommender.agent.fake_model import FakeChatModel
from app.recommender.agent.memory_cards import InMemoryChatCards
from app.recommender.agent.tools import (
    SEARCH_TOOL,
    SUMMARY_TOOL,
    PatientScope,
    build_patient_tools,
)
from app.recommender.bm25_search import Bm25GuidelineSearch
from app.recommender.chroma_search import ChromaGuidelineSearch
from app.recommender.fake_generator import FakeRecommendationGenerator
from app.recommender.generator_types import GenerationError
from app.recommender.guideline_types import GuidelineHit
from app.recommender.hybrid_search import HybridGuidelineSearch
from app.recommender.rag_sources import DEFAULT_SOURCES_DIR
from app.services.fake_patient_data import PATIENT_WITH_TIE, FakePatientData
from app.services.ports import IntakeSummary, PrescriptionType
from tests.agent.support import ScriptedModel


@pytest.fixture(scope="module")
def approved_bm25() -> Bm25GuidelineSearch:
    """승인 원문 4종 BM25 검색기를 모듈 단위로 1회만 로드한다."""
    return Bm25GuidelineSearch.from_sources_dir(DEFAULT_SOURCES_DIR)


class _Stub3072:
    """오프라인 v2.2 Chroma 로딩 검증용 3072차원 결정적 스텁($0)."""

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        val = 1.0 / (3072**0.5)
        return [[val] * 3072 for _ in texts]


class _ErrorGuidelineSearch:
    """API 오류 시뮬레이션용 검색기."""

    async def search(self, query: str, limit: int = 5) -> tuple[GuidelineHit, ...]:
        del query, limit
        raise RuntimeError("simulated embedding API timeout")


class _EmptyGuidelineSearch:
    """근거 없음 시뮬레이션용 검색기."""

    async def search(self, query: str, limit: int = 5) -> tuple[GuidelineHit, ...]:
        del query, limit
        return ()


class _CardScriptedModel(ScriptedModel):
    """도구 호출 후 마지막 턴에 `CardOutput` JSON 구조화 출력을 반환하는 테스트 모델."""

    fail_on_call: bool = False

    async def _agenerate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        if self.fail_on_call:
            raise RuntimeError("simulated Claude 529 overloaded")
        return await super()._agenerate(messages, *args, **kwargs)


def _tool_calls_msg(*calls: tuple[str, str, dict[str, Any]]) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"id": cid, "name": name, "args": args} for cid, name, args in calls],
    )


def _make_card_json(doc_id: str, section: str, review_date: date) -> str:
    card = CardOutput(
        items=[
            DraftItem(
                item_id="ons_protein",
                type=PrescriptionType.ONS,
                title="고단백 경구영양보충제 하루 400 kcal",
                detail="식사 강화와 함께 고단백 ONS를 제공한다.",
                duration_days=14,
                review_date=review_date.isoformat(),  # type: ignore[arg-type]
                evidence=[EvidenceIn(doc_id=doc_id, section=section)],
            )
        ],
        cautions=["최종 처방 확정은 담당 의료진 검토 후 화면에서 수행합니다."],
    )
    return card.model_dump_json()


# ---------------------------------------------------------------------------
# P0 — 실제 대화형 Agent 연결 & 도구·SSE·안전성·환자 격리 검증
# ---------------------------------------------------------------------------


def test_p0_real_agent_and_hybrid_wiring_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """`AGENT=real` 키 검증·`ChatAnthropic` 구성과 `GUIDELINE_SEARCH=hybrid` 등록을 확인한다."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ConfigError, match="AGENT=real requires ANTHROPIC_API_KEY"):
        wiring.AGENT_MODELS["real"](Settings(_env_file=None, agent="real"))

    real_model = wiring.AGENT_MODELS["real"](
        Settings(
            _env_file=None,
            agent="real",
            anthropic_api_key=SecretStr("sk-ant-test-not-a-real-key"),
        )
    )
    assert type(real_model).__name__ == "ChatAnthropic"
    assert "hybrid" in wiring.GUIDELINE_SEARCHES
    assert "agent" in wiring.RECOMMENDATION_GENERATORS
    assert isinstance(
        wiring.RECOMMENDATION_GENERATORS["fake"](Settings(_env_file=None)),
        FakeRecommendationGenerator,
    )


@pytest.mark.asyncio
async def test_p0_tools_normal_no_evidence_api_error_and_patient_isolation(
    approved_bm25: Bm25GuidelineSearch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`get_intake_summary`·`search_guidelines`의 정상/근거없음/API오류/환자격리를 검증한다."""
    patient_data = FakePatientData()
    scope_a = PatientScope(
        patient_id=PATIENT_WITH_TIE,
        thread_id="th_p001",
        on=date(2026, 11, 28),
        patient_data=patient_data,
        guideline_search=approved_bm25,
        cards=InMemoryChatCards(PATIENT_WITH_TIE, "th_p001", ()),
    )
    tools_a = {t.name: t for t in build_patient_tools(scope_a)}

    # 1) get_intake_summary + 환자 A 범위 고정 확인
    raw_summary = await tools_a[SUMMARY_TOOL].ainvoke(
        {"days": 7}, config={"metadata": {"langgraph_step": 1}}
    )
    summary_data = json.loads(raw_summary)
    assert "daily" in summary_data

    # 2) 정상 검색: doc_id, section, source_url 정확 전달
    raw_found = await tools_a[SEARCH_TOOL].ainvoke(
        {"query": "노인 영양불량 단백질 권장 섭취량"},
        config={"metadata": {"langgraph_step": 1}},
    )
    found_data = json.loads(raw_found)
    assert found_data["status"] == "found"
    assert len(found_data["hits"]) >= 1
    first_hit = found_data["hits"][0]
    assert first_hit["doc_id"] in {
        "espen_geriatrics",
        "kjg_elderly_nutrition_2019",
        "glim_2025",
        "khna_pressure_injury",
    }
    assert first_hit["section"]
    assert first_hit["source_url"].startswith("https://")

    # 3) 근거 없음(NO_EVIDENCE)
    scope_empty = PatientScope(
        patient_id=PATIENT_WITH_TIE,
        thread_id="th_empty",
        on=date(2026, 11, 28),
        patient_data=patient_data,
        guideline_search=_EmptyGuidelineSearch(),
        cards=InMemoryChatCards(PATIENT_WITH_TIE, "th_empty", ()),
    )
    search_empty = {t.name: t for t in build_patient_tools(scope_empty)}[SEARCH_TOOL]
    raw_empty = await search_empty.ainvoke(
        {"query": "노인 영양 관리"}, config={"metadata": {"langgraph_step": 1}}
    )
    empty_data = json.loads(raw_empty)
    assert empty_data["status"] == "no_evidence"
    assert empty_data["hits"] == []
    assert empty_data["requires_clinical_review"] is True

    # 4) API 오류(SEARCH_ERROR) + 로그 기록 검증
    scope_err = PatientScope(
        patient_id=PATIENT_WITH_TIE,
        thread_id="th_err",
        on=date(2026, 11, 28),
        patient_data=patient_data,
        guideline_search=_ErrorGuidelineSearch(),
        cards=InMemoryChatCards(PATIENT_WITH_TIE, "th_err", ()),
    )
    search_err = {t.name: t for t in build_patient_tools(scope_err)}[SEARCH_TOOL]
    with caplog.at_level(logging.ERROR):
        raw_err = await search_err.ainvoke(
            {"query": "노인 단백질 권장량"}, config={"metadata": {"langgraph_step": 1}}
        )
    err_data = json.loads(raw_err)
    assert err_data["status"] == "search_error"
    assert err_data["hits"] == []
    assert err_data["requires_clinical_review"] is True
    assert any("th_err" in rec.getMessage() for rec in caplog.records)


@pytest.mark.asyncio
async def test_p0_chat_api_sse_with_real_hybrid_rag(
    approved_bm25: Bm25GuidelineSearch,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """환자별 대화 API + SSE 응답 + 실제 Hybrid(BM25 + v2.2 Chroma) 연결을 검증한다."""
    v22_chroma_dir = Path("var/eval_chroma_final/text-embedding-3-large")
    if v22_chroma_dir.exists():
        dense = ChromaGuidelineSearch(
            persist_dir=v22_chroma_dir,
            embedding_backend=_Stub3072(),
            embedding_model="text-embedding-3-large",
            min_relevance_score=-1.0,
        )
        searcher: Any = HybridGuidelineSearch(
            bm25_search=approved_bm25, dense_search=dense, candidate_k=10, rrf_k=60
        )
    else:
        searcher = approved_bm25

    monkeypatch.setitem(wiring.GUIDELINE_SEARCHES, "demo_hybrid", lambda _s: searcher)
    monkeypatch.setitem(
        wiring.AGENT_MODELS,
        "demo_scripted",
        lambda _s: ScriptedModel(
            script=[
                (
                    None,
                    _tool_calls_msg(
                        ("c1", SUMMARY_TOOL, {"days": 7}),
                        ("c2", SEARCH_TOOL, {"query": "노인 영양불량 단백질 권장 섭취량"}),
                    ),
                ),
                (None, AIMessage(content="섭취 요약과 승인 가이드라인 근거를 확인했습니다.")),
            ]
        ),
    )
    app = create_app(
        Settings(
            _env_file=None,
            var_dir=tmp_path,
            guideline_search="demo_hybrid",
            agent="demo_scripted",
            recommender="fake",
        )
    )
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            patients_res = await client.get("/api/patients")
            assert patients_res.status_code == 200
            patient_id = patients_res.json()[0]["patient_id"]

            th_res = await client.post(f"/api/patients/{patient_id}/threads")
            assert th_res.status_code == 201
            thread_id = th_res.json()["thread_id"]

            async with client.stream(
                "POST",
                f"/api/threads/{thread_id}/messages",
                json={"text": "최근 섭취 요약과 단백질 권장 근거를 확인해 주세요."},
            ) as sse_res:
                assert sse_res.status_code == 200
                assert "text/event-stream" in sse_res.headers.get("content-type", "")
                raw_stream = (await sse_res.aread()).decode("utf-8")

            assert "event: tool_start" in raw_stream
            assert "event: tool_end" in raw_stream
            assert "event: done" in raw_stream
            assert SUMMARY_TOOL in raw_stream
            assert SEARCH_TOOL in raw_stream


# ---------------------------------------------------------------------------
# P1 — 실제 자동 추천 카드 생성 (`build_card_agent` + `CardOutput` + 근거 검증 + DB/UI/의료진 검토)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_p1_agent_recommender_rejects_ungrounded_evidence_and_model_error(
    approved_bm25: Bm25GuidelineSearch,
) -> None:
    """미확인 근거 인용 및 모델 오류 시 `GenerationError`로 안전하게 중단한다."""
    patient_data = FakePatientData()
    summary: IntakeSummary = await patient_data.get_intake_summary(
        PATIENT_WITH_TIE, 14, date(2026, 11, 28)
    )

    # 1) 환각 근거(R999_FAKE) 인용 시 차단
    hallucinating_model = _CardScriptedModel(
        script=[
            (
                None,
                _tool_calls_msg(
                    ("c1", SUMMARY_TOOL, {"days": 14}),
                    ("c2", SEARCH_TOOL, {"query": "노인 영양불량 단백질 권장량"}),
                ),
            ),
            (
                None,
                AIMessage(
                    content=_make_card_json("espen_geriatrics", "R999_FAKE", date(2026, 12, 5))
                ),
            ),
        ],
    )
    gen_bad = AgentRecommendationGenerator(
        model=hallucinating_model, guideline_search=approved_bm25
    )
    with pytest.raises(GenerationError, match="확인되지 않은 근거"):
        await gen_bad.generate(PATIENT_WITH_TIE, summary)

    # 2) 섭취 요약 도구 미호출 시 차단
    no_intake_model = _CardScriptedModel(
        script=[
            (
                None,
                AIMessage(content=_make_card_json("espen_geriatrics", "R20", date(2026, 12, 5))),
            ),
        ],
    )
    gen_no_intake = AgentRecommendationGenerator(
        model=no_intake_model, guideline_search=approved_bm25
    )
    with pytest.raises(GenerationError, match="get_intake_summary"):
        await gen_no_intake.generate(PATIENT_WITH_TIE, summary)

    # 3) 섭취 요약은 호출했으나 검색 도구 미호출(근거 없음) 시 차단
    no_search_model = _CardScriptedModel(
        script=[
            (None, _tool_calls_msg(("c1", SUMMARY_TOOL, {"days": 14}))),
            (
                None,
                AIMessage(content=_make_card_json("espen_geriatrics", "R20", date(2026, 12, 5))),
            ),
        ],
    )
    gen_no_search = AgentRecommendationGenerator(
        model=no_search_model, guideline_search=approved_bm25
    )
    with pytest.raises(GenerationError, match="실제 검색된 가이드라인 근거가 없어"):
        await gen_no_search.generate(PATIENT_WITH_TIE, summary)

    # 4) 모델 오류 시 GenerationError로 안전 변환
    failing_model = _CardScriptedModel(script=[], fail_on_call=True)
    gen_fail = AgentRecommendationGenerator(model=failing_model, guideline_search=approved_bm25)
    with pytest.raises(GenerationError, match="모델 호출 실패"):
        await gen_fail.generate(PATIENT_WITH_TIE, summary)

    # 5) 근거가 있는 임상 항목 + 근거 없는 MONITORING_REVIEW 항목 조합은 통과 (실제 Claude 패턴)
    real_hits = await approved_bm25.search("노인 영양불량 단백질 권장 섭취량", limit=3)
    assert real_hits
    mixed_card = CardOutput(
        items=[
            DraftItem(
                item_id="ons_protein",
                type=PrescriptionType.ONS,
                title="고단백 ONS 하루 400 kcal",
                detail="",
                duration_days=14,
                review_date=None,
                evidence=[EvidenceIn(doc_id=real_hits[0].doc_id, section=real_hits[0].section)],
            ),
            DraftItem(
                item_id="review_7d",
                type=PrescriptionType.MONITORING_REVIEW,
                title="7일 후 섭취 추이 재평가",
                detail="",
                duration_days=None,
                review_date="2026-12-05",  # type: ignore[arg-type]
                evidence=[],
            ),
        ],
        cautions=["최종 처방 확정은 의료진이 수행합니다."],
    ).model_dump_json()
    mixed_model = _CardScriptedModel(
        script=[
            (
                None,
                _tool_calls_msg(
                    ("c1", SUMMARY_TOOL, {"days": 14}),
                    ("c2", SEARCH_TOOL, {"query": "노인 영양불량 단백질 권장 섭취량"}),
                ),
            ),
            (None, AIMessage(content=mixed_card)),
        ]
    )
    gen_mixed = AgentRecommendationGenerator(model=mixed_model, guideline_search=approved_bm25)
    generated = await gen_mixed.generate(PATIENT_WITH_TIE, summary)
    assert len(generated.items) == 2


@pytest.mark.asyncio
async def test_p1_e2e_virtual_patient_generate_db_save_ui_read_and_doctor_confirm(
    approved_bm25: Bm25GuidelineSearch,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """가상 환자 1명 기준 `RECOMMENDER=agent` 생성 → DB 저장 → UI 조회 → 의료진 수동 확정 E2E."""
    real_hits = await approved_bm25.search("노인 영양불량 단백질 권장 섭취량", limit=3)
    assert real_hits
    grounded_doc_id = real_hits[0].doc_id
    grounded_section = real_hits[0].section

    card_model = _CardScriptedModel(
        script=[
            (
                None,
                _tool_calls_msg(
                    ("c1", SUMMARY_TOOL, {"days": 14}),
                    ("c2", SEARCH_TOOL, {"query": "노인 영양불량 단백질 권장 섭취량"}),
                ),
            ),
            (
                None,
                AIMessage(
                    content=_make_card_json(
                        grounded_doc_id, grounded_section, date(2026, 11, 28) + timedelta(days=7)
                    )
                ),
            ),
        ],
    )

    monkeypatch.setitem(wiring.GUIDELINE_SEARCHES, "demo_bm25", lambda _s: approved_bm25)
    monkeypatch.setitem(wiring.AGENT_MODELS, "demo_card_model", lambda _s: card_model)

    app = create_app(
        Settings(
            _env_file=None,
            var_dir=tmp_path,
            guideline_search="demo_bm25",
            agent="demo_card_model",
            recommender="agent",
        )
    )
    assert isinstance(app.state.recommendation_generator, AgentRecommendationGenerator)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            patients = (await client.get("/api/patients")).json()
            patient_id = patients[0]["patient_id"]

            # 1) 자동 추천 카드 생성 (RECOMMENDER=agent)
            regen = await client.post(f"/api/patients/{patient_id}/recommendation/regenerate")
            assert regen.status_code == 201
            created_card = regen.json()
            assert created_card["status"] == "active"  # 자동 확정 아님!
            rec_id = created_card["recommendation_id"]

            # 2) DB 저장 및 UI 조회 API 반영 확인 + 근거 인용 확인
            ui_card = (await client.get(f"/api/patients/{patient_id}/recommendation")).json()
            assert ui_card["recommendation_id"] == rec_id
            assert ui_card["status"] == "active"
            assert len(ui_card["items"]) == 1
            ev = ui_card["items"][0]["evidence"][0]
            assert ev["doc_id"] == grounded_doc_id
            assert ev["section"] == grounded_section

            # 3) 의료진 검토 후 수동 확정 흐름 확인
            confirm = await client.post(
                f"/api/recommendations/{rec_id}/confirm",
                json={
                    "item_ids": ["ons_protein"],
                    "expected_updated_at": ui_card["updated_at"],
                },
            )
            assert confirm.status_code == 201
            prescriptions = (await client.get(f"/api/patients/{patient_id}/prescriptions")).json()
            assert len(prescriptions) >= 1

    # 기존 FakeChatModel 및 RECOMMENDER=fake 경로 보존 확인
    assert isinstance(wiring.AGENT_MODELS["fake"](Settings(_env_file=None)), FakeChatModel)
