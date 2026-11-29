"""대화 메시지 SSE 라우트 테스트 (대화 스펙 2절 G2·G3, 3.3 HTTP API, 3.6 대화 한 턴과 SSE).

실제 앱(lifespan·체크포인터·쓰기 실행기)을 테스트 루프에서 돌리고(`running_app`) 기본 가짜 모델
(`AGENT=fake`, 조각 간격 0)로 질문한다. 끝나는 스트림은 `httpx.AsyncClient`로 본문 전체를 읽어
파싱한다. 카드는 앱의 쓰기 실행기로 NS05에 넣는다(`tests/api/cards.py`와 같은 항목). 의사 수정을
끼워 넣는 테스트는 대화 저장(`SqliteChatCards.save`)이 쓰기를 내기 직전에 PATCH를 보낸다.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from app.api.schemas import MESSAGE_TEXT_MAX
from app.api.threads import _turn_stream
from app.recommender.agent import events as chat_event
from app.services.chat import SqliteChatCards, TurnChannel
from app.services.ports import RecommendationItem
from app.services.recommendations import UPDATED_EVENT
from app.storage.db import connect
from tests.agent.support import DRAFT_TOOL, SEARCH_TOOL, SUMMARY_TOOL
from tests.api.cards import (
    CARD_ID,
    CARD_ITEMS,
    PATIENT,
    THIRD_ITEM,
    card_insert,
    item_input,
    patch_body,
    patch_url,
    read_card,
)
from tests.api.chat_support import Sse, ask, create_thread, get_messages, post_message
from tests.api.pipeline_support import RunningApp, running_app
from tests.storage.items import AGENT_ITEM, DOCTOR_ITEM

INTAKE_PATIENT = "NS01"  # 섭취 기록이 있는 환자
CARD_PATIENT = PATIENT  # NS05: 시드에 카드가 없어 테스트가 넣는다
MISSING_THREAD = "thr_missing"
GENERAL = "최근 섭취는 어떤가요?"
EVIDENCE = "단백질 강화의 근거를 알려 주세요"
EDIT = "카드에 재평가 항목을 추가해 주세요"
DOCTOR_TITLE = "의사가 고친 재평가"

SUMMARY_PAIR = [f"tool_start:{SUMMARY_TOOL}", f"tool_end:{SUMMARY_TOOL}"]
SEARCH_PAIR = [f"tool_start:{SEARCH_TOOL}", f"tool_end:{SEARCH_TOOL}"]
DRAFT_PAIR = [f"tool_start:{DRAFT_TOOL}", f"tool_end:{DRAFT_TOOL}"]


def shape(events: list[Sse]) -> list[str]:
    """이벤트 이름 순서. 도구 이벤트는 도구 이름을 붙이고, 이어진 `token`은 하나로 줄인다."""
    names: list[str] = []
    for event in events:
        name = f"{event.event}:{event.data['tool']}" if "tool" in event.data else event.event
        if name == "token" and names and names[-1] == "token":
            continue
        names.append(name)
    return names


def tool_ends(events: list[Sse], tool: str) -> list[Sse]:
    return [e for e in events if e.event == "tool_end" and e.data["tool"] == tool]


async def add_card(api: RunningApp, items: tuple[RecommendationItem, ...] = CARD_ITEMS) -> None:
    """앱의 쓰기 실행기로 NS05 `active` 카드를 넣는다(이벤트 없음)."""
    await api.runtime.writer.run_write(card_insert(items=items))


def count_recommendations(db: Path) -> int:
    with connect(db) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0])


def updated_events(api: RunningApp) -> list[Any]:
    return [e for e in api.events if e.name == UPDATED_EVENT]


# ---- G2 질문 유형별 이벤트 순서 ----


async def test_general_question_streams_summary_then_tokens_then_done(pipeline_db: Path) -> None:
    async with running_app() as api:
        thread_id = await create_thread(api, INTAKE_PATIENT)

        events = await ask(api, thread_id, GENERAL)

    assert shape(events) == [*SUMMARY_PAIR, "token", "done"]


async def test_evidence_question_streams_search_then_tokens_then_done(pipeline_db: Path) -> None:
    async with running_app() as api:
        thread_id = await create_thread(api, INTAKE_PATIENT)

        events = await ask(api, thread_id, EVIDENCE)

    assert shape(events) == [*SEARCH_PAIR, "token", "done"]


async def test_edit_success_updates_card_and_streams_card_updated(pipeline_db: Path) -> None:
    async with running_app() as api:
        await add_card(api)
        thread_id = await create_thread(api, CARD_PATIENT)

        events = await ask(api, thread_id, EDIT)
        published = updated_events(api)
        card = read_card(api.app_db)

    assert shape(events) == [*SUMMARY_PAIR, *DRAFT_PAIR, "card_updated", "token", "done"]
    assert tool_ends(events, DRAFT_TOOL)[0].data["ok"] is True
    assert [e.data for e in events if e.event == "card_updated"] == [{"recommendation_id": CARD_ID}]
    assert card.last_modified_by.value == "chat"
    assert card.thread_id == thread_id
    assert len(published) == 1
    assert published[0].data["recommendation_id"] == CARD_ID
    kept = {item.item_id: item for item in card.items}
    assert kept[DOCTOR_ITEM.item_id] == DOCTOR_ITEM
    assert kept[THIRD_ITEM.item_id] == THIRD_ITEM
    assert "chat_followup" in kept


async def test_edit_rejected_when_doctor_patches_between_read_and_save(
    pipeline_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running_app() as api:
        await add_card(api)
        thread_id = await create_thread(api, CARD_PATIENT)
        real_save = SqliteChatCards.save
        doctor_items = [
            item_input(AGENT_ITEM),
            item_input(DOCTOR_ITEM, title=DOCTOR_TITLE),
            item_input(THIRD_ITEM),
        ]

        async def save_after_doctor_patch(
            self: SqliteChatCards,
            recommendation_id: str,
            edits: tuple[RecommendationItem, ...],
            expected_updated_at: datetime,
        ) -> Any:
            # 대화가 요약으로 카드를 읽은 뒤, 저장 전에 의사가 카드를 고친다.
            patched = await api.client.patch(patch_url(), json=patch_body(doctor_items))
            assert patched.status_code == 200, patched.text
            return await real_save(self, recommendation_id, edits, expected_updated_at)

        monkeypatch.setattr(SqliteChatCards, "save", save_after_doctor_patch)

        events = await ask(api, thread_id, EDIT)
        card = read_card(api.app_db)

    assert shape(events) == [*SUMMARY_PAIR, *DRAFT_PAIR, "token", "done"]
    assert tool_ends(events, DRAFT_TOOL)[0].data["ok"] is False
    assert card.last_modified_by.value == "doctor"
    assert card.thread_id is None
    titles = {item.item_id: item.title for item in card.items}
    assert titles[DOCTOR_ITEM.item_id] == DOCTOR_TITLE
    assert "chat_followup" not in titles


async def test_edit_without_card_answers_and_adds_no_card(pipeline_db: Path) -> None:
    async with running_app() as api:
        thread_id = await create_thread(api, CARD_PATIENT)
        before = count_recommendations(api.app_db)

        events = await ask(api, thread_id, EDIT)
        after = count_recommendations(api.app_db)

    assert shape(events) == [*SUMMARY_PAIR, "token", "done"]
    assert after == before
    assert updated_events(api) == []


async def test_edit_with_full_card_answers_without_draft(pipeline_db: Path) -> None:
    full = tuple(replace(AGENT_ITEM, item_id=f"rx{index:03d}") for index in range(100))
    async with running_app() as api:
        await add_card(api, full)
        thread_id = await create_thread(api, CARD_PATIENT)

        events = await ask(api, thread_id, EDIT)
        card = read_card(api.app_db)

    assert shape(events) == [*SUMMARY_PAIR, "token", "done"]
    assert card.items == full
    assert card.last_modified_by.value == "agent"


# ---- 응답 형식 ----


async def test_stream_is_event_stream_without_ids_and_keeps_korean(pipeline_db: Path) -> None:
    async with running_app() as api:
        thread_id = await create_thread(api, INTAKE_PATIENT)

        response = await post_message(api, thread_id, {"text": GENERAL})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    lines = response.text.replace("\r\n", "\n").split("\n")
    assert not any(line.startswith("id:") for line in lines)
    assert '"text": "[모의 ' in response.text  # 답변은 어절 조각으로 나간다
    assert "\\u" not in response.text


async def test_messages_after_stream_show_question_and_answer_only(pipeline_db: Path) -> None:
    async with running_app() as api:
        thread_id = await create_thread(api, INTAKE_PATIENT)
        events = await ask(api, thread_id, f"  {GENERAL}  ")

        body = await get_messages(api, thread_id)

    answer = "".join(e.data["text"] for e in events if e.event == "token")
    assert body["running"] is False
    assert body["messages"] == [
        {"role": "user", "text": GENERAL},
        {"role": "assistant", "text": answer},
    ]


# ---- 스트림 전 오류 ----


@pytest.mark.parametrize(
    "body",
    [
        {"text": ""},
        {"text": "   \n\t "},
        {"text": "가" * (MESSAGE_TEXT_MAX + 1)},
        {"text": GENERAL, "patient_id": INTAKE_PATIENT},
        {},
    ],
    ids=["empty", "blank", "too-long", "unknown-field", "missing-text"],
)
async def test_invalid_body_is_422(pipeline_db: Path, body: dict[str, object]) -> None:
    async with running_app() as api:
        thread_id = await create_thread(api, INTAKE_PATIENT)

        response = await post_message(api, thread_id, body)

    assert response.status_code == 422


async def test_text_of_max_length_after_strip_is_accepted(pipeline_db: Path) -> None:
    async with running_app() as api:
        thread_id = await create_thread(api, INTAKE_PATIENT)

        events = await ask(api, thread_id, f" {'가' * MESSAGE_TEXT_MAX} ")

    assert events[-1].event == "done"


async def test_missing_thread_is_404(pipeline_db: Path) -> None:
    async with running_app() as api:
        response = await post_message(api, MISSING_THREAD, {"text": GENERAL})

    assert response.status_code == 404


async def test_invalid_body_on_missing_thread_is_422(pipeline_db: Path) -> None:
    async with running_app() as api:
        response = await post_message(api, MISSING_THREAD, {"text": " "})

    assert response.status_code == 422


async def test_running_thread_is_409_thread_busy(pipeline_db: Path) -> None:
    async with running_app() as api:
        thread_id = await create_thread(api, INTAKE_PATIENT)
        busy = api.chat_deps.busy
        busy.reserve(thread_id)
        try:
            response = await post_message(api, thread_id, {"text": GENERAL})
        finally:
            busy.release(thread_id)

    assert response.status_code == 409
    assert response.json() == {"detail": "thread_busy"}


async def test_closed_runtime_is_503_and_leaves_no_reservation(pipeline_db: Path) -> None:
    async with running_app() as api:
        thread_id = await create_thread(api, INTAKE_PATIENT)
        api.runtime.tasks.close()

        response = await post_message(api, thread_id, {"text": GENERAL})

        assert response.status_code == 503
        assert not api.chat_deps.busy.is_running(thread_id)


# ---- SSE 생성기 ----


async def test_turn_stream_detaches_channel_when_closed_mid_stream() -> None:
    channel = TurnChannel("thr_unit")
    channel.send(chat_event.token("첫 조각"))
    channel.send(chat_event.token("둘째 조각"))
    stream = _turn_stream(channel)

    first = await stream.__anext__()
    await stream.aclose()

    assert first == {"event": "token", "data": '{"text": "첫 조각"}'}
    assert channel.detached is True
    assert channel.pending == 0
