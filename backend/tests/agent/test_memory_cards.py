"""`InMemoryChatCards`의 `ChatCards` 계약 테스트와 메모리 구현 전용 동작 (계획 D2·D3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.recommender.agent.memory_cards import InMemoryChatCards
from app.services.fake_patient_data import (
    ACTIVE_ID,
    FAILED_ONLY_ID,
    PATIENT_WITH_ACTIVE,
    PATIENT_WITH_FAILED_ONLY,
    PATIENT_WITH_TIE,
    PATIENT_WITHOUT_CARD,
    TIE_FAILED_ID,
    default_cards,
    late_failed_cards,
)
from tests.agent.support import active_card
from tests.contracts.chat_cards import (
    KEEP_ALL,
    SEEN_AT,
    STORED_CARD,
    ChatCardsContract,
    OpenChatCards,
)
from tests.services.cards import CARD_ID, NOW, THREAD_ID
from tests.storage.rows import PATIENT_ID


class TestInMemoryChatCardsContract(ChatCardsContract):
    @pytest.fixture
    def open_cards(self) -> OpenChatCards:
        return lambda cards, patient_id: InMemoryChatCards(patient_id, THREAD_ID, cards)


@pytest.mark.parametrize(
    ("patient_id", "expected_id"),
    [
        (PATIENT_WITH_ACTIVE, ACTIVE_ID),
        (PATIENT_WITH_FAILED_ONLY, FAILED_ONLY_ID),
        (PATIENT_WITH_TIE, TIE_FAILED_ID),
        (PATIENT_WITHOUT_CARD, None),
    ],
)
async def test_current_picks_latest_active_or_failed_card_of_bound_patient(
    patient_id: str, expected_id: str | None
) -> None:
    card = await InMemoryChatCards(patient_id, THREAD_ID, default_cards()).current()

    assert (card.recommendation_id if card else None) == expected_id


async def test_current_prefers_later_failed_card() -> None:
    cards = InMemoryChatCards(PATIENT_WITH_ACTIVE, THREAD_ID, late_failed_cards())

    card = await cards.current()

    assert card is not None
    assert card.recommendation_id == "rec-ns01-failed"


async def test_save_uses_injected_clock() -> None:
    cards = InMemoryChatCards(PATIENT_ID, THREAD_ID, (STORED_CARD,), clock=lambda: NOW)

    assert (await cards.save(CARD_ID, KEEP_ALL, SEEN_AT)).updated_at == NOW


async def test_save_moves_updated_at_forward_when_clock_goes_back() -> None:
    cards = InMemoryChatCards(
        PATIENT_ID, THREAD_ID, (STORED_CARD,), clock=lambda: SEEN_AT - timedelta(days=1)
    )

    saved = await cards.save(CARD_ID, KEEP_ALL, SEEN_AT)

    assert saved.updated_at == SEEN_AT + timedelta(microseconds=1)


async def test_default_clock_keeps_timezone_of_stored_card() -> None:
    card = active_card()  # UTC가 붙은 시각
    cards = InMemoryChatCards(PATIENT_WITH_ACTIVE, THREAD_ID, (card,))

    saved = await cards.save(ACTIVE_ID, card.items, card.updated_at)

    assert saved.updated_at.tzinfo is UTC
    assert saved.updated_at > datetime(2026, 11, 26, 9, 0, tzinfo=UTC)


async def test_empty_thread_id_raises_value_error() -> None:
    cards = InMemoryChatCards(PATIENT_ID, "", (STORED_CARD,))

    with pytest.raises(ValueError):
        await cards.save(CARD_ID, KEEP_ALL, SEEN_AT)
