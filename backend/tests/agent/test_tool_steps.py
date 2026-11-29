"""한 응답의 병렬 도구 호출 회귀 테스트 (대화 스펙 G3, 3.4 규칙 1·3·4).

실제 `create_agent` 그래프와 정해진 응답을 내는 모델을 쓴다. 모델은 같은 응답에 함께 부른 도구의
결과를 보지 못하므로, 그 결과로 기억한 카드를 기준으로 저장하면 안 된다.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from itertools import count
from typing import Any

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langsmith import tracing_context

from app.recommender.agent.memory_cards import InMemoryChatCards
from app.recommender.agent.tools import ChatCards, build_patient_tools
from app.services.fake_patient_data import ACTIVE_ID, PATIENT_WITH_ACTIVE
from app.services.ports import RecommendationCard, RecommendationItem
from tests.agent.support import (
    DRAFT_TOOL,
    SUMMARY_TOOL,
    THREAD_ID,
    Before,
    RecordingChatCards,
    ScriptedModel,
    active_card,
    body,
    items_args,
    make_scope,
    tool_call_message,
)
from tests.contracts.chat_cards import KEEP_ALL
from tests.jobs.support import TIMEOUT
from tests.storage.items import AGENT_ITEM, DOCTOR_ITEM

DOCTOR_EDIT = (AGENT_ITEM, replace(DOCTOR_ITEM, title="의사가 고친 제목"))
DRAFT_A = (replace(AGENT_ITEM, title="초안 A"), DOCTOR_ITEM)
DRAFT_B = (replace(AGENT_ITEM, title="초안 B"), DOCTOR_ITEM)

Call = tuple[str, dict[str, Any]]


class ThreadedChatCards:
    """DB 구현처럼 호출마다 `to_thread`로 넘기고 한 번에 하나씩 실행한다."""

    def __init__(self, inner: ChatCards) -> None:
        self._inner = inner
        self._lock = threading.Lock()

    def _run(self, call: Callable[[], Any]) -> Any:
        with self._lock:
            return asyncio.run(call())

    async def current(self) -> RecommendationCard | None:
        return await asyncio.to_thread(self._run, self._inner.current)

    async def save(
        self,
        recommendation_id: str,
        edits: tuple[RecommendationItem, ...],
        expected_updated_at: datetime,
    ) -> RecommendationCard:
        return await asyncio.to_thread(
            self._run, lambda: self._inner.save(recommendation_id, edits, expected_updated_at)
        )


Proceed = Callable[[], Awaitable[Any]]
Hook = Callable[[Proceed], Awaitable[Any]]  # 실제 동작을 부를 시점을 이벤트로 정한다


class GatedChatCards:
    """도착 순서(0부터)로 고른 `current`·`save` 호출의 실행 시점을 훅이 정한다."""

    def __init__(self, inner: ChatCards) -> None:
        self._inner = inner
        self.on_current: dict[int, Hook] = {}
        self.on_save: dict[int, Hook] = {}
        self._currents = count()
        self._saves = count()

    @staticmethod
    async def _run(hook: Hook | None, proceed: Proceed) -> Any:
        return await (proceed() if hook is None else hook(proceed))

    async def current(self) -> RecommendationCard | None:
        return await self._run(self.on_current.get(next(self._currents)), self._inner.current)

    async def save(
        self,
        recommendation_id: str,
        edits: tuple[RecommendationItem, ...],
        expected_updated_at: datetime,
    ) -> RecommendationCard:
        return await self._run(
            self.on_save.get(next(self._saves)),
            lambda: self._inner.save(recommendation_id, edits, expected_updated_at),
        )


def _hook(
    *,
    arrived: asyncio.Event | None = None,
    after: asyncio.Event | None = None,
    then: Before | None = None,
    done: asyncio.Event | None = None,
) -> Hook:
    """도착을 알리고(`arrived`), `after`를 기다려 `then`을 한 뒤 실행하고, 끝나면 `done`을 켠다."""

    async def run(proceed: Proceed) -> Any:
        if arrived is not None:
            arrived.set()
        if after is not None:
            await after.wait()
        if then is not None:
            await then()
        try:
            return await proceed()
        finally:
            if done is not None:
                done.set()

    return run


class Turn:
    """NS01 active 카드(에이전트·의사 항목) 하나로 도는 대화 한 턴."""

    def __init__(self, wrap: Callable[[ChatCards], ChatCards], config: RunnableConfig) -> None:
        self.store = InMemoryChatCards(PATIENT_WITH_ACTIVE, THREAD_ID, (active_card(KEEP_ALL),))
        self.wrapped = wrap(self.store)
        self.cards = RecordingChatCards(self.wrapped)
        self._config = config

    async def doctor_edits(self) -> None:
        """도구 밖에서 먼저 커밋된 수정(`v2`)."""
        await self.store.save(ACTIVE_ID, DOCTOR_EDIT, (await self.stored()).updated_at)

    async def stored(self) -> RecommendationCard:
        card = await self.store.current()
        assert card is not None
        return card

    async def run(self, *responses: list[Call] | tuple[Before, list[Call]]) -> list[ToolMessage]:
        """응답(도구 호출 목록)을 차례로 낸 뒤 끝낸다. 도구 결과를 호출 순서대로 돌려준다."""
        script: list[tuple[Before | None, AIMessage]] = []
        for index, response in enumerate(responses):
            before, calls = response if isinstance(response, tuple) else (None, response)
            ids = (f"c{index}-{n}" for n in range(len(calls)))
            message = tool_call_message(
                *((call_id, name, args) for call_id, (name, args) in zip(ids, calls, strict=True))
            )
            script.append((before, message))
        script.append((None, AIMessage("끝")))
        tools = list(build_patient_tools(make_scope(cards=self.cards)))
        agent = create_agent(ScriptedModel(script=script), tools=tools)
        with tracing_context(enabled=False):
            async with asyncio.timeout(TIMEOUT):
                state = await agent.ainvoke({"messages": [HumanMessage("질문")]}, self._config)
        return [message for message in state["messages"] if isinstance(message, ToolMessage)]


SUMMARY: Call = (SUMMARY_TOOL, {"days": 7})


def _draft(items: tuple[RecommendationItem, ...]) -> Call:
    return DRAFT_TOOL, {"items": items_args(items)}


@pytest.fixture(
    params=[
        (lambda cards: cards, {}),
        (ThreadedChatCards, {"max_concurrency": 1}),
        (ThreadedChatCards, {}),
    ],
    ids=["no_wait", "to_thread_one_at_a_time", "to_thread"],
)
def turn(request: pytest.FixtureRequest) -> Turn:
    wrap, config = request.param
    return Turn(wrap, {**config})


async def test_draft_beside_reread_does_not_overwrite_doctor_edit(turn: Turn) -> None:
    """A. 요약(v1) → 의사 수정(v2) → 한 응답의 [요약, v1 기준 초안]."""
    *_, draft = await turn.run([SUMMARY], (turn.doctor_edits, [SUMMARY, _draft(DRAFT_A)]))

    assert body(draft)["ok"] is False
    assert (await turn.stored()).items == DOCTOR_EDIT


async def test_draft_beside_first_read_fails_card_not_read(turn: Turn) -> None:
    """B. 첫 응답이 [요약, 초안]."""
    _, draft = await turn.run([SUMMARY, _draft(DRAFT_A)])

    assert body(draft)["reason"] == "card_not_read"
    assert turn.cards.saves == []
    assert (await turn.stored()).items == KEEP_ALL


async def test_two_drafts_in_one_response_save_only_one(turn: Turn) -> None:
    """C. 한 응답의 초안 두 개."""
    _, *drafts = await turn.run([SUMMARY], [_draft(DRAFT_A), _draft(DRAFT_B)])

    pairs = zip((DRAFT_A, DRAFT_B), drafts, strict=True)
    saved = [items for items, draft in pairs if body(draft)["ok"]]
    assert len(saved) == 1
    assert (await turn.stored()).items == saved[0]


async def test_draft_in_next_response_edits_again(turn: Turn) -> None:
    """D. 다음 단계의 재수정(규칙 3)."""
    _, first, second = await turn.run([SUMMARY], [_draft(DRAFT_A)], [_draft(DRAFT_B)])

    assert (body(first)["ok"], body(second)["ok"]) == (True, True)
    assert (await turn.stored()).items == DRAFT_B


async def test_draft_after_reread_result_is_seen_is_saved(turn: Turn) -> None:
    """거절된 뒤에도 같은 응답의 요약 결과를 본 다음 응답에서는 다시 조회 없이 고친다."""
    *_, retry = await turn.run([SUMMARY, _draft(DRAFT_A)], [_draft(DRAFT_B)])

    assert body(retry)["ok"] is True
    assert (await turn.stored()).items == DRAFT_B


# ---- 한 단계에서 서로 다른 버전의 카드가 모델에 가는 경우 ---------------------------------
# 첫 응답의 요약이 `current` 0번이다. 아래 훅 번호는 그 뒤 도착 순서다.


def _gated_turn() -> tuple[Turn, GatedChatCards]:
    turn = Turn(GatedChatCards, {})
    assert isinstance(turn.wrapped, GatedChatCards)
    return turn, turn.wrapped


def _titles(summary: ToolMessage) -> list[str]:
    return [item["title"] for item in body(summary)["card"]["items"]]


async def test_doctor_edit_between_draft_save_and_summary_read_is_kept() -> None:
    """시나리오 1. [요약, 초안]: 초안 저장 → 의사 수정 → 요약 읽기."""
    turn, gates = _gated_turn()
    saved = asyncio.Event()
    gates.on_current[1] = _hook(after=saved, then=turn.doctor_edits)
    gates.on_save[0] = _hook(done=saved)

    _, _, first, second = await turn.run([SUMMARY], [SUMMARY, _draft(DRAFT_A)], [_draft(DRAFT_B)])

    assert body(first)["ok"] is True
    assert body(second)["reason"] == "card_not_read"
    assert (await turn.stored()).items == DOCTOR_EDIT


async def test_doctor_edit_between_reversed_summary_reads_is_kept() -> None:
    """시나리오 2. [요약, 요약]: 뒤 호출이 먼저 읽음 → 의사 수정 → 앞 호출이 읽음."""
    turn, gates = _gated_turn()
    later_read = asyncio.Event()
    gates.on_current[1] = _hook(after=later_read, then=turn.doctor_edits)
    gates.on_current[2] = _hook(done=later_read)

    _, newer, older, draft = await turn.run([SUMMARY], [SUMMARY, SUMMARY], [_draft(DRAFT_A)])

    assert _titles(newer) == [item.title for item in DOCTOR_EDIT]
    assert _titles(older) == [item.title for item in KEEP_ALL]  # 모델은 이쪽을 최신으로 본다
    assert body(draft)["reason"] == "card_not_read"
    assert (await turn.stored()).items == DOCTOR_EDIT


async def test_third_summary_in_mixed_step_does_not_restore_card() -> None:
    """버전이 섞인 단계의 세 번째 요약은 기억을 되살리지 않고, 다음 단계의 요약부터 정상이다."""
    turn, gates = _gated_turn()
    old_read, new_read = asyncio.Event(), asyncio.Event()
    gates.on_current[1] = _hook(after=old_read, then=turn.doctor_edits, done=new_read)
    gates.on_current[2] = _hook(done=old_read)
    gates.on_current[3] = _hook(after=new_read)

    *_, rejected, _, retried = await turn.run(
        [SUMMARY], [SUMMARY, SUMMARY, SUMMARY], [_draft(DRAFT_A)], [SUMMARY], [_draft(DRAFT_B)]
    )

    assert body(rejected)["reason"] == "card_not_read"
    assert body(retried)["ok"] is True
    assert (await turn.stored()).items == DRAFT_B


async def test_draft_saved_after_summary_read_in_same_step_needs_reading_again() -> None:
    """[초안, 요약]: 요약이 옛 카드를 읽은 뒤 초안 저장. 모델이 마지막에 보는 것은 옛 카드다."""
    turn, gates = _gated_turn()
    read = asyncio.Event()
    gates.on_current[1] = _hook(done=read)
    gates.on_save[0] = _hook(after=read)

    _, first, summary, second = await turn.run(
        [SUMMARY], [_draft(DRAFT_A), SUMMARY], [_draft(DRAFT_B)]
    )

    assert body(first)["ok"] is True
    assert _titles(summary) == [item.title for item in KEEP_ALL]
    assert body(second)["reason"] == "card_not_read"
    assert (await turn.stored()).items == DRAFT_A


async def test_draft_saved_in_mixed_step_does_not_restore_card() -> None:
    """[요약, 요약, 초안]: 요약끼리 카드 ID가 달라 섞인 뒤 초안이 저장돼도 기억하지 않는다."""
    turn, gates = _gated_turn()
    drafting, first_read, second_read = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def read_other_card(proceed: Proceed) -> RecommendationCard:
        await first_read.wait()
        second_read.set()
        return replace(await proceed(), recommendation_id="rec-other")

    gates.on_current[1] = _hook(after=drafting, done=first_read)
    gates.on_current[2] = read_other_card
    gates.on_save[0] = _hook(arrived=drafting, after=second_read)

    *_, first, second = await turn.run(
        [SUMMARY], [SUMMARY, SUMMARY, _draft(DRAFT_A)], [_draft(DRAFT_B)]
    )

    assert body(first)["ok"] is True
    assert body(second)["reason"] == "card_not_read"
    assert (await turn.stored()).items == DRAFT_A


async def test_stale_draft_does_not_hide_version_mix_of_step() -> None:
    """[요약, 요약, 초안]: 옛 카드 읽기 → 의사 수정 → 초안 stale → 새 카드 읽기."""
    turn, gates = _gated_turn()
    drafting, old_read, rejected = asyncio.Event(), asyncio.Event(), asyncio.Event()
    gates.on_current[1] = _hook(after=rejected)
    gates.on_current[2] = _hook(after=drafting, done=old_read)
    gates.on_save[0] = _hook(
        arrived=drafting, after=old_read, then=turn.doctor_edits, done=rejected
    )

    _, newer, older, stale, second = await turn.run(
        [SUMMARY], [SUMMARY, SUMMARY, _draft(DRAFT_A)], [_draft(DRAFT_B)]
    )

    assert (_titles(newer)[1], _titles(older)[1]) == (DOCTOR_EDIT[1].title, DOCTOR_ITEM.title)
    assert body(stale)["reason"] == "card_changed"
    assert body(second)["reason"] == "card_not_read"
    assert (await turn.stored()).items == DOCTOR_EDIT


async def test_same_version_summaries_in_one_step_keep_card() -> None:
    turn, _ = _gated_turn()

    *_, draft = await turn.run([SUMMARY, SUMMARY], [_draft(DRAFT_A)])

    assert body(draft)["ok"] is True


async def test_stale_second_draft_keeps_first_drafts_saved_card() -> None:
    """한 응답의 초안 두 개: A 저장 → B stale. 다음 초안은 A의 저장 결과를 기준으로 저장된다."""
    turn, gates = _gated_turn()
    both, saved = asyncio.Event(), asyncio.Event()
    gates.on_save[0] = _hook(after=both, done=saved)
    gates.on_save[1] = _hook(arrived=both, after=saved)

    _, first, stale, second = await turn.run(
        [SUMMARY], [_draft(DRAFT_A), _draft(DRAFT_B)], [_draft(DRAFT_B)]
    )

    assert body(first)["ok"] is True
    assert body(stale)["reason"] == "card_changed"
    assert body(second)["ok"] is True
    assert (await turn.stored()).items == DRAFT_B


async def test_doctor_edit_after_first_draft_is_kept_when_second_draft_is_stale() -> None:
    """한 응답의 초안 두 개: A 저장 → 의사 수정 → B stale. 다음 초안도 거절된다."""
    turn, gates = _gated_turn()
    both, saved = asyncio.Event(), asyncio.Event()
    gates.on_save[0] = _hook(after=both, done=saved)
    gates.on_save[1] = _hook(arrived=both, after=saved, then=turn.doctor_edits)

    *_, stale, second = await turn.run(
        [SUMMARY], [_draft(DRAFT_A), _draft(DRAFT_B)], [_draft(DRAFT_B)]
    )

    assert (body(stale)["reason"], body(second)["reason"]) == ("card_changed", "card_changed")
    assert (await turn.stored()).items == DOCTOR_EDIT


async def test_old_version_arriving_last_in_mixed_step_does_not_restore_card() -> None:
    """[요약, 요약, 요약]: 옛 카드 → 새 카드 → 먼저 읽어 둔 옛 카드 순서로 결과가 도착한다."""
    turn, gates = _gated_turn()
    old_read, new_read = asyncio.Event(), asyncio.Event()

    async def read_first_deliver_last(proceed: Proceed) -> RecommendationCard:
        card = await proceed()
        await new_read.wait()
        return card

    gates.on_current[1] = read_first_deliver_last
    gates.on_current[2] = _hook(done=old_read)
    gates.on_current[3] = _hook(after=old_read, then=turn.doctor_edits, done=new_read)

    *_, draft = await turn.run([SUMMARY], [SUMMARY, SUMMARY, SUMMARY], [_draft(DRAFT_A)])

    assert body(draft)["reason"] == "card_not_read"
    assert turn.cards.saves == []


async def test_different_card_ids_with_same_time_in_one_step_need_reading_again() -> None:
    turn, gates = _gated_turn()

    async def read_other_card(proceed: Proceed) -> RecommendationCard:
        return replace(await proceed(), recommendation_id="rec-other")

    gates.on_current[1] = read_other_card

    *_, draft = await turn.run([SUMMARY], [SUMMARY, SUMMARY], [_draft(DRAFT_A)])

    assert body(draft)["reason"] == "card_not_read"
    assert turn.cards.saves == []
