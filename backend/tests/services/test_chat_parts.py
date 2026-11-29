"""대화 턴 부품 테스트: 실행 예약·이벤트 채널·카드 접근·의존성 묶음 (대화 스펙 3.6, 계획 D3·D6).

카드 접근은 `card_db`(R0001: `rx1` 에이전트, `rx2` 의사, 대화 T0001)와 `GenerationEnvs` 런타임을
쓴다. 쓰기 순서는 쓰기 실행기 스레드를 `ThreadGate`로 멈춰 정하고, 기다림은 모두 `TIMEOUT` 상한을
둔다(sleep 경과에 기대지 않는다).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from app.recommender.agent.events import ChatEvent
from app.services import recommendations as rec_service
from app.services.chat import (
    TURN_QUEUE_SIZE,
    BusyThreads,
    CheckpointerSlot,
    SqliteChatCards,
    ThreadBusyError,
    TurnChannel,
)
from app.services.clock import format_app_timestamp
from app.services.item_rules import ItemEdit
from app.services.ports import (
    ModifiedBy,
    PrescriptionType,
    StaleRecommendationError,
)
from app.services.unit_of_work import WriteResult
from tests.services.cards import CARD_ID, THREAD_ID, read_card
from tests.services.chat_turn_support import collect
from tests.services.gates import ThreadGate
from tests.services.generation import TIMEOUT, GenerationEnv, GenerationEnvs
from tests.storage.items import AGENT_ITEM, DOCTOR_ITEM
from tests.storage.rows import PATIENT_ID

UPDATED_EVENT = "recommendation.updated"
CHAT_LOGGER = "app.services.chat"
OTHER_THREAD = "T0002"

CHAT_EDITS = (
    dataclasses.replace(AGENT_ITEM, title="식사 강화 10일", duration_days=10),
    DOCTOR_ITEM,
)
DOCTOR_EDIT = ItemEdit(
    item_id="rx1",
    type=PrescriptionType.FOOD_FORTIFICATION,
    title="식사 강화 14일",
    detail="의사가 고침",
    duration_days=14,
    review_date=None,
)


def _token(index: int) -> ChatEvent:
    return ChatEvent("token", {"text": str(index)})


# ---- BusyThreads ----


def test_reserve_same_thread_twice_raises_busy() -> None:
    busy = BusyThreads()
    busy.reserve(THREAD_ID)

    with pytest.raises(ThreadBusyError):
        busy.reserve(THREAD_ID)

    assert busy.is_running(THREAD_ID)


def test_reserve_other_thread_succeeds_while_one_is_reserved() -> None:
    busy = BusyThreads()
    busy.reserve(THREAD_ID)

    busy.reserve(OTHER_THREAD)

    assert busy.is_running(THREAD_ID)
    assert busy.is_running(OTHER_THREAD)


def test_release_allows_reserve_again_and_is_idempotent() -> None:
    busy = BusyThreads()
    busy.reserve(THREAD_ID)

    busy.release(THREAD_ID)
    busy.release(THREAD_ID)  # 여러 번 불러도 안전하다
    busy.release("never-reserved")

    assert not busy.is_running(THREAD_ID)
    busy.reserve(THREAD_ID)
    assert busy.is_running(THREAD_ID)


# ---- TurnChannel ----


async def test_channel_delivers_events_in_order_and_ends_on_finish() -> None:
    channel = TurnChannel(THREAD_ID)
    events = [_token(index) for index in range(3)]
    for event in events:
        channel.send(event)
    channel.finish()

    assert await collect(channel) == events
    assert not channel.detached


async def test_channel_overflow_detaches_without_blocking(
    caplog: pytest.LogCaptureFixture,
) -> None:
    channel = TurnChannel(THREAD_ID)
    caplog.set_level(logging.WARNING, logger=CHAT_LOGGER)

    for index in range(TURN_QUEUE_SIZE + 1):
        channel.send(_token(index))  # 소비자가 없어도 막히거나 예외가 나지 않는다
        assert channel.pending <= TURN_QUEUE_SIZE

    assert channel.detached
    assert await collect(channel) == []
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert THREAD_ID in warnings[0].getMessage()


async def test_channel_drops_sends_after_detach() -> None:
    channel = TurnChannel(THREAD_ID)
    channel.detach()

    for index in range(TURN_QUEUE_SIZE):
        channel.send(_token(index))

    assert channel.pending == 0
    channel.finish()
    assert await collect(channel) == []


async def test_channel_finish_on_full_queue_ends_consumer() -> None:
    channel = TurnChannel(THREAD_ID)
    for index in range(TURN_QUEUE_SIZE):
        channel.send(_token(index))
    assert channel.pending == TURN_QUEUE_SIZE
    assert not channel.detached

    channel.finish()

    assert channel.detached
    assert await collect(channel) == []


async def test_channel_put_yields_only_from_half_full_queue() -> None:
    channel = TurnChannel(THREAD_ID, maxsize=4)
    ran = asyncio.Event()

    async def other() -> None:
        ran.set()

    task = asyncio.get_running_loop().create_task(other())
    await channel.put(_token(0))  # 1개: 상한의 절반 미만이라 양보하지 않는다
    assert not ran.is_set()

    await channel.put(_token(1))  # 2개: 절반에 닿아 한 번 양보한다
    assert ran.is_set()
    await asyncio.wait_for(task, TIMEOUT)
    channel.finish()
    assert await collect(channel) == [_token(0), _token(1)]


async def test_channel_put_after_detach_drops_without_yield() -> None:
    channel = TurnChannel(THREAD_ID, maxsize=2)
    channel.detach()
    ran = asyncio.Event()

    async def other() -> None:
        ran.set()

    task = asyncio.get_running_loop().create_task(other())
    for index in range(4):
        await channel.put(_token(index))

    assert not ran.is_set()
    assert channel.pending == 0
    await asyncio.wait_for(task, TIMEOUT)


async def test_channel_finish_twice_ends_once() -> None:
    channel = TurnChannel(THREAD_ID)
    channel.send(_token(0))
    channel.finish()
    channel.finish()

    assert await collect(channel) == [_token(0)]
    assert channel.pending == 0


# ---- SqliteChatCards ----


@pytest.fixture
async def env(card_db: Path) -> AsyncIterator[GenerationEnv]:
    async with GenerationEnvs(card_db) as envs:
        yield envs()


def _cards(env: GenerationEnv) -> SqliteChatCards:
    return SqliteChatCards(env.runtime, PATIENT_ID, THREAD_ID)


async def test_current_returns_bound_patient_card(card_db: Path, env: GenerationEnv) -> None:
    card = await _cards(env).current()

    assert card == read_card(card_db)


async def test_save_stores_chat_edit_and_publishes(card_db: Path, env: GenerationEnv) -> None:
    cards = _cards(env)
    before = await cards.current()
    assert before is not None

    saved = await asyncio.wait_for(cards.save(CARD_ID, CHAT_EDITS, before.updated_at), TIMEOUT)

    stored = read_card(card_db)
    assert saved == stored
    assert stored.items == CHAT_EDITS
    assert stored.last_modified_by is ModifiedBy.CHAT
    assert stored.thread_id == THREAD_ID
    assert stored.updated_at == env.runtime.clock.now()
    assert [event.name for event in env.events] == [UPDATED_EVENT]


async def test_save_rejects_timezone_aware_expected_time(card_db: Path, env: GenerationEnv) -> None:
    cards = _cards(env)
    aware = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)

    with pytest.raises(ValueError):
        await cards.save(CARD_ID, CHAT_EDITS, aware)

    assert env.events == []


def _doctor_write(expected: str, now: datetime) -> Any:
    def write(conn: Any) -> Any:
        # 모듈 속성으로 찾아 게이트 패치가 적용되게 한다.
        return rec_service.edit_by_doctor(conn, CARD_ID, (DOCTOR_EDIT,), expected, now)

    return write


async def test_doctor_commit_first_makes_chat_save_stale(
    card_db: Path, env: GenerationEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    cards = _cards(env)
    before = await cards.current()
    assert before is not None
    expected_text = format_app_timestamp(before.updated_at)
    gate = ThreadGate()
    gate.patch(monkeypatch, rec_service, "edit_by_doctor")
    writer = env.runtime.writer

    doctor = asyncio.create_task(
        writer.run_write(_doctor_write(expected_text, env.runtime.clock.now()))
    )
    await gate.wait_entered()  # 의사 쓰기가 실행기 스레드를 잡았다
    chat = asyncio.create_task(cards.save(CARD_ID, CHAT_EDITS, before.updated_at))
    gate.release.set()

    await asyncio.wait_for(doctor, TIMEOUT)
    with pytest.raises(StaleRecommendationError):
        await asyncio.wait_for(chat, TIMEOUT)
    stored = read_card(card_db)
    assert stored.last_modified_by is ModifiedBy.DOCTOR
    assert stored.items[0].title == DOCTOR_EDIT.title
    assert [event.name for event in env.events] == [UPDATED_EVENT]


async def test_chat_commit_first_makes_doctor_edit_stale(
    card_db: Path, env: GenerationEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    cards = _cards(env)
    before = await cards.current()
    assert before is not None
    expected_text = format_app_timestamp(before.updated_at)
    gate = ThreadGate()
    gate.patch(monkeypatch, rec_service, "edit_by_chat")
    writer = env.runtime.writer

    chat = asyncio.create_task(cards.save(CARD_ID, CHAT_EDITS, before.updated_at))
    await gate.wait_entered()  # 대화 쓰기가 실행기 스레드를 잡았다
    doctor = asyncio.create_task(
        writer.run_write(_doctor_write(expected_text, env.runtime.clock.now()))
    )
    gate.release.set()

    await asyncio.wait_for(chat, TIMEOUT)
    with pytest.raises(StaleRecommendationError):
        await asyncio.wait_for(doctor, TIMEOUT)
    stored = read_card(card_db)
    assert stored.last_modified_by is ModifiedBy.CHAT
    assert stored.items == CHAT_EDITS
    assert [event.name for event in env.events] == [UPDATED_EVENT]


async def test_cancelled_save_caller_still_commits_and_publishes(
    card_db: Path, env: GenerationEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    cards = _cards(env)
    before = await cards.current()
    assert before is not None
    gate = ThreadGate()
    gate.patch(monkeypatch, rec_service, "edit_by_chat")

    caller = asyncio.create_task(cards.save(CARD_ID, CHAT_EDITS, before.updated_at))
    await gate.wait_entered()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert env.events == []  # 아직 커밋 전이다

    gate.release.set()
    await env.drain()

    stored = read_card(card_db)
    assert stored.items == CHAT_EDITS
    assert stored.last_modified_by is ModifiedBy.CHAT
    assert [event.name for event in env.events] == [UPDATED_EVENT]


async def test_cancelled_save_caller_still_runs_write_queued_behind_another(
    card_db: Path, env: GenerationEnv
) -> None:
    """앞선 쓰기에 막혀 아직 시작하지 않은 저장도 호출자가 취소된 뒤 실행된다.

    쓰기 실행기만으로는 대기 중인 작업이 호출자 취소와 함께 취소되므로, 앱 소유 태스크로
    기다리는지(`run_shielded`)를 이 경우가 가른다.
    """
    cards = _cards(env)
    before = await cards.current()
    assert before is not None
    writer = env.runtime.writer
    gate = ThreadGate()

    def blocker(conn: sqlite3.Connection) -> WriteResult[None]:
        gate.hold()
        return WriteResult(None)

    blocking = asyncio.create_task(writer.run_write(blocker))
    await gate.wait_entered()
    caller = asyncio.create_task(cards.save(CARD_ID, CHAT_EDITS, before.updated_at))
    await asyncio.sleep(0)  # caller가 한 번 돌아 앱 소유 쓰기 태스크를 만들게 한다

    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    gate.release.set()
    await asyncio.wait_for(blocking, TIMEOUT)
    await env.drain()
    # 실행기는 작업을 순서대로 돌리므로, 뒤에 넣은 빈 쓰기가 끝나면 앞선 작업도 끝났다.
    await asyncio.wait_for(writer.run_write(lambda conn: WriteResult(None)), TIMEOUT)

    assert read_card(card_db).items == CHAT_EDITS
    assert [event.name for event in env.events] == [UPDATED_EVENT]


# ---- CheckpointerSlot ----


def test_checkpointer_slot_get_before_set_raises() -> None:
    slot = CheckpointerSlot()

    with pytest.raises(RuntimeError):
        slot.get()


def test_checkpointer_slot_set_get_clear() -> None:
    slot = CheckpointerSlot()
    saver = cast(Any, object())

    slot.set(saver)
    assert slot.get() is saver

    slot.clear()
    with pytest.raises(RuntimeError):
        slot.get()
