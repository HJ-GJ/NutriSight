"""기존 `build_card_agent`·`CardOutput`을 재사용하는 실제 추천 카드 생성기 어댑터 (T5 P1).

원칙:
- 공통 계약(`RecommendationGenerator`, `GeneratedCard`, `GenerationError`)을 변경하지 않는다.
- 기존 `build_card_agent()`와 `CardOutput`을 그대로 호출하며 신규 에이전트를 새로 만들지 않는다.
- 모델이 인용한 모든 `EvidenceRef(doc_id, section)`가 해당 실행 중 `search_guidelines`에서
  실제 반환된 근거인지 검증하고, 미확인 근거·모델 오류·검증 실패 시 `GenerationError`로 중단한다.
- 추천 카드 초안(`AddedBy.AGENT`)만 반환하며 자동 처방 확정은 수행하지 않는다.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from langgraph.errors import GraphRecursionError

from app.recommender.agent.card_schema import CardOutput
from app.recommender.agent.graph import ModelCallError, build_card_agent
from app.recommender.agent.memory_cards import InMemoryChatCards
from app.recommender.agent.tools import PatientScope
from app.recommender.generator_types import GeneratedCard, GenerationError
from app.recommender.guideline_types import GuidelineHit, GuidelineSearch
from app.services.item_rules import validate_generated_card
from app.services.ports import (
    IntakeSummary,
    ModifiedBy,
    PrescriptionType,
    RecommendationCard,
    RecommendationItem,
)

_CARD_REQUEST_MESSAGE = (
    "담당 환자의 최근 섭취 요약과 승인된 영양 가이드라인 근거를 도구로 조회한 뒤, "
    "근거가 확인된 추천 카드 초안 한 장을 구조화 출력으로 작성하세요."
)


class _SummaryOnlyPatientData:
    """`generate(patient_id, summary)`에 전달된 단일 환자 요약만 노출하는 격리 읽기 어댑터."""

    def __init__(self, patient_id: str, summary: IntakeSummary) -> None:
        self._patient_id = patient_id
        self._summary = summary
        self.intake_called = False

    async def get_intake_summary(self, patient_id: str, days: int, on: date) -> IntakeSummary:
        del days, on
        if patient_id != self._patient_id:
            raise PermissionError(f"다른 환자 데이터 접근 차단: {patient_id}")
        self.intake_called = True
        return self._summary

    async def get_recommendation(self, patient_id: str) -> RecommendationCard | None:
        if patient_id != self._patient_id:
            raise PermissionError(f"다른 환자 데이터 접근 차단: {patient_id}")
        return None

    async def update_recommendation(
        self,
        recommendation_id: str,
        items: tuple[RecommendationItem, ...],
        modified_by: ModifiedBy,
        thread_id: str | None,
    ) -> RecommendationCard:
        del recommendation_id, items, modified_by, thread_id
        raise NotImplementedError("카드 생성 경로에서는 기존 카드를 수정하지 않습니다.")


class _RecordingGuidelineSearch:
    """실제 검색된 `(doc_id, section)` 근거 쌍을 기록하는 경량 래퍼."""

    def __init__(self, inner: GuidelineSearch) -> None:
        self._inner = inner
        self.returned_refs: set[tuple[str, str]] = set()

    async def search(self, query: str, limit: int = 5) -> tuple[GuidelineHit, ...]:
        hits = tuple(await self._inner.search(query, limit=limit))
        for hit in hits:
            self.returned_refs.add((hit.doc_id, hit.section))
        return hits


def _verify_grounded_evidence(card: GeneratedCard, grounded_refs: set[tuple[str, str]]) -> None:
    """모든 추천 항목의 `EvidenceRef`가 이번 실행에서 실제 검색된 근거인지 검증한다.

    - 카드 전체에서 최소 1건 이상의 실제 검증 근거가 인용되어야 한다.
    - 임상 중재 항목(`MONITORING_REVIEW` 제외)은 반드시 1건 이상의 실제 검색 근거를 인용해야 한다.
    - `MONITORING_REVIEW`는 근거 생략을 허용하되, 인용한 경우 실제 검색 결과에 존재해야 한다.
    """
    if not card.items:
        raise GenerationError("생성된 추천 항목이 비어 있습니다.")
    if not grounded_refs:
        raise GenerationError("실제 검색된 가이드라인 근거가 없어 카드를 생성할 수 없습니다.")

    total_verified_refs = 0
    unverified: list[str] = []
    for item in card.items:
        if not item.evidence:
            if item.type is not PrescriptionType.MONITORING_REVIEW:
                unverified.append(f"{item.item_id}:<empty>")
            continue
        for ref in item.evidence:
            if (ref.doc_id, ref.section) not in grounded_refs:
                unverified.append(f"{item.item_id}:{ref.doc_id}::{ref.section}")
            else:
                total_verified_refs += 1

    if unverified:
        raise GenerationError(
            "실제 검색 결과에서 확인되지 않은 근거 인용이 포함되어 중단합니다: "
            + ", ".join(unverified)
        )
    if total_verified_refs == 0:
        raise GenerationError("카드에 실제 검색 근거가 인용된 항목이 하나도 없습니다.")


class AgentRecommendationGenerator:
    """기존 `build_card_agent`·`CardOutput`을 감싼 `RecommendationGenerator` 구현."""

    def __init__(
        self,
        *,
        model: BaseChatModel,
        guideline_search: GuidelineSearch,
    ) -> None:
        self._model = model
        self._guideline_search = guideline_search

    async def generate(self, patient_id: str, summary: IntakeSummary) -> GeneratedCard:
        """담당 환자의 추천 카드 초안을 생성하고 근거·규칙을 검증한다. 실패 시 `GenerationError`."""
        recorder = _RecordingGuidelineSearch(self._guideline_search)
        patient_data = _SummaryOnlyPatientData(patient_id, summary)
        thread_id = f"cardgen_{uuid.uuid4().hex[:12]}"
        scope = PatientScope(
            patient_id=patient_id,
            thread_id=thread_id,
            on=summary.period_end,
            patient_data=patient_data,
            guideline_search=recorder,
            cards=InMemoryChatCards(patient_id, thread_id, ()),
        )
        agent = build_card_agent(self._model, scope)
        try:
            result: dict[str, Any] = await agent.ainvoke(
                {"messages": [HumanMessage(content=_CARD_REQUEST_MESSAGE)]}
            )
        except (ModelCallError, GraphRecursionError) as err:
            raise GenerationError(f"카드 에이전트 모델 호출 실패: {type(err).__name__}") from err
        except Exception as err:
            raise GenerationError(f"카드 에이전트 실행 오류: {type(err).__name__}") from err

        if not patient_data.intake_called:
            raise GenerationError("섭취 요약 도구(get_intake_summary) 조회 없이 생성된 카드입니다.")

        structured = result.get("structured_response")
        if not isinstance(structured, CardOutput):
            raise GenerationError("카드 에이전트가 유효한 CardOutput 구조화 출력을 반환하지 않음")

        card = structured.to_generated_card()
        _verify_grounded_evidence(card, recorder.returned_refs)
        try:
            validate_generated_card(card)
        except ValueError as err:
            raise GenerationError(f"생성 카드 규칙 검증 실패: {err}") from err
        return card
