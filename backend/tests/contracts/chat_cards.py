"""`ChatCards` 계약 테스트 기반 클래스 (대화 스펙 3.4 카드 접근).

구현별 하위 클래스(`Test*`)는 픽스처 `open_cards` 하나만 정의한다. 카드들을 저장해 두고
주어진 환자와 `THREAD_ID`에 묶인 `ChatCards`를 돌려주는 함수다. DB 구현은 환자 `PATIENT_ID`·
`OTHER_PATIENT_ID`와 대화 `THREAD_ID` 행을 미리 넣는다(`card_db`와 같은 ID에 환자 하나를 더한다).

계약은 현재 카드 선택 규칙(`select_current_card`와 같다), 저장 결과, 실패 판정 순서를 본다.
순서는 `edit_by_chat`과 같다: 카드 없음·다른 환자 → 기대 시각 불일치 → 의사 항목 누락 →
항목 값 규칙 → active 아님.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from app.recommender.agent.tools import ChatCards
from app.services.clock import parse_app_timestamp
from app.services.ports import (
    AddedBy,
    DoctorItemRemovedError,
    ModifiedBy,
    RecommendationCard,
    RecommendationItem,
    RecommendationNotEditableError,
    RecommendationNotFoundError,
    RecommendationStatus,
    StaleRecommendationError,
)
from tests.services.cards import CARD_ID, STORED_AT, THREAD_ID
from tests.storage.items import AGENT_ITEM, DOCTOR_ITEM
from tests.storage.rows import PATIENT_ID

# (저장할 카드들, 묶을 환자 ID)
OpenChatCards = Callable[[tuple[RecommendationCard, ...], str], ChatCards]

OTHER_PATIENT_ID = "NS99"
SEEN_AT = parse_app_timestamp(STORED_AT)
OTHER_AT = SEEN_AT + timedelta(microseconds=1)
NEW_ITEM = replace(AGENT_ITEM, item_id="ons1", title="경구영양보충 1일 1팩")
BAD_ITEM = replace(NEW_ITEM, title="")
KEEP_ALL = (AGENT_ITEM, DOCTOR_ITEM)
ACTIVE = RecommendationStatus.ACTIVE
FAILED = RecommendationStatus.FAILED
SUPERSEDED = RecommendationStatus.SUPERSEDED
CONFIRMED = RecommendationStatus.CONFIRMED
STORED_CARD = RecommendationCard(
    recommendation_id=CARD_ID,
    patient_id=PATIENT_ID,
    alert_id=None,
    items=KEEP_ALL,
    cautions=(),
    last_modified_by=ModifiedBy.AGENT,
    thread_id=None,
    created_at=SEEN_AT,
    updated_at=SEEN_AT,
    status=ACTIVE,
)


def _other(
    recommendation_id: str,
    status: RecommendationStatus,
    *,
    later: bool,
    patient_id: str = PATIENT_ID,
) -> RecommendationCard:
    """`STORED_CARD`와 같은 시각(`later`면 1µs 뒤)에 만든 다른 카드."""
    at = OTHER_AT if later else SEEN_AT
    return replace(
        STORED_CARD,
        recommendation_id=recommendation_id,
        patient_id=patient_id,
        status=status,
        created_at=at,
        updated_at=at,
    )


# 판정 순서대로 나열한 위반과 그 예외
VIOLATIONS: tuple[tuple[str, type[Exception]], ...] = (
    ("other_patient", RecommendationNotFoundError),
    ("stale", StaleRecommendationError),
    ("doctor_item_removed", DoctorItemRemovedError),
    ("invalid_item", ValueError),
    ("not_active", RecommendationNotEditableError),
)
NAMES = tuple(name for name, _ in VIOLATIONS)


async def _save_with(open_cards: OpenChatCards, violations: tuple[str, ...]) -> None:
    """`violations`에 든 위반만 있는 저장을 시도한다."""
    status = SUPERSEDED if "not_active" in violations else ACTIVE
    cards = open_cards(
        (replace(STORED_CARD, status=status),),
        OTHER_PATIENT_ID if "other_patient" in violations else PATIENT_ID,
    )
    edits: tuple[RecommendationItem, ...] = (
        AGENT_ITEM,
        *(() if "doctor_item_removed" in violations else (DOCTOR_ITEM,)),
        *((BAD_ITEM,) if "invalid_item" in violations else ()),
    )
    await cards.save(CARD_ID, edits, OTHER_AT if "stale" in violations else SEEN_AT)


class ChatCardsContract:
    """모든 `ChatCards` 구현이 지켜야 하는 저장 결과와 실패 순서."""

    @pytest.fixture
    def open_cards(self) -> OpenChatCards:
        """하위 클래스가 카드를 저장하고 환자에 묶인 구현을 여는 함수를 돌려준다."""
        raise NotImplementedError("하위 클래스가 open_cards 픽스처를 정의해야 한다")

    async def test_current_returns_stored_card(self, open_cards: OpenChatCards) -> None:
        assert await open_cards((STORED_CARD,), PATIENT_ID).current() == STORED_CARD

    @pytest.mark.parametrize(
        ("others", "expected_id"),
        [
            ((_other("R0002", FAILED, later=True),), "R0002"),
            ((_other("R0002", FAILED, later=False),), "R0002"),
            ((_other("R0000", FAILED, later=False),), CARD_ID),
            ((_other("R0000", FAILED, later=True),), "R0000"),
            ((_other("R0002", SUPERSEDED, later=True),), CARD_ID),
            ((_other("R0002", CONFIRMED, later=True),), CARD_ID),
            ((_other("R0002", FAILED, later=True, patient_id=OTHER_PATIENT_ID),), CARD_ID),
        ],
        ids=[
            "later_failed",
            "tie_larger_id",
            "tie_smaller_id",
            "later_beats_larger_id",
            "superseded_skipped",
            "confirmed_skipped",
            "other_patient_skipped",
        ],
    )
    @pytest.mark.parametrize("stored_first", [True, False])
    async def test_current_picks_latest_active_or_failed_card(
        self,
        open_cards: OpenChatCards,
        others: tuple[RecommendationCard, ...],
        expected_id: str,
        stored_first: bool,
    ) -> None:
        stored = (STORED_CARD, *others) if stored_first else (*others, STORED_CARD)

        card = await open_cards(stored, PATIENT_ID).current()

        assert card is not None
        assert card.recommendation_id == expected_id

    async def test_current_without_selectable_card_returns_none(
        self, open_cards: OpenChatCards
    ) -> None:
        stored = (replace(STORED_CARD, status=SUPERSEDED), _other("R0002", CONFIRMED, later=True))

        assert await open_cards(stored, PATIENT_ID).current() is None

    async def test_save_records_chat_and_thread_and_keeps_other_fields(
        self, open_cards: OpenChatCards
    ) -> None:
        cards = open_cards((STORED_CARD,), PATIENT_ID)

        saved = await cards.save(CARD_ID, (*KEEP_ALL, NEW_ITEM), SEEN_AT)

        assert saved == replace(
            STORED_CARD,
            items=(*KEEP_ALL, NEW_ITEM),
            last_modified_by=ModifiedBy.CHAT,
            thread_id=THREAD_ID,
            updated_at=saved.updated_at,
        )
        assert saved.updated_at > SEEN_AT
        assert await cards.current() == saved

    async def test_save_merges_by_chat_rules(self, open_cards: OpenChatCards) -> None:
        cards = open_cards((STORED_CARD,), PATIENT_ID)
        edits = (
            replace(NEW_ITEM, added_by=AddedBy.DOCTOR),
            replace(DOCTOR_ITEM, added_by=AddedBy.AGENT, evidence=AGENT_ITEM.evidence),
        )

        saved = await cards.save(CARD_ID, edits, SEEN_AT)

        assert saved.items == (NEW_ITEM, DOCTOR_ITEM)

    async def test_returned_updated_at_is_accepted_by_next_save(
        self, open_cards: OpenChatCards
    ) -> None:
        cards = open_cards((STORED_CARD,), PATIENT_ID)
        first = await cards.save(CARD_ID, (*KEEP_ALL, NEW_ITEM), SEEN_AT)

        second = await cards.save(CARD_ID, KEEP_ALL, first.updated_at)

        assert second.items == KEEP_ALL
        assert second.updated_at > first.updated_at

    async def test_unknown_card_raises_not_found(self, open_cards: OpenChatCards) -> None:
        with pytest.raises(RecommendationNotFoundError):
            await open_cards((STORED_CARD,), PATIENT_ID).save("R9999", KEEP_ALL, SEEN_AT)

    @pytest.mark.parametrize(("name", "expected"), VIOLATIONS, ids=NAMES)
    async def test_single_violation_raises_its_error(
        self, open_cards: OpenChatCards, name: str, expected: type[Exception]
    ) -> None:
        with pytest.raises(expected):
            await _save_with(open_cards, (name,))

    @pytest.mark.parametrize(("name", "expected"), VIOLATIONS[:-1], ids=NAMES[:-1])
    async def test_violation_comes_before_all_later_ones(
        self, open_cards: OpenChatCards, name: str, expected: type[Exception]
    ) -> None:
        with pytest.raises(expected):
            await _save_with(open_cards, NAMES[NAMES.index(name) :])

    # SUPERSEDED는 위 `not_active` 위반이 본다.
    @pytest.mark.parametrize("status", [CONFIRMED, FAILED])
    async def test_non_active_card_raises_not_editable(
        self, open_cards: OpenChatCards, status: RecommendationStatus
    ) -> None:
        cards = open_cards((replace(STORED_CARD, status=status),), PATIENT_ID)

        with pytest.raises(RecommendationNotEditableError):
            await cards.save(CARD_ID, KEEP_ALL, SEEN_AT)

    async def test_doctor_item_removed_carries_removed_ids(self, open_cards: OpenChatCards) -> None:
        with pytest.raises(DoctorItemRemovedError) as exc_info:
            await open_cards((STORED_CARD,), PATIENT_ID).save(CARD_ID, (AGENT_ITEM,), SEEN_AT)

        assert exc_info.value.item_ids == (DOCTOR_ITEM.item_id,)

    @pytest.mark.parametrize(
        ("edits", "expected_at"),
        [
            (KEEP_ALL, OTHER_AT),
            ((AGENT_ITEM,), SEEN_AT),
            ((*KEEP_ALL, BAD_ITEM), SEEN_AT),
            ((*KEEP_ALL, NEW_ITEM, NEW_ITEM), SEEN_AT),
        ],
        ids=["stale", "doctor_item_removed", "invalid_item", "duplicate_id"],
    )
    async def test_failed_save_leaves_card_unchanged(
        self,
        open_cards: OpenChatCards,
        edits: tuple[RecommendationItem, ...],
        expected_at: datetime,
    ) -> None:
        cards = open_cards((STORED_CARD,), PATIENT_ID)

        with pytest.raises((StaleRecommendationError, DoctorItemRemovedError, ValueError)):
            await cards.save(CARD_ID, edits, expected_at)

        assert await cards.current() == STORED_CARD
