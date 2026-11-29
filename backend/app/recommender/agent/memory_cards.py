"""메모리에 카드를 두는 `ChatCards` 구현 (계획 D2). 확인 스크립트와 테스트가 함께 쓴다."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import datetime

from app.services.clock import bump_after
from app.services.item_rules import check_thread_id, merge_chat_edit, validate_items
from app.services.ports import (
    ModifiedBy,
    RecommendationCard,
    RecommendationItem,
    RecommendationNotEditableError,
    RecommendationNotFoundError,
    RecommendationStatus,
    StaleRecommendationError,
)

_SELECTABLE = (RecommendationStatus.ACTIVE, RecommendationStatus.FAILED)


class InMemoryChatCards:
    """환자와 대화에 묶인 메모리 카드 접근. 실패 판정 순서는 `edit_by_chat`과 같다."""

    def __init__(
        self,
        patient_id: str,
        thread_id: str,
        cards: Iterable[RecommendationCard],
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """`clock`은 수정 시각 함수다. 없으면 카드 `updated_at`과 같은 시간대의 현재 시각을 쓴다."""
        self._patient_id = patient_id
        self._thread_id = thread_id
        self._clock = clock
        self._cards = {card.recommendation_id: card for card in cards}

    async def current(self) -> RecommendationCard | None:
        """묶인 환자의 `active`·`failed` 카드 중 가장 늦은 것(같으면 ID가 큰 것). 없으면 `None`."""
        candidates = [
            card
            for card in self._cards.values()
            if card.patient_id == self._patient_id and card.status in _SELECTABLE
        ]
        return max(
            candidates, key=lambda card: (card.created_at, card.recommendation_id), default=None
        )

    async def save(
        self,
        recommendation_id: str,
        edits: tuple[RecommendationItem, ...],
        expected_updated_at: datetime,
    ) -> RecommendationCard:
        """`ChatCards.save`의 판정 순서를 따른다. 대화 ID 위반도 `ValueError`다."""
        card = self._cards.get(recommendation_id)
        if card is None or card.patient_id != self._patient_id:
            raise RecommendationNotFoundError(f"이 환자의 추천 카드가 아니다: {recommendation_id}")
        if card.updated_at != expected_updated_at:
            raise StaleRecommendationError(f"카드가 이미 바뀌었다: {recommendation_id}")
        items = merge_chat_edit(card.items, edits)
        check_thread_id(ModifiedBy.CHAT, self._thread_id)
        validate_items(items)
        if card.status is not RecommendationStatus.ACTIVE:
            raise RecommendationNotEditableError(
                f"active가 아닌 카드는 수정할 수 없다: {recommendation_id} ({card.status.value})"
            )
        now = self._clock() if self._clock else datetime.now(card.updated_at.tzinfo)
        saved = replace(
            card,
            items=items,
            last_modified_by=ModifiedBy.CHAT,
            thread_id=self._thread_id,
            updated_at=bump_after(now, card.updated_at),
        )
        self._cards = {**self._cards, recommendation_id: saved}
        return saved
