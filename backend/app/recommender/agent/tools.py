"""환자를 묶은 대화 도구 세 개와 카드 접근 계약 (대화 스펙 3.4).

`build_patient_tools`는 턴마다 새 `PatientScope`를 클로저로 잡은 도구를 만든다. 도구 이름·설명·인자
모델·순서는 모듈 상수에서만 오며 환자·날짜·카드에 따라 달라지지 않는다. 환자 ID와 카드 시각은
도구 인자가 아니다(모델이 넣어도 버려진다).

예상한 실패는 `{"ok": false, "reason": ...}` 결과로 돌려주고, 그 밖의 예외는 도구 경계에서 잡아
로그(도구 이름·스레드 ID·예외 종류)를 남기고 `internal_error`로 돌려준다.
모델은 한 응답에 함께 부른 도구들의 결과를 서로 보지 못한다. 그래서 카드를 기억한 그래프 단계와 같은
단계의 수정은 "아직 읽지 않음"으로 거절한다(옛 카드 기준 초안이 새 시각으로 저장되지 않게).
`artifact`(`ToolArtifact`)는 화면 이벤트용이며 체크포인트에 남으므로 JSON 기본 값(문자열·bool)만
담고 환자 본문을 넣지 않는다. 성공 여부 `ok`는 artifact가 정하며 화면은 결과 본문을 읽지 않는다.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, NotRequired, Protocol, TypedDict

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from app.nutrition.types import AlertResult
from app.recommender.agent.card_schema import DRAFT_ITEMS_MAX, DraftItem, item_payload
from app.recommender.guideline_types import GuidelineSearch
from app.recommender.retrieval_guard import RetrievalStatus, safe_search_guidelines
from app.services.ports import (
    DoctorItemRemovedError,
    IntakeSummary,
    PatientDataPort,
    RecommendationCard,
    RecommendationItem,
    RecommendationNotEditableError,
    RecommendationNotFoundError,
    RecommendationStatus,
    StaleRecommendationError,
)

logger = logging.getLogger(__name__)

SUMMARY_TOOL = "get_intake_summary"
SEARCH_TOOL = "search_guidelines"
DRAFT_TOOL = "draft_prescription"

SUMMARY_DAYS_MAX = 14
QUERY_MAX = 200
SEARCH_LIMIT = 3
HIT_TEXT_MAX = 800
# langgraph가 태스크 config의 metadata에 넣는 단계 번호. 한 응답의 도구 호출은 값이 같다.
STEP_KEY = "langgraph_step"


class ToolArtifact(TypedDict):
    """도구 결과의 화면용 정보. 스트림 변환은 이것만 읽는다."""

    summary: str  # 화면 요약(고정 문장 또는 개수만 담은 문장)
    ok: bool  # 도구가 뜻한 일을 해냈는지. 예상한 실패·경계에서 잡은 오류는 False
    recommendation_id: NotRequired[str]  # 카드 저장이 커밋됐을 때만


ToolResult = tuple[str, ToolArtifact]  # (모델에 주는 JSON 문자열, artifact)

# 실패 사유 → (모델에 주는 문장, 화면 요약). 예외 문자열을 싣지 않는 고정 문장이다.
_FAILURES: dict[str, tuple[str, str]] = {
    "card_not_read": (
        "현재 카드를 읽은 결과를 아직 보지 못했다. get_intake_summary를 먼저 호출하고, 그 결과를 "
        "본 다음 응답에서 한 번만 고친다.",
        "현재 카드를 먼저 조회해야 합니다",
    ),
    "no_editable_card": (
        "고칠 수 있는 추천 카드가 없다. 새 카드는 만들 수 없다.",
        "고칠 수 있는 추천 카드가 없습니다",
    ),
    "too_many_items": (
        f"카드 항목이 {DRAFT_ITEMS_MAX}개를 넘어 대화로 고칠 수 없다. 화면에서 고치도록 안내한다.",
        "카드 항목이 많아 대화로 고칠 수 없습니다",
    ),
    "card_changed": (
        "카드를 읽은 뒤 다른 수정이 저장됐다. get_intake_summary로 다시 읽고 고친다.",
        "카드가 그사이 바뀌어 저장하지 않았습니다",
    ),
    "doctor_item_removed": (
        "의사가 추가한 항목은 대화로 지울 수 없다. removed_item_ids 항목을 포함해 다시 보낸다.",
        "의사가 추가한 항목은 대화로 지울 수 없습니다",
    ),
    "invalid_items": (
        "항목 값이 규칙에 맞지 않는다. 인자 설명의 길이·범위와 item_id 중복을 확인한다.",
        "항목 값이 규칙에 맞지 않아 저장하지 않았습니다",
    ),
    "internal_error": (
        "도구 실행 중 오류가 났다.",
        "도구 실행 중 오류가 났습니다",
    ),
}


class ChatCards(Protocol):
    """환자와 대화가 묶인 채 만들어지는 추천 카드 접근."""

    async def current(self) -> RecommendationCard | None:
        """묶인 환자의 현재 카드(`active`·`failed` 중 가장 늦은 것). 없으면 `None`."""
        ...

    async def save(
        self,
        recommendation_id: str,
        edits: tuple[RecommendationItem, ...],
        expected_updated_at: datetime,
    ) -> RecommendationCard:
        """`edits`를 카드의 새 항목 전체로 병합해 `chat` 수정으로 저장한다.

        판정 순서: 카드 없음·다른 환자 → `RecommendationNotFoundError`, 기대 시각 불일치 →
        `StaleRecommendationError`, 의사 항목 누락 → `DoctorItemRemovedError`, 항목 규칙 위반 →
        `ValueError`, active 아님 → `RecommendationNotEditableError`.
        """
        ...


_CardVersion = tuple[str, datetime] | None  # (카드 ID, updated_at). `None`은 카드 없음


class SeenCard:
    """모델이 마지막으로 본 카드. 모델이 시각 문자열을 옮기지 않도록 서버가 기억한다.

    한 단계의 결과들은 다음 단계에야 모델에 한꺼번에 보이고, 도착 순서와 호출 순서가 다를 수 있다.
    그래서 기억은 다음 단계부터 쓸 수 있고, 한 단계에 서로 다른 버전이 들어오면 모델이 어느 쪽을
    최신으로 볼지 알 수 없으므로 그 단계의 기억을 모두 버린다(다음 단계에 다시 조회).
    """

    def __init__(self) -> None:
        self.is_read = False
        self.recommendation_id: str | None = None
        self.updated_at: datetime | None = None
        self.status: RecommendationStatus | None = None
        self.item_count = 0
        # 마지막으로 카드를 알린 단계와 그 단계의 첫 버전. 기억을 지워도 남긴다.
        self._delivered: tuple[int | None, _CardVersion] | None = None
        self._is_mixed = False

    def remember(self, card: RecommendationCard | None, step: int | None) -> None:
        """`step`에서 모델에 알리는 카드(조회·저장 결과)를 기억한다. `None` 카드는 "없음"이다."""
        version = (card.recommendation_id, card.updated_at) if card else None
        if self._delivered is None or self._delivered[0] != step:
            self._delivered = (step, version)
            self._is_mixed = False
        elif self._delivered[1] != version:
            self._is_mixed = True
        self._set(None if self._is_mixed else card, is_read=not self._is_mixed)

    def is_visible_at(self, step: int) -> bool:
        """`step`의 도구를 부른 모델이 기억된 카드를 이미 봤는가."""
        return self.is_read and self._delivered is not None and self._delivered[0] != step

    def forget_if(self, recommendation_id: str, updated_at: datetime) -> None:
        """기억이 이 버전 그대로일 때만 "읽지 않음"으로 되돌린다(그사이 새 기억은 남긴다)."""
        if (self.recommendation_id, self.updated_at) == (recommendation_id, updated_at):
            self._set(None, is_read=False)

    def _set(self, card: RecommendationCard | None, *, is_read: bool) -> None:
        self.is_read = is_read
        self.recommendation_id = card.recommendation_id if card else None
        self.updated_at = card.updated_at if card else None
        self.status = card.status if card else None
        self.item_count = len(card.items) if card else 0


@dataclass(frozen=True)
class PatientScope:
    """한 턴의 도구가 쓰는 환자·대화·시연일과 포트. 턴마다 새로 만든다."""

    patient_id: str
    thread_id: str
    on: date  # 시연일
    patient_data: PatientDataPort
    guideline_search: GuidelineSearch
    cards: ChatCards
    seen: SeenCard = field(default_factory=SeenCard)


class IntakeSummaryArgs(BaseModel):
    days: int = Field(ge=1, le=SUMMARY_DAYS_MAX, description="기준일을 포함한 최근 일수")


class SearchGuidelinesArgs(BaseModel):
    query: str = Field(min_length=1, max_length=QUERY_MAX, description="검색 질의")


class DraftPrescriptionArgs(BaseModel):
    items: list[DraftItem] = Field(
        min_length=1,
        max_length=DRAFT_ITEMS_MAX,
        description="카드의 새 항목 전체. 빠진 에이전트 항목은 삭제된다",
    )


def _result(
    payload: dict[str, Any],
    summary: str,
    *,
    ok: bool = True,
    recommendation_id: str | None = None,
) -> ToolResult:
    artifact = ToolArtifact(summary=summary, ok=ok)
    if recommendation_id is not None:
        artifact["recommendation_id"] = recommendation_id
    return json.dumps(payload, ensure_ascii=False), artifact


def _failure(reason: str, **extra: Any) -> ToolResult:
    message, summary = _FAILURES[reason]
    payload = {"ok": False, "reason": reason, "message": message, **extra}
    return _result(payload, summary, ok=False)


def _card_payload(card: RecommendationCard | None) -> dict[str, Any] | None:
    if card is None:
        return None
    return {
        "status": card.status.value,
        "items": [item_payload(item) for item in card.items],
        "cautions": list(card.cautions),
    }


def _alert_payload(alert: AlertResult | None) -> dict[str, Any] | None:
    if alert is None:
        return None
    return {
        "level": alert.level.value,
        "nutrients": [nutrient.value for nutrient in alert.nutrients],
    }


def _summary_payload(summary: IntakeSummary) -> dict[str, Any]:
    return {
        "period_start": summary.period_start.isoformat(),
        "period_end": summary.period_end.isoformat(),
        "daily": [
            {
                "date": day.on.isoformat(),
                "energy_pct": day.energy_pct,
                "protein_pct": day.protein_pct,
                "recorded_meals": day.recorded_meals,
            }
            for day in summary.daily
        ],
        "alert": _alert_payload(summary.alert),
        "frequently_left_menus": [
            {
                "menu_name": menu.menu_name,
                "dish_type": menu.dish_type,
                "avg_intake_fraction": menu.avg_intake_fraction,
                "meal_count": menu.meal_count,
            }
            for menu in summary.frequently_left_menus
        ],
    }


def _log(level: int, scope: PatientScope, tool: str, error: str) -> None:
    """도구 이름·스레드 ID·오류 종류만 남긴다. 예외 문자열에는 질문·환자 본문이 섞일 수 있다."""
    logger.log(level, "대화 도구 실패: tool=%s thread_id=%s error=%s", tool, scope.thread_id, error)


async def _get_intake_summary(scope: PatientScope, step: int | None, days: int) -> ToolResult:
    summary = await scope.patient_data.get_intake_summary(scope.patient_id, days, scope.on)
    card = await scope.cards.current()
    result = _result(
        {**_summary_payload(summary), "card": _card_payload(card)},
        f"최근 {days}일 섭취 요약과 현재 카드를 조회했습니다",
    )
    scope.seen.remember(card, step)
    return result


async def _search_guidelines(scope: PatientScope, step: int | None, query: str) -> ToolResult:
    found = await safe_search_guidelines(scope.guideline_search, query, limit=SEARCH_LIMIT)
    screen_summary = f"가이드라인 근거 {len(found.hits)}건을 찾았습니다"
    if found.status is RetrievalStatus.SEARCH_ERROR:
        _log(logging.ERROR, scope, SEARCH_TOOL, found.status.value)
        screen_summary = "가이드라인 검색 중 오류가 났습니다"
    return _result(
        {
            "status": found.status.value,
            "hits": [
                {
                    "doc_id": hit.doc_id,
                    "section": hit.section,
                    "text": hit.text[:HIT_TEXT_MAX],
                    "source_url": hit.source_url,
                }
                for hit in found.hits
            ],
            "requires_clinical_review": found.requires_clinical_review,
            "abstain_reason": found.abstain_reason,
        },
        screen_summary,
    )


async def _draft_prescription(
    scope: PatientScope, step: int | None, items: list[DraftItem]
) -> ToolResult:
    if step is None:
        # 모델이 카드를 본 뒤인지 알 수 없으므로 저장하지 않는다(경계에서 internal_error).
        raise RuntimeError(f"도구 config에 {STEP_KEY}이 없다")
    seen = scope.seen
    if not seen.is_visible_at(step):
        return _failure("card_not_read")
    recommendation_id, updated_at = seen.recommendation_id, seen.updated_at
    if (
        recommendation_id is None
        or updated_at is None
        or seen.status is not RecommendationStatus.ACTIVE
    ):
        return _failure("no_editable_card")
    if seen.item_count > DRAFT_ITEMS_MAX:
        return _failure("too_many_items")
    edits = tuple(item.to_item() for item in items)
    try:
        saved = await scope.cards.save(recommendation_id, edits, updated_at)
    except StaleRecommendationError:
        seen.forget_if(recommendation_id, updated_at)
        return _failure("card_changed")
    except DoctorItemRemovedError as err:
        return _failure("doctor_item_removed", removed_item_ids=list(err.item_ids))
    except ValueError as err:
        _log(logging.WARNING, scope, DRAFT_TOOL, type(err).__name__)
        return _failure("invalid_items")
    except (RecommendationNotEditableError, RecommendationNotFoundError):
        return _failure("no_editable_card")
    seen.remember(saved, step)
    return _result(
        {"ok": True, "items": [item_payload(item) for item in saved.items]},
        f"추천 카드를 수정했습니다(항목 {len(saved.items)}개)",
        recommendation_id=saved.recommendation_id,
    )


@dataclass(frozen=True)
class _ToolSpec:
    name: str
    description: str
    args_schema: type[BaseModel]
    handler: Callable[..., Awaitable[ToolResult]]  # (scope, 단계, **검증된 인자)
    writes: bool  # 카드를 저장하는 도구인지. 모델에 보내는 정의에는 실리지 않는다


# 모델에 보내는 도구 정의와 순서. 바꾸면 기존 스레드의 요청 접두부가 맞지 않는다(스펙 3.5).
_TOOL_SPECS: tuple[_ToolSpec, ...] = (
    _ToolSpec(
        SUMMARY_TOOL,
        "담당 환자의 최근 섭취 요약(일별 목표 대비 %, 경고, 자주 남긴 메뉴)과 현재 추천 카드를 "
        "조회한다. 카드를 고치기 전에 먼저 호출한다.",
        IntakeSummaryArgs,
        _get_intake_summary,
        writes=False,
    ),
    _ToolSpec(
        SEARCH_TOOL,
        "승인된 영양 가이드라인에서 근거 구절을 찾는다. status가 found가 아니거나 "
        "requires_clinical_review가 참이면 단정하지 않는다.",
        SearchGuidelinesArgs,
        _search_guidelines,
        writes=False,
    ),
    _ToolSpec(
        DRAFT_TOOL,
        "현재 추천 카드의 항목 초안을 고친다. items가 카드의 새 항목 전체이므로 남길 항목도 모두 "
        "보낸다. 의사가 추가한 항목(added_by=doctor)은 지울 수 없다. 처방 확정은 하지 않는다.",
        DraftPrescriptionArgs,
        _draft_prescription,
        writes=True,
    ),
)


def _bind(spec: _ToolSpec, scope: PatientScope) -> BaseTool:
    """`scope`를 잡고 예상하지 못한 예외를 결과로 바꾸는 도구를 만든다."""

    # `config`는 RunnableConfig 타입 힌트를 보고 LangChain이 넣는다. 인자 스키마에는 없다.
    async def run(config: RunnableConfig, **kwargs: Any) -> ToolResult:
        try:
            step = config.get("metadata", {}).get(STEP_KEY)
            return await spec.handler(scope, step, **kwargs)
        except Exception as err:  # CancelledError는 BaseException이라 그대로 올라간다
            _log(logging.ERROR, scope, spec.name, type(err).__name__)
            return _failure("internal_error")

    return StructuredTool(
        name=spec.name,
        description=spec.description,
        args_schema=spec.args_schema,
        coroutine=run,
        response_format="content_and_artifact",
    )


def build_patient_tools(scope: PatientScope) -> tuple[BaseTool, ...]:
    """`scope`의 환자에 묶인 도구 세 개를 고정 순서로 만든다."""
    return tuple(_bind(spec, scope) for spec in _TOOL_SPECS)


def build_read_tools(scope: PatientScope) -> tuple[BaseTool, ...]:
    """`build_patient_tools`에서 카드를 저장하는 도구만 뺀 도구. 순서·정의는 같다."""
    return tuple(_bind(spec, scope) for spec in _TOOL_SPECS if not spec.writes)
