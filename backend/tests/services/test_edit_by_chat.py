"""대화 카드 수정 서비스 테스트 (대화 스펙 3.4 `edit_by_chat`, 병합 `merge_chat_edit`).

`card_db`(R0001: `rx1` 에이전트, `rx2` 의사, 대화 T0001)를 쓰고, 쓰기는 `run_in_db(mode="write")`로
감싸 실제 트랜잭션 경계에서 확인한다. 실패 경우는 검증 대상보다 앞선 검사를 모두 통과하는
입력을 쓴다.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import ANY, Mock

import pytest

from app.events.bus import Event
from app.services import recommendations as service
from app.services.clock import format_app_timestamp
from app.services.item_rules import ItemEdit, merge_chat_edit
from app.services.ports import (
    AddedBy,
    DoctorItemRemovedError,
    EvidenceRef,
    ModifiedBy,
    PatientDataError,
    PrescriptionType,
    RecommendationCard,
    RecommendationItem,
    RecommendationNotEditableError,
    RecommendationNotFoundError,
    StaleRecommendationError,
)
from app.services.recommendations import edit_by_chat, edit_by_doctor
from app.services.unit_of_work import WriteResult, run_in_db
from tests.services.cards import (
    CARD_ID,
    NOW,
    NOW_TEXT,
    STORED_AT,
    THREAD_ID,
    assert_card_unchanged,
    read_card,
    set_status,
)
from tests.storage.items import AGENT_ITEM, DOCTOR_ITEM
from tests.storage.rows import PATIENT_ID

OTHER_PATIENT_ID = "NS99"
OTHER_AT = "2026-11-23T12:00:00.000001"  # 저장된 시각과 1µs 다르다
NEW_EVIDENCE = (EvidenceRef(doc_id="espen_geriatrics", section="R25"),)
NEW_ITEM = RecommendationItem(
    item_id="ons1",
    type=PrescriptionType.ONS,
    title="경구영양보충 1일 1팩",
    detail="",
    duration_days=14,
    review_date=None,
    added_by=AddedBy.AGENT,
    evidence=NEW_EVIDENCE,
)
KEEP_ALL = (AGENT_ITEM, DOCTOR_ITEM)


def _edit(
    db: Path,
    edits: tuple[RecommendationItem, ...],
    *,
    patient_id: str = PATIENT_ID,
    recommendation_id: str = CARD_ID,
    thread_id: str = THREAD_ID,
    expected_updated_at: str = STORED_AT,
    now: datetime = NOW,
) -> WriteResult[RecommendationCard]:
    return run_in_db(
        db,
        lambda conn: edit_by_chat(
            conn, patient_id, recommendation_id, edits, thread_id, expected_updated_at, now
        ),
        mode="write",
    )


def _edit_by_doctor(
    db: Path, item: RecommendationItem, *, expected_updated_at: str = STORED_AT
) -> WriteResult[RecommendationCard]:
    """의사가 `item` 하나만 남기는 PATCH 경로 수정."""
    edit = ItemEdit(
        item_id=item.item_id,
        type=item.type,
        title=item.title,
        detail=item.detail,
        duration_days=item.duration_days,
        review_date=item.review_date,
    )
    return run_in_db(
        db,
        lambda conn: edit_by_doctor(conn, CARD_ID, (edit,), expected_updated_at, NOW),
        mode="write",
    )


# ---- 예외 ------------------------------------------------------------------------


def test_doctor_item_removed_error_is_patient_data_error_with_item_ids() -> None:
    err = DoctorItemRemovedError(("rx2", "rx5"))

    assert isinstance(err, PatientDataError)
    assert err.item_ids == ("rx2", "rx5")
    assert "rx2" in str(err)
    assert "rx5" in str(err)


def test_stale_error_is_same_class_in_ports_and_recommendations() -> None:
    assert service.StaleRecommendationError is StaleRecommendationError


# ---- merge_chat_edit -------------------------------------------------------------


def test_merge_agent_item_keeps_added_by_and_type_and_takes_other_fields() -> None:
    edit = RecommendationItem(
        item_id=AGENT_ITEM.item_id,
        type=PrescriptionType.OTHER,  # 기존 항목의 type은 바뀌지 않는다
        title="식사 강화 14일",
        detail="간식 포함",
        duration_days=14,
        review_date=date(2026, 12, 19),
        added_by=AddedBy.DOCTOR,  # 요청의 added_by는 무시한다
        evidence=NEW_EVIDENCE,
    )

    (merged,) = merge_chat_edit((AGENT_ITEM,), (edit,))

    assert merged == replace(edit, type=AGENT_ITEM.type, added_by=AddedBy.AGENT)


def test_merge_doctor_item_keeps_added_by_type_and_evidence() -> None:
    doctor_evidence = (EvidenceRef(doc_id="kdri", section="S1"),)
    current = replace(DOCTOR_ITEM, evidence=doctor_evidence)
    edit = RecommendationItem(
        item_id=DOCTOR_ITEM.item_id,
        type=PrescriptionType.OTHER,
        title="3일 뒤 재평가",
        detail="체중 포함",
        duration_days=3,
        review_date=date(2026, 12, 8),
        added_by=AddedBy.AGENT,
        evidence=NEW_EVIDENCE,
    )

    (merged,) = merge_chat_edit((current,), (edit,))

    assert merged == replace(
        edit, type=DOCTOR_ITEM.type, added_by=AddedBy.DOCTOR, evidence=doctor_evidence
    )


@pytest.mark.parametrize("requested", list(AddedBy))
def test_merge_new_item_is_added_by_agent(requested: AddedBy) -> None:
    (merged,) = merge_chat_edit((AGENT_ITEM,), (replace(NEW_ITEM, added_by=requested),))

    assert merged == replace(NEW_ITEM, added_by=AddedBy.AGENT)


def test_merge_follows_request_order_and_drops_missing_agent_items() -> None:
    merged = merge_chat_edit(KEEP_ALL, (NEW_ITEM, DOCTOR_ITEM))

    assert merged == (NEW_ITEM, DOCTOR_ITEM)


def test_merge_empty_edits_on_agent_only_card_returns_empty_tuple() -> None:
    assert merge_chat_edit((AGENT_ITEM,), ()) == ()


def test_merge_missing_doctor_items_raises_with_missing_ids_in_card_order() -> None:
    kept = replace(DOCTOR_ITEM, item_id="rx3")
    second = replace(DOCTOR_ITEM, item_id="rx0")

    with pytest.raises(DoctorItemRemovedError) as exc_info:
        merge_chat_edit((DOCTOR_ITEM, kept, AGENT_ITEM, second), (kept,))

    assert exc_info.value.item_ids == (DOCTOR_ITEM.item_id, "rx0")


# ---- edit_by_chat: 성공 ------------------------------------------------------------


def test_edit_by_chat_records_chat_thread_and_clock(card_db: Path) -> None:
    result = _edit(card_db, KEEP_ALL)

    stored = read_card(card_db)
    assert stored.last_modified_by is ModifiedBy.CHAT
    assert stored.thread_id == THREAD_ID
    assert stored.updated_at == NOW
    assert result.value == stored


def test_edit_by_chat_returns_one_updated_event(card_db: Path) -> None:
    result = _edit(card_db, KEEP_ALL)

    assert result.events == (
        Event(
            "recommendation.updated",
            {
                "recommendation_id": CARD_ID,
                "patient_id": PATIENT_ID,
                "modified_by": "chat",
                "thread_id": THREAD_ID,
                "at": NOW_TEXT,
            },
        ),
    )


def test_edit_by_chat_stores_new_item_as_agent(card_db: Path) -> None:
    _edit(card_db, (*KEEP_ALL, replace(NEW_ITEM, added_by=AddedBy.DOCTOR)))

    assert read_card(card_db).items == (*KEEP_ALL, NEW_ITEM)


def test_edit_by_chat_keeps_added_by_and_type_of_existing_items(card_db: Path) -> None:
    edits = (
        replace(
            AGENT_ITEM, title="식사 강화 14일", type=PrescriptionType.OTHER, added_by=AddedBy.DOCTOR
        ),
        replace(
            DOCTOR_ITEM, title="3일 뒤 재평가", type=PrescriptionType.ONS, added_by=AddedBy.AGENT
        ),
    )

    _edit(card_db, edits)

    assert read_card(card_db).items == (
        replace(AGENT_ITEM, title="식사 강화 14일"),
        replace(DOCTOR_ITEM, title="3일 뒤 재평가"),
    )


def test_edit_by_chat_keeps_doctor_evidence_and_replaces_agent_evidence(card_db: Path) -> None:
    _edit(card_db, tuple(replace(item, evidence=NEW_EVIDENCE) for item in KEEP_ALL))

    agent, doctor = read_card(card_db).items
    assert agent.evidence == NEW_EVIDENCE
    assert doctor.evidence == DOCTOR_ITEM.evidence


def test_edit_by_chat_saves_merged_items_through_save_items(
    card_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spy = Mock(wraps=service.save_items)
    monkeypatch.setattr(service, "save_items", spy)

    _edit(card_db, (DOCTOR_ITEM, NEW_ITEM))

    spy.assert_called_once_with(
        ANY, CARD_ID, (DOCTOR_ITEM, NEW_ITEM), ModifiedBy.CHAT, THREAD_ID, STORED_AT, NOW
    )


def test_edit_by_chat_accepts_returned_updated_at_for_next_edit(card_db: Path) -> None:
    first = _edit(card_db, (*KEEP_ALL, NEW_ITEM)).value

    _edit(
        card_db,
        KEEP_ALL,
        expected_updated_at=format_app_timestamp(first.updated_at),
        now=NOW - timedelta(seconds=10),  # 시계가 뒤로 가도 갱신 시각은 커진다
    )

    stored = read_card(card_db)
    assert stored.items == KEEP_ALL
    assert stored.updated_at == first.updated_at + timedelta(microseconds=1)


# ---- edit_by_chat: 실패 ------------------------------------------------------------


def test_edit_by_chat_unknown_card_raises_not_found(card_db: Path) -> None:
    with assert_card_unchanged(card_db, RecommendationNotFoundError):
        _edit(card_db, KEEP_ALL, recommendation_id="R9999")


@pytest.mark.parametrize("expected", [STORED_AT, OTHER_AT], ids=["fresh", "also_stale"])
def test_edit_by_chat_other_patient_raises_not_found(card_db: Path, expected: str) -> None:
    with assert_card_unchanged(card_db, RecommendationNotFoundError):
        _edit(card_db, KEEP_ALL, patient_id=OTHER_PATIENT_ID, expected_updated_at=expected)


def test_edit_by_chat_mismatched_updated_at_raises_stale(card_db: Path) -> None:
    with assert_card_unchanged(card_db, StaleRecommendationError):
        _edit(card_db, KEEP_ALL, expected_updated_at=OTHER_AT)


def test_edit_by_chat_missing_doctor_item_raises_with_removed_id(card_db: Path) -> None:
    before = read_card(card_db)

    with pytest.raises(DoctorItemRemovedError) as exc_info:
        _edit(card_db, (AGENT_ITEM, NEW_ITEM))

    assert exc_info.value.item_ids == (DOCTOR_ITEM.item_id,)
    assert read_card(card_db) == before


def test_edit_by_chat_stale_comes_before_doctor_item_removed(card_db: Path) -> None:
    with assert_card_unchanged(card_db, StaleRecommendationError):
        _edit(card_db, (AGENT_ITEM,), expected_updated_at=OTHER_AT)


@pytest.mark.parametrize("status", ["superseded", "confirmed", "failed"])
def test_edit_by_chat_non_active_card_raises_not_editable(card_db: Path, status: str) -> None:
    set_status(card_db, status)

    with assert_card_unchanged(card_db, RecommendationNotEditableError):
        _edit(card_db, KEEP_ALL)


@pytest.mark.parametrize(
    "edits",
    [
        (*KEEP_ALL, replace(NEW_ITEM, title="")),
        (*KEEP_ALL, NEW_ITEM, NEW_ITEM),
        (*KEEP_ALL, DOCTOR_ITEM),
    ],
    ids=[
        "empty_title",
        "duplicate_new_id",
        "duplicate_doctor_id",
    ],
)
def test_edit_by_chat_item_rule_violation_raises_value_error(
    card_db: Path, edits: tuple[RecommendationItem, ...]
) -> None:
    with assert_card_unchanged(card_db, ValueError):
        _edit(card_db, edits)


def test_edit_by_chat_doctor_item_removed_comes_before_not_editable(card_db: Path) -> None:
    set_status(card_db, "superseded")  # updated_at은 그대로라 시각 검사를 통과한다

    with assert_card_unchanged(card_db, DoctorItemRemovedError):
        _edit(card_db, (AGENT_ITEM,))


def test_edit_by_chat_doctor_item_removed_comes_before_item_rules(card_db: Path) -> None:
    with assert_card_unchanged(card_db, DoctorItemRemovedError):
        _edit(card_db, (AGENT_ITEM, replace(NEW_ITEM, title="")))


def test_edit_by_chat_empty_thread_id_raises_value_error(card_db: Path) -> None:
    with assert_card_unchanged(card_db, ValueError):
        _edit(card_db, KEEP_ALL, thread_id="")


# ---- 의사 수정과의 경합·트랜잭션 ----------------------------------------------------


def test_edit_by_chat_after_doctor_edit_is_rejected_and_keeps_doctor_change(card_db: Path) -> None:
    doctor_item = replace(DOCTOR_ITEM, title="의사가 먼저 고침")
    _edit_by_doctor(card_db, doctor_item)

    with assert_card_unchanged(card_db, StaleRecommendationError):
        _edit(card_db, KEEP_ALL)

    assert read_card(card_db).items == (doctor_item,)


def test_edit_by_chat_after_doctor_added_item_is_stale_not_removed(card_db: Path) -> None:
    _edit_by_doctor(card_db, replace(DOCTOR_ITEM, item_id="rx3"))

    with assert_card_unchanged(card_db, StaleRecommendationError):
        _edit(card_db, KEEP_ALL)  # 옛 카드 기준이라 rx3을 모른다


def test_doctor_edit_after_chat_edit_is_rejected_and_keeps_chat_change(card_db: Path) -> None:
    _edit(card_db, (*KEEP_ALL, NEW_ITEM))

    with assert_card_unchanged(card_db, StaleRecommendationError):
        _edit_by_doctor(card_db, DOCTOR_ITEM)


def test_edit_by_chat_does_not_commit_by_itself(card_db: Path) -> None:
    def edit_then_fail(conn: sqlite3.Connection) -> WriteResult[RecommendationCard]:
        edit_by_chat(conn, PATIENT_ID, CARD_ID, (DOCTOR_ITEM,), THREAD_ID, STORED_AT, NOW)
        raise sqlite3.OperationalError("저장 뒤 실패")

    with assert_card_unchanged(card_db, sqlite3.OperationalError):
        run_in_db(card_db, edit_then_fail, mode="write")
