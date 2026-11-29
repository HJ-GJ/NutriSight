"""대화 환자 분리 통합 테스트 (대화 스펙 2절 G4).

실제 앱(lifespan·체크포인터·쓰기 실행기·SQLite 환자 데이터)을 테스트 루프에서 돌리고, 입력
메시지를 기록하는 모델(`RecordingModel`)을 `wiring.AGENT_MODELS`에 등록해 쓴다. 질문에는 환자별
표식을 넣어, 각 모델 호출 입력과 `GET .../messages`에 상대 환자의 표식·환자 ID·스레드 ID가 없는지
본다. 동시 실행은 두 턴의 첫 모델 호출이 장벽(`asyncio.Barrier`)에서 서로를 기다려 보장한다.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app.services.ports import RecommendationItem
from app.services.recommendations import UPDATED_EVENT
from tests.agent.support import SUMMARY_TOOL
from tests.api.cards import CARD_ID, CARD_ITEMS, card_insert, read_card
from tests.api.chat_support import (
    PATIENT_ARG,
    RecordingModel,
    ask,
    create_thread,
    get_messages,
    install_model,
    message_text,
)
from tests.api.pipeline_support import RunningApp, running_app
from tests.storage.items import AGENT_ITEM, DOCTOR_ITEM

SUMMARY_QUESTION = "최근 섭취는 어떤가요?"
EDIT_QUESTION = "카드에 재평가 항목을 추가해 주세요"
NS01_CARD_ID = "R0002"
NS01_ITEMS: tuple[RecommendationItem, ...] = (AGENT_ITEM, DOCTOR_ITEM)


@dataclass(frozen=True)
class Side:
    """한 환자의 스레드와 질문 표식."""

    patient_id: str
    marker: str
    thread_id: str


SIDE_MARKERS = {"NS01": "[표식-가]", "NS02": "[표식-나]"}


async def open_sides(api: RunningApp) -> tuple[Side, Side]:
    """두 환자에 스레드를 하나씩 만든다."""
    first, second = [
        Side(patient_id, marker, await create_thread(api, patient_id))
        for patient_id, marker in SIDE_MARKERS.items()
    ]
    return first, second


def question(side: Side, round_no: int) -> str:
    return f"{side.marker} {round_no}회차 {SUMMARY_QUESTION}"


def foreign_marks(other: Side) -> tuple[str, str, str]:
    return other.marker, other.patient_id, other.thread_id


async def assert_isolated(api: RunningApp, model: RecordingModel, sides: tuple[Side, Side]) -> None:
    """각 모델 입력과 각 스레드 기록에 상대 환자의 표식·환자 ID·스레드 ID가 없다."""
    own_counts = [len(model.inputs_with(side.marker)) for side in sides]
    assert all(count > 0 for count in own_counts)
    assert sum(own_counts) == len(model.inputs)  # 모든 호출이 한 스레드의 질문으로 끝난다
    for side, other in (sides, sides[::-1]):
        for messages in model.inputs_with(side.marker):
            text = message_text(messages)
            assert side.marker in text
            for mark in foreign_marks(other):
                assert mark not in text
        body = await get_messages(api, side.thread_id)
        assert body["patient_id"] == side.patient_id
        assert body["running"] is False
        dumped = json.dumps(body, ensure_ascii=False)
        assert side.marker in dumped
        for mark in foreign_marks(other):
            assert mark not in dumped


async def test_alternating_threads_do_not_see_each_other(
    pipeline_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = RecordingModel()
    install_model(monkeypatch, model)
    async with running_app() as api:
        sides = await open_sides(api)
        for round_no in (1, 2):
            for side in sides:
                await ask(api, side.thread_id, question(side, round_no))

        await assert_isolated(api, model, sides)


async def test_concurrent_threads_do_not_see_each_other(
    pipeline_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = RecordingModel(rendezvous=asyncio.Barrier(2))
    install_model(monkeypatch, model)
    async with running_app() as api:
        sides = await open_sides(api)

        # 두 턴의 첫 모델 호출이 장벽에서 만나야 진행되므로 두 턴이 겹쳐 돈다.
        await asyncio.gather(*(ask(api, side.thread_id, question(side, 1)) for side in sides))
        model.rendezvous = None
        await asyncio.gather(*(ask(api, side.thread_id, question(side, 2)) for side in sides))

        await assert_isolated(api, model, sides)


# ---- 도구 인자에 넣은 다른 환자 ID ----


def summary_payloads(model: RecordingModel) -> list[dict[str, Any]]:
    """마지막 모델 호출이 받은 요약 도구 결과 본문들."""
    return [
        json.loads(str(m.content))
        for m in model.inputs[-1]
        if isinstance(m, ToolMessage) and m.name == SUMMARY_TOOL
    ]


def card_item_ids(payload: dict[str, Any]) -> list[str]:
    return [item["item_id"] for item in payload["card"]["items"]]


def intake_part(payload: dict[str, Any]) -> dict[str, Any]:
    """요약 결과에서 카드를 뺀 섭취 부분."""
    return {key: value for key, value in payload.items() if key != "card"}


def sent_patient_args(model: RecordingModel) -> set[object]:
    """모델 응답의 도구 호출 인자에 실린 `patient_id` 값들."""
    return {
        call["args"].get(PATIENT_ARG)
        for m in model.inputs[-1]
        if isinstance(m, AIMessage)
        for call in m.tool_calls
    }


CARDS: dict[str, tuple[str, tuple[RecommendationItem, ...]]] = {
    "NS05": (CARD_ID, CARD_ITEMS),
    "NS01": (NS01_CARD_ID, NS01_ITEMS),
}
PAIRS = [("NS05", "NS01"), ("NS01", "NS05")]


async def add_cards(api: RunningApp) -> None:
    """두 환자에 서로 다른 `active` 카드를 넣는다."""
    for patient_id, (card_id, items) in CARDS.items():
        await api.runtime.writer.run_write(
            card_insert(recommendation_id=card_id, items=items, patient_id=patient_id)
        )


async def summary_seen(
    api: RunningApp, model: RecordingModel, patient_id: str, foreign: str | None
) -> dict[str, Any]:
    """`patient_id`의 새 스레드에 요약 질문을 하고 모델이 받은 요약 결과 본문을 돌려준다."""
    model.foreign_patient_id = foreign
    await ask(api, await create_thread(api, patient_id), SUMMARY_QUESTION)
    assert sent_patient_args(model) == {foreign}
    (payload,) = summary_payloads(model)
    return payload


async def test_foreign_patient_id_in_summary_args_reads_bound_patient(
    pipeline_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = RecordingModel()
    install_model(monkeypatch, model)
    async with running_app() as api:
        await add_cards(api)

        # 기준선: 다른 환자 ID 없이 각 환자가 받는 요약.
        own = {patient_id: await summary_seen(api, model, patient_id, None) for patient_id in CARDS}
        injected = {
            bound: await summary_seen(api, model, bound, foreign) for bound, foreign in PAIRS
        }

    # 두 환자의 섭취 요약이 실제로 달라야 아래 비교가 환자를 가린다.
    assert intake_part(own["NS05"]) != intake_part(own["NS01"])
    for bound, _ in PAIRS:
        assert injected[bound] == own[bound]
        assert card_item_ids(injected[bound]) == [item.item_id for item in CARDS[bound][1]]


@pytest.mark.parametrize(("bound", "foreign"), PAIRS)
async def test_foreign_patient_id_in_draft_args_changes_only_bound_card(
    pipeline_db: Path, monkeypatch: pytest.MonkeyPatch, bound: str, foreign: str
) -> None:
    model = RecordingModel(foreign_patient_id=foreign)
    install_model(monkeypatch, model)
    bound_id, bound_items = CARDS[bound]
    foreign_id, foreign_items = CARDS[foreign]
    async with running_app() as api:
        await add_cards(api)
        thread_id = await create_thread(api, bound)

        events = await ask(api, thread_id, EDIT_QUESTION)
        bound_card = read_card(api.app_db, bound_id)
        foreign_card = read_card(api.app_db, foreign_id)
        published = [e.data["recommendation_id"] for e in api.events if e.name == UPDATED_EVENT]

    assert sent_patient_args(model) == {foreign}  # 모델은 실제로 다른 환자 ID를 넣었다
    assert [card_item_ids(p) for p in summary_payloads(model)] == [
        [item.item_id for item in bound_items]
    ]
    updated = [e.data["recommendation_id"] for e in events if e.event == "card_updated"]
    assert updated == [bound_id]
    assert published == [bound_id]
    assert bound_card.last_modified_by.value == "chat"
    assert bound_card.thread_id == thread_id
    assert "chat_followup" in {item.item_id for item in bound_card.items}
    assert foreign_card.items == foreign_items
    assert foreign_card.last_modified_by.value == "agent"
    assert foreign_card.thread_id is None
