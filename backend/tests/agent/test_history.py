"""짝 없는 도구 호출 복구와 화면용 메시지 추출 (대화 스펙 3.6 복구, 계획 Story 6)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_core.runnables import RunnableConfig
from langgraph.channels.binop import BinaryOperatorAggregate
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Durability
from pydantic import Field

from app.recommender.agent.fake_model import FakeChatModel
from app.recommender.agent.history import (
    INTERRUPTED_RESULT,
    VisibleMessage,
    checkpoint_messages,
    repair_dangling_calls,
    visible_messages,
)
from tests.agent.support import (
    DRAFT_TOOL,
    SUMMARY_TOOL,
    THREAD_ID,
    HangingCards,
    committed_messages,
    drain,
    make_agent,
    make_scope,
    memory_cards,
    open_saver,
    run_turn,
    thread_config,
    tool_call_message,
)
from tests.jobs.support import TIMEOUT

EDIT_QUESTION = "카드 수정해 줘"
NEXT_QUESTION = "최근 섭취는 어때?"
# 틱마다 취소하는 반복의 상한. 실제 턴은 이보다 훨씬 적은 틱에 끝나며, 넘으면 테스트가 실패한다.
TICK_CAP = 5000


class RecordingFakeModel(FakeChatModel):
    """`FakeChatModel`과 같이 답하고, 호출마다 받은 메시지를 기록한다."""

    inputs: list[list[BaseMessage]] = Field(default_factory=list)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.inputs.append(list(messages))
        return super()._generate(messages, stop, run_manager, **kwargs)

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        self.inputs.append(list(messages))
        async for chunk in super()._astream(messages, stop, run_manager, **kwargs):
            yield chunk


def unpaired(messages: Sequence[BaseMessage]) -> list[str]:
    """짝 없는 도구 호출·결과 ID. 결과는 같은 호출 응답 뒤에 있어야 짝으로 본다."""
    problems: list[str] = []
    open_calls: set[str] = set()
    for message in messages:
        if isinstance(message, AIMessage):
            problems += [f"call:{call_id}" for call_id in sorted(open_calls)]
            open_calls = {call["id"] or "" for call in message.tool_calls}
        elif isinstance(message, ToolMessage):
            if message.tool_call_id in open_calls:
                open_calls.discard(message.tool_call_id)
            else:
                problems.append(f"result:{message.tool_call_id}")
        else:
            problems += [f"call:{call_id}" for call_id in sorted(open_calls)]
            open_calls = set()
    return problems + [f"call:{call_id}" for call_id in sorted(open_calls)]


def call_ids(messages: Sequence[BaseMessage]) -> list[str]:
    return [call["id"] or "" for m in messages if isinstance(m, AIMessage) for call in m.tool_calls]


def identity(messages: Sequence[BaseMessage]) -> list[tuple[str | None, str, Any]]:
    """메시지 비교용 (ID, 종류, 내용)."""
    return [(m.id, type(m).__name__, m.content) for m in messages]


# ---------------------------------------------------------------- repair_dangling_calls


TWO_CALLS = tool_call_message(("call_a", SUMMARY_TOOL, {"days": 7}), ("call_b", DRAFT_TOOL, {}))


def tool_result(call_id: str, name: str) -> ToolMessage:
    return ToolMessage("{}", tool_call_id=call_id, name=name)


def test_messages_channel_keeps_full_list_in_checkpoint() -> None:
    """복구는 `channel_values`에 전체 메시지 목록이 있다고 전제한다. 바뀌면 판정을 다시 본다."""
    assert type(make_agent(FakeChatModel()).channels["messages"]) is BinaryOperatorAggregate


@pytest.mark.parametrize(
    ("answered", "expected"),
    [
        ([], [("call_a", SUMMARY_TOOL), ("call_b", DRAFT_TOOL)]),
        (["call_a"], [("call_b", DRAFT_TOOL)]),
        (["call_b"], [("call_a", SUMMARY_TOOL)]),
        (["call_a", "call_b"], []),
    ],
    ids=["none_answered", "first_answered", "second_answered", "both_answered"],
)
async def test_repair_appends_missing_results_in_call_order(
    answered: list[str], expected: list[tuple[str, str]]
) -> None:
    agent = make_agent(FakeChatModel())
    names = {"call_a": SUMMARY_TOOL, "call_b": DRAFT_TOOL}
    results = [tool_result(call_id, names[call_id]) for call_id in answered]
    await agent.aupdate_state(
        thread_config(), {"messages": [HumanMessage("질문"), TWO_CALLS, *results]}, as_node="tools"
    )
    before = await committed_messages(agent.checkpointer, thread_config())

    async with asyncio.timeout(TIMEOUT):
        added = await repair_dangling_calls(agent, thread_config())

    after = await committed_messages(agent.checkpointer, thread_config())
    assert added == len(expected)
    appended = after[len(before) :]
    assert all(isinstance(m, ToolMessage) for m in appended)
    assert [(m.tool_call_id, m.name) for m in appended] == expected
    assert all(m.content == INTERRUPTED_RESULT and m.status == "error" for m in appended)
    assert identity(after[: len(before)]) == identity(before)
    assert unpaired(after) == []


async def test_repair_fills_dangling_calls_once() -> None:
    """결과 없는 호출을 채운 뒤 다시 부르면 덧붙이지 않고 메시지와 다음 단계도 그대로다."""
    agent = make_agent(FakeChatModel())
    await agent.aupdate_state(
        thread_config(), {"messages": [HumanMessage("질문"), TWO_CALLS]}, as_node="model"
    )

    first = await repair_dangling_calls(agent, thread_config())
    after_first = await committed_messages(agent.checkpointer, thread_config())
    # 결과가 모두 채워졌으므로 다음 단계는 모델이다.
    assert (await agent.aget_state(thread_config())).next == ("model",)
    second = await repair_dangling_calls(agent, thread_config())

    assert (first, second) == (2, 0)
    assert identity(await committed_messages(agent.checkpointer, thread_config())) == identity(
        after_first
    )
    assert (await agent.aget_state(thread_config())).next == ("model",)


async def test_repair_on_empty_thread_returns_zero() -> None:
    agent = make_agent(FakeChatModel())

    assert await repair_dangling_calls(agent, thread_config()) == 0
    assert await agent.checkpointer.aget_tuple(thread_config()) is None


async def test_repair_on_finished_thread_keeps_messages_and_next_step() -> None:
    """덧붙일 것이 없으면 판정한 체크포인트를 복제해 최신으로 만든다. 값과 다음 단계는 그대로다."""
    saver = InMemorySaver()
    await run_turn(FakeChatModel(), make_scope(), EDIT_QUESTION, saver)
    agent = make_agent(FakeChatModel(), checkpointer=saver)
    judged = await saver.aget_tuple(thread_config())
    assert judged is not None
    next_before = (await agent.aget_state(thread_config())).next
    count_before = len(await oldest_first(saver, thread_config()))

    results = [await repair_dangling_calls(agent, thread_config()) for _ in range(2)]

    latest = await saver.aget_tuple(thread_config())
    assert latest is not None
    assert results == [0, 0]
    # 호출마다 체크포인트 하나
    assert len(await oldest_first(saver, thread_config())) == count_before + 2
    assert (
        latest.config["configurable"]["checkpoint_id"]
        > judged.config["configurable"]["checkpoint_id"]
    )
    assert identity(checkpoint_messages(latest)) == identity(checkpoint_messages(judged))
    assert (await agent.aget_state(thread_config())).next == next_before == ()
    answer = await run_turn(FakeChatModel(), make_scope(), NEXT_QUESTION, saver)
    assert answer[0].text == NEXT_QUESTION
    assert answer[-1].text.startswith("[모의 응답]")


async def test_repair_on_question_only_thread_keeps_next_step() -> None:
    """질문만 확정된 스레드도 복제만 한다. 다음 단계(`model`)가 그대로라 다음 질문이 이어진다."""
    saver = InMemorySaver()
    agent = make_agent(FakeChatModel(), checkpointer=saver)
    await agent.aupdate_state(
        thread_config(), {"messages": [HumanMessage("질문")]}, as_node="__start__"
    )
    before = await committed_messages(saver, thread_config())

    assert await repair_dangling_calls(agent, thread_config()) == 0

    assert identity(await committed_messages(saver, thread_config())) == identity(before)
    assert (await agent.aget_state(thread_config())).next == ("model",)
    answer = await run_turn(FakeChatModel(), make_scope(), NEXT_QUESTION, saver)
    assert answer[0].text == NEXT_QUESTION
    assert answer[-1].text.startswith("[모의 응답]")
    after = await committed_messages(saver, thread_config())
    assert identity(after[: len(before)]) == identity(before)


async def test_repair_ignores_calls_before_a_later_answer() -> None:
    """마지막 메시지가 도구 호출도 도구 결과도 아니면 앞의 호출은 보지 않는다."""
    agent = make_agent(FakeChatModel())
    messages = [HumanMessage("질문"), TWO_CALLS, AIMessage("답")]
    await agent.aupdate_state(thread_config(), {"messages": messages}, as_node="model")

    assert await repair_dangling_calls(agent, thread_config()) == 0


async def test_repair_rejects_agent_without_checkpointer() -> None:
    agent = make_agent(FakeChatModel()).copy(update={"checkpointer": None})

    with pytest.raises(ValueError, match="체크포인터"):
        await repair_dangling_calls(agent, thread_config())


async def test_cancelled_tool_run_is_repaired_and_next_question_succeeds() -> None:
    saver = InMemorySaver()
    cards = HangingCards(memory_cards())
    model = RecordingFakeModel()
    agent = make_agent(model, make_scope(cards=cards), saver)

    task = asyncio.create_task(drain(agent, EDIT_QUESTION, thread_config()))
    async with asyncio.timeout(TIMEOUT):
        await cards.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        before = await committed_messages(saver, thread_config())
        added = await repair_dangling_calls(agent, thread_config())
        model.inputs.clear()
        answer = await run_turn(model, make_scope(), NEXT_QUESTION, saver)

    assert added == 1
    after = await committed_messages(saver, thread_config())
    assert identity(after[: len(before)]) == identity(before)
    assert answer[-1].text.startswith("[모의 응답]")
    assert model.inputs
    assert all(unpaired(messages) == [] for messages in model.inputs)


# ---------------------------------------------------------------- 늦게 반영되는 체크포인트


def ends_with_call(messages: Sequence[BaseMessage]) -> bool:
    return bool(messages) and isinstance(messages[-1], AIMessage) and bool(messages[-1].tool_calls)


def ends_with_question(messages: Sequence[BaseMessage]) -> bool:
    return bool(messages) and isinstance(messages[-1], HumanMessage)


async def oldest_first(
    saver: BaseCheckpointSaver[Any], config: RunnableConfig
) -> list[CheckpointTuple]:
    """스레드의 모든 체크포인트(오래된 것 먼저)."""
    return [saved async for saved in saver.alist(config)][::-1]


async def put_copy(saver: BaseCheckpointSaver[Any], saved: CheckpointTuple) -> None:
    """다른 체크포인터의 체크포인트를 ID·부모 그대로 넣는다(늦게 반영된 쓰기 흉내)."""
    target = saved.parent_config or {"configurable": {"thread_id": THREAD_ID, "checkpoint_ns": ""}}
    checkpoint = saved.checkpoint
    await saver.aput(target, checkpoint, saved.metadata, checkpoint["channel_versions"])


class LateLandingSaver(InMemorySaver):
    """`land_on_next_read`에 둔 체크포인트를 다음 `aget_tuple`이 값을 읽은 직후에 넣는다.

    복구가 판정용으로 읽은 뒤, 쓰기 전에 늦은 쓰기가 반영되는 순서를 정해 둔다.
    """

    def __init__(self) -> None:
        super().__init__()
        self.land_on_next_read: list[CheckpointTuple] = []

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        saved = await super().aget_tuple(config)
        landing, self.land_on_next_read = self.land_on_next_read, []
        for late in landing:
            await put_copy(self, late)
        return saved


@pytest.mark.parametrize("lands", ["between_read_and_write", "after_repair"])
@pytest.mark.parametrize(
    "repaired_at",
    [ends_with_question, ends_with_call],
    ids=["nothing_to_add", "dangling_call"],
)
async def test_late_checkpoint_does_not_become_latest(
    repaired_at: Callable[[Sequence[BaseMessage]], bool], lands: str
) -> None:
    """취소 전에 만든 체크포인트가 복구 도중·뒤에 늦게 반영돼도 다음 턴은 복구가 본 값에서 시작한다.

    완료된 카드 수정 턴의 체크포인트를 `repaired_at`을 처음 만족하는 것까지 넣고 복구한다.
    그다음부터 도구 호출로 끝나는 첫 체크포인트까지를 원래 ID로 늦게 넣는다.
    """
    source = InMemorySaver()
    await run_turn(FakeChatModel(), make_scope(), EDIT_QUESTION, source)
    history = await oldest_first(source, thread_config())
    cut = next(i for i, saved in enumerate(history) if repaired_at(checkpoint_messages(saved)))
    late_end = next(
        i for i in range(cut + 1, len(history)) if ends_with_call(checkpoint_messages(history[i]))
    )
    saver = LateLandingSaver()
    for saved in history[: cut + 1]:
        await put_copy(saver, saved)
    late = history[cut + 1 : late_end + 1]
    seen = checkpoint_messages(history[cut])

    if lands == "between_read_and_write":
        saver.land_on_next_read = late
    await repair_dangling_calls(make_agent(FakeChatModel(), checkpointer=saver), thread_config())
    if lands == "after_repair":
        for saved in late:
            await put_copy(saver, saved)
    model = RecordingFakeModel()
    await run_turn(model, make_scope(), NEXT_QUESTION, saver)

    after = await committed_messages(saver, thread_config())
    assert identity(after[: len(seen)]) == identity(seen)
    assert all(unpaired(messages) == [] for messages in [*model.inputs, after])


# ---------------------------------------------------------------- 이벤트 루프 틱마다 취소


FIRST_TURN = "first"  # 취소되는 턴의 체크포인트 메타데이터 표식


async def cancel_after_ticks(
    saver: BaseCheckpointSaver[Any], config: RunnableConfig, ticks: int, durability: Durability
) -> bool:
    """카드 수정 턴을 `ticks`틱 뒤에 취소한다. 취소 전에 턴이 끝났으면 참.

    이 턴의 체크포인트는 메타데이터 `turn=FIRST_TURN`으로 나중에 찾는다.
    """
    agent = make_agent(FakeChatModel(), make_scope(), saver)
    first: RunnableConfig = {**config, "metadata": {"turn": FIRST_TURN}}

    task = asyncio.create_task(drain(agent, EDIT_QUESTION, first, durability=durability))
    for _ in range(ticks):
        await asyncio.sleep(0)
    finished = task.done()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    return finished


def message_kinds(saved: CheckpointTuple) -> frozenset[str]:
    """확정되지 않은 쓰기(pending writes)에 남은 메시지 종류."""
    return frozenset(
        type(m).__name__
        for _, channel, value in saved.pending_writes or []
        if channel == "messages"
        for m in value
    )


@dataclass(frozen=True)
class TickOutcome:
    finished: bool  # 취소 전에 턴이 끝났다
    pending: frozenset[str]  # 취소된 턴의 마지막 체크포인트에 남은 미확정 메시지 종류
    added: int  # 복구가 덧붙인 결과 수
    problems: tuple[str, ...]  # 짝·ID·접두부 위반


async def thread_history(
    saver: BaseCheckpointSaver[Any], config: RunnableConfig
) -> dict[str, CheckpointTuple]:
    """스레드의 모든 체크포인트(체크포인트 ID → 튜플)."""
    return {
        saved.config["configurable"]["checkpoint_id"]: saved async for saved in saver.alist(config)
    }


def ancestry(history: dict[str, CheckpointTuple], latest: str) -> list[str]:
    """최신 체크포인트에서 부모를 따라간 ID 목록(최신 먼저)."""
    chain = [latest]
    while (parent := history[chain[-1]].parent_config) is not None:
        chain.append(parent["configurable"]["checkpoint_id"])
    return chain


def repair_input(history: dict[str, CheckpointTuple], chain: list[str]) -> str | None:
    """복구가 읽은 체크포인트 ID. 취소된 턴이 체크포인트를 남기지 않았으면 `None`.

    최종 기록의 조상 중 다음 턴이 만든 것을 건너뛴 첫 체크포인트가 다음 턴의 출발점이다.
    그것이 결과를 덧붙인 복구 체크포인트(`source=update`)면 그 부모를, 복제(`source=fork`)거나
    취소된 턴의 것이면 그 자신을 본다(복제는 복구가 읽은 체크포인트와 값이 같다).
    """
    start = next(
        (
            cid
            for cid in chain
            if history[cid].metadata.get("turn") == FIRST_TURN
            or history[cid].metadata.get("source") in ("update", "fork")
        ),
        None,
    )
    if start is None:
        return None
    parent = history[start].parent_config
    if history[start].metadata.get("source") == "update" and parent is not None:
        return parent["configurable"]["checkpoint_id"]
    return start


async def cancel_repair_and_continue(
    saver: BaseCheckpointSaver[Any], index: int, durability: Durability
) -> TickOutcome:
    """`index`틱에서 취소 → 곧바로 복구 → 다음 질문. 진단은 모두 다음 질문이 끝난 뒤 읽는다.

    취소 뒤 복구 전에 체크포인터를 읽으면 늦게 반영되는 쓰기가 먼저 반영돼 경합이 가려진다.
    """
    config = thread_config(f"thr_tick_{index}")  # 틱마다 다른 스레드
    finished = await cancel_after_ticks(saver, config, index, durability)
    model = RecordingFakeModel()
    agent = make_agent(model, make_scope(), saver)  # 복구와 다음 질문이 같이 쓴다
    added = await repair_dangling_calls(agent, config)
    await drain(agent, NEXT_QUESTION, config)

    history = await thread_history(saver, config)
    latest = await saver.aget_tuple(config)
    assert latest is not None
    chain = ancestry(history, latest.config["configurable"]["checkpoint_id"])
    first_turn = [cid for cid, saved in history.items() if saved.metadata.get("turn") == FIRST_TURN]
    last_first = max(first_turn, default=None)
    seen = repair_input(history, chain)
    after = checkpoint_messages(latest)
    before = checkpoint_messages(history[seen]) if seen else []
    problems = [p for messages in [*model.inputs, after] for p in unpaired(messages)]
    ids = call_ids(after)
    if len(ids) != len(set(ids)):
        problems.append(f"duplicate ids {ids}")
    if identity(after[: len(before)]) != identity(before):
        problems.append("prefix changed")
    pending = message_kinds(history[last_first]) if last_first else frozenset()
    return TickOutcome(finished, pending, added, tuple(problems))


@pytest.mark.parametrize(
    ("kind", "durability"),
    [("memory", "async"), ("sqlite", "async"), ("sqlite", "sync")],
    ids=["memory", "sqlite_async", "sqlite_sync"],
)
async def test_repair_pairs_calls_after_cancel_at_every_tick(
    kind: str, durability: Durability, tmp_path: Path
) -> None:
    """0틱부터 턴이 취소 전에 끝나는 틱까지, 매 틱 취소하고 곧바로 복구한 스레드가 짝을 이룬다.

    취소된 턴의 미확정 쓰기에 호출 응답만 남은 경우와 도구 결과만 남은 경우가 모두 나와야 한다.
    """
    outcomes: list[TickOutcome] = []
    async with open_saver(kind, tmp_path) as saver, asyncio.timeout(TIMEOUT * 20):
        for index in range(TICK_CAP):
            outcomes.append(await cancel_repair_and_continue(saver, index, durability))
            if outcomes[-1].finished:
                break

    assert outcomes[-1].finished, f"{TICK_CAP}틱 안에 턴이 끝나지 않았다"
    assert {"AIMessage", "ToolMessage"} <= set().union(*(o.pending for o in outcomes))
    assert any(o.added for o in outcomes)
    failed = [(index, o.problems) for index, o in enumerate(outcomes) if o.problems]
    assert failed == [], f"{len(failed)}/{len(outcomes)} ticks failed: {failed[:3]}"


# ---------------------------------------------------------------- visible_messages


def test_visible_messages_keeps_questions_and_answers_in_order() -> None:
    messages = [
        HumanMessage("질문"),
        tool_call_message(("c1", SUMMARY_TOOL, {"days": 7})),
        tool_result("c1", SUMMARY_TOOL),
        AIMessage("답"),
    ]

    assert visible_messages(messages) == [
        VisibleMessage(role="user", text="질문"),
        VisibleMessage(role="assistant", text="답"),
    ]


def test_visible_messages_drops_thinking_only_and_keeps_text_blocks() -> None:
    thinking = {"type": "thinking", "thinking": "속생각", "signature": "sig"}
    messages = [
        HumanMessage("질문"),
        AIMessage(content=[thinking]),
        AIMessage(
            content=[thinking, {"type": "tool_use", "id": "c1", "name": SUMMARY_TOOL, "input": {}}],
            tool_calls=[{"type": "tool_call", "id": "c1", "name": SUMMARY_TOOL, "args": {}}],
        ),
        tool_result("c1", SUMMARY_TOOL),
        AIMessage(content=[thinking, {"type": "text", "text": "최종 답"}]),
    ]

    assert visible_messages(messages) == [
        VisibleMessage(role="user", text="질문"),
        VisibleMessage(role="assistant", text="최종 답"),
    ]


def test_visible_message_is_frozen() -> None:
    message = VisibleMessage(role="user", text="질문")

    with pytest.raises(AttributeError):
        message.text = "바뀜"  # type: ignore[misc]
