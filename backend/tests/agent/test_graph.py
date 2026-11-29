"""대화 그래프 조립과 모델 오류 경계 (대화 스펙 3.5, 계획 D10)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Sequence
from typing import Any, cast

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphRecursionError
from pydantic import Field

from app.recommender.agent.fake_model import FakeChatModel
from app.recommender.agent.graph import (
    CARD_SYSTEM_PROMPT,
    RECURSION_LIMIT,
    SYSTEM_PROMPT,
    ModelCallError,
    ModelErrorBoundary,
)
from app.recommender.agent.history import checkpoint_messages
from app.services.fake_patient_data import PATIENT_WITH_TIE
from tests.agent.support import (
    DRAFT_TOOL,
    SEARCH_TOOL,
    SUMMARY_TOOL,
    THREAD_ID,
    ScriptedModel,
    active_card,
    body,
    items_args,
    make_agent,
    make_scope,
    memory_cards,
    run_turn,
    thread_config,
    tool_call_message,
)
from tests.contracts.chat_cards import KEEP_ALL
from tests.jobs.support import TIMEOUT
from tests.storage.items import DOCTOR_ITEM


class SpyModel(BaseChatModel):
    """받은 메시지와 묶인 도구 이름을 기록하고 고정 답을 낸다."""

    seen: list[list[BaseMessage]] = Field(default_factory=list)
    bound: list[list[str]] = Field(default_factory=list)
    bind_kwargs: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "spy"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> SpyModel:
        self.bound.append([tool.name for tool in tools])
        self.bind_kwargs.append(kwargs)
        return self

    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        raise NotImplementedError("비동기 경로만 쓴다")

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kw: Any) -> ChatResult:
        self.seen.append(messages)
        return ChatResult(generations=[ChatGeneration(message=AIMessage("답"))])


class RaisingModel(FakeChatModel):
    """조각 `after`개를 낸 뒤 `error`를 던진다."""

    error: BaseException
    after: int = 0

    async def _astream(self, *args: Any, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        for _ in range(self.after):
            yield ChatGenerationChunk(message=AIMessageChunk("조각 "))
        raise self.error


class HangingModel(FakeChatModel):
    """조각 `after`개를 낸 뒤 `started`를 켜고 끝나지 않는다."""

    started: asyncio.Event
    after: int = 0

    async def _astream(self, *args: Any, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]:
        for _ in range(self.after):
            yield ChatGenerationChunk(message=AIMessageChunk("조각 "))
        self.started.set()
        await asyncio.Event().wait()


async def _expire_when(event: asyncio.Event, timeout: asyncio.Timeout) -> None:
    """`event`가 켜지면 `timeout`을 바로 만료시킨다(경과 시간에 기대지 않는다)."""
    await asyncio.wait_for(event.wait(), TIMEOUT)
    timeout.reschedule(asyncio.get_running_loop().time())


class BrokenSaver(InMemorySaver):
    """`method` 쓰기에서 `error`를 던진다."""

    def __init__(self, method: str, error: Exception) -> None:
        super().__init__()
        self._method = method
        self._error = error

    async def aput(self, *args: Any, **kwargs: Any) -> Any:
        if self._method == "aput":
            raise self._error
        return await super().aput(*args, **kwargs)

    async def aput_writes(self, *args: Any, **kwargs: Any) -> None:
        if self._method == "aput_writes":
            raise self._error
        await super().aput_writes(*args, **kwargs)


async def _stream(
    model: BaseChatModel, checkpointer: BaseCheckpointSaver[Any] | None = None
) -> list[tuple[str, Any]]:
    """앱과 같은 스트림 모드로 질문 하나를 끝까지 읽는다."""
    agent = make_agent(model, checkpointer=checkpointer)
    question = {"messages": [HumanMessage("최근 섭취는 어떤가요")]}
    async with asyncio.timeout(TIMEOUT):
        return [
            part
            async for part in agent.astream(
                question, thread_config(), stream_mode=["messages", "updates"]
            )
        ]


# ---- 프롬프트·조립 ----------------------------------------------------------------------


@pytest.mark.parametrize("prompt", [SYSTEM_PROMPT, CARD_SYSTEM_PROMPT], ids=["chat", "card"])
def test_system_prompt_has_no_patient_or_date(prompt: str) -> None:
    assert prompt.strip()
    assert "NS0" not in prompt
    assert "202" not in prompt
    assert re.search(r"\d{4}|\d+월|\{|\}", prompt) is None


@pytest.mark.parametrize(
    "phrase",
    [
        "요양병원",
        "처방 검토",
        "한국어",
        "도구로만",
        "requires_clinical_review",
        "단정하지 않는다",
        "초안",
        "확정은 의사가 화면에서",
        "조회 결과를 본 다음 응답에서 카드를 고친다",
    ],
)
def test_system_prompt_states_rule(phrase: str) -> None:
    assert phrase in SYSTEM_PROMPT


def test_recursion_limit() -> None:
    assert RECURSION_LIMIT == 20


async def test_model_gets_fixed_prompt_and_tools_for_any_patient() -> None:
    model = SpyModel()

    await run_turn(model, make_scope(), "질문")
    await run_turn(model, make_scope(patient_id=PATIENT_WITH_TIE), "질문")

    assert [messages[0] for messages in model.seen] == [SystemMessage(SYSTEM_PROMPT)] * 2
    assert [[m.text for m in messages[1:]] for messages in model.seen] == [["질문"]] * 2
    assert model.bound == [[SUMMARY_TOOL, SEARCH_TOOL, DRAFT_TOOL]] * 2
    assert all(not kwargs.get("tool_choice") for kwargs in model.bind_kwargs)


async def test_graph_has_no_structured_response() -> None:
    agent = make_agent(FakeChatModel())

    async with asyncio.timeout(TIMEOUT):
        state = await agent.ainvoke({"messages": [HumanMessage("질문")]}, thread_config())

    assert "structured_response" not in state


async def test_stream_passes_model_chunks_through_error_boundary() -> None:
    """미들웨어를 지나도 조각이 `messages` 모드로 나온다."""
    parts = await _stream(FakeChatModel())

    chunks = [
        part[0].text
        for mode, part in parts
        if mode == "messages"
        and isinstance(part[0], AIMessageChunk)
        and part[1]["langgraph_node"] == "model"
    ]
    finals = [
        message
        for mode, update in parts
        if mode == "updates"
        for message in update.get("model", {}).get("messages", [])
    ]
    assert len([text for text in chunks if text]) >= 2
    assert "".join(chunks) == finals[-1].text


# ---- 이어진 턴 --------------------------------------------------------------------------


def _call(call_id: str, name: str, **args: Any) -> tuple[None, AIMessage]:
    return None, tool_call_message((call_id, name, args))


async def test_second_turn_must_read_card_again_before_draft() -> None:
    """앞 턴에서 읽은 카드는 새 scope에 남지 않는다. 요약을 본 다음 응답의 초안만 저장된다."""
    items = items_args((DOCTOR_ITEM,))
    model = ScriptedModel(
        script=[
            _call("a", SUMMARY_TOOL, days=7),
            (None, AIMessage("첫 답")),
            _call("b", DRAFT_TOOL, items=items),
            _call("c", SUMMARY_TOOL, days=7),
            _call("d", DRAFT_TOOL, items=items),
            (None, AIMessage("둘째 답")),
        ]
    )
    cards = memory_cards((active_card(KEEP_ALL),))
    saver = InMemorySaver()

    await run_turn(model, make_scope(cards=cards), "첫 질문", saver)
    second = await run_turn(model, make_scope(cards=cards), "둘째 질문", saver)

    early, _, late = [m for m in second if isinstance(m, ToolMessage)]
    assert body(early)["reason"] == "card_not_read"
    assert body(late)["ok"] is True
    assert len(cards.saves) == 1
    stored = await cards.current()
    assert stored is not None and stored.items == (DOCTOR_ITEM,)


async def test_fake_model_edits_again_in_second_turn() -> None:
    cards = memory_cards()
    saver = InMemorySaver()

    for _ in range(2):
        messages = await run_turn(FakeChatModel(), make_scope(cards=cards), "카드 수정", saver)
        assert [body(m).get("ok") for m in messages if isinstance(m, ToolMessage)] == [None, True]

    saved = await saver.aget_tuple(thread_config())
    assert saved is not None
    all_messages = checkpoint_messages(saved)
    ids = [c["id"] for m in all_messages if isinstance(m, AIMessage) for c in m.tool_calls]
    assert len(ids) == len(set(ids)) == 4


# ---- 오류 경계 --------------------------------------------------------------------------


@pytest.mark.parametrize("after", [0, 2], ids=["before_first_chunk", "mid_stream"])
@pytest.mark.parametrize(
    "error_type",
    [RuntimeError, TimeoutError],
    ids=["runtime_error", "model_timeout"],  # 모델이 스스로 낸 시간 초과도 모델 오류다
)
async def test_model_error_is_wrapped_with_cause(after: int, error_type: type[Exception]) -> None:
    error = error_type("모델 실패")

    with pytest.raises(ModelCallError) as caught:
        await _stream(RaisingModel(error=error, after=after))

    assert caught.value.__cause__ is error
    assert "모델 실패" not in str(caught.value)


async def test_model_error_without_stream_is_wrapped() -> None:
    error = RuntimeError("모델 실패")

    async def fail() -> None:
        raise error

    with pytest.raises(ModelCallError) as caught:
        await run_turn(ScriptedModel(script=[(fail, AIMessage("답"))]), make_scope(), "질문")

    assert caught.value.__cause__ is error


async def test_boundary_passes_cancelled_error_from_model_call() -> None:
    error = asyncio.CancelledError()

    async def handler(request: Any) -> Any:
        raise error

    with pytest.raises(asyncio.CancelledError) as caught:
        await ModelErrorBoundary().awrap_model_call(cast(Any, None), handler)

    assert caught.value is error


async def test_boundary_passes_request_and_response_unchanged() -> None:
    request, response = object(), object()
    received: list[object] = []

    async def handler(given: Any) -> Any:
        received.append(given)
        return response

    assert await ModelErrorBoundary().awrap_model_call(cast(Any, request), handler) is response
    assert received == [request]


@pytest.mark.parametrize("after", [0, 2], ids=["before_first_chunk", "mid_stream"])
async def test_cancelling_turn_during_model_call_is_not_wrapped(after: int) -> None:
    model = HangingModel(started=asyncio.Event(), after=after)
    task = asyncio.create_task(_stream(model))
    await asyncio.wait_for(model.started.wait(), TIMEOUT)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, TIMEOUT)


async def test_turn_timeout_during_model_call_is_not_wrapped() -> None:
    model = HangingModel(started=asyncio.Event())

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(None) as turn:
            expiry = asyncio.create_task(_expire_when(model.started, turn))
            await _stream(model)
    await expiry


@pytest.mark.parametrize("method", ["aput", "aput_writes"])
async def test_checkpointer_write_error_is_not_wrapped(method: str) -> None:
    error = OSError("디스크 오류")

    with pytest.raises(OSError) as caught:
        await _stream(FakeChatModel(), BrokenSaver(method, error))

    assert caught.value is error


def _looping_agent(checkpointer: BaseCheckpointSaver[Any]) -> Any:
    """요약 도구를 끝없이 부르는 모델의 그래프."""
    looping = [_call(f"c{index}", SUMMARY_TOOL, days=7) for index in range(100)]
    return make_agent(ScriptedModel(script=looping), checkpointer=checkpointer)


async def test_graph_carries_recursion_limit_without_caller_config() -> None:
    """`recursion_limit`를 넘기지 않아도 LangGraph 기본값(설치본 10007)이 아니라 20에서 멈춘다."""
    saver = InMemorySaver()
    agent = _looping_agent(saver)
    config: RunnableConfig = {"configurable": {"thread_id": THREAD_ID}}

    async with asyncio.timeout(TIMEOUT):
        with pytest.raises(GraphRecursionError, match=f"Recursion limit of {RECURSION_LIMIT} "):
            await agent.ainvoke({"messages": [HumanMessage("질문")]}, config)
        # 호출 측 `thread_id`와 합쳐져 그 스레드에 기록이 남는다.
        state = await agent.aget_state(config)
    assert len(state.values["messages"]) == RECURSION_LIMIT // 2 * 2 + 1


async def test_caller_recursion_limit_overrides_graph_limit() -> None:
    agent = _looping_agent(InMemorySaver())
    config: RunnableConfig = {"configurable": {"thread_id": THREAD_ID}, "recursion_limit": 4}

    with pytest.raises(GraphRecursionError, match="Recursion limit of 4 "):
        async with asyncio.timeout(TIMEOUT):
            await agent.ainvoke({"messages": [HumanMessage("질문")]}, config)


async def test_limited_graph_supports_state_update_and_stream() -> None:
    agent = make_agent(FakeChatModel())
    config: RunnableConfig = {"configurable": {"thread_id": THREAD_ID}}

    async with asyncio.timeout(TIMEOUT):
        await agent.aupdate_state(config, {"messages": [HumanMessage("앞 질문")]})
        parts = [p async for p in agent.astream({"messages": [HumanMessage("질문")]}, config)]
        state = await agent.aget_state(config)

    assert parts
    texts = [m.text for m in state.values["messages"]]
    assert texts[:2] == ["앞 질문", "질문"]


async def test_recursion_limit_error_is_not_wrapped() -> None:
    looping = [_call(f"c{index}", SUMMARY_TOOL, days=7) for index in range(RECURSION_LIMIT)]

    with pytest.raises(GraphRecursionError):
        await run_turn(ScriptedModel(script=looping), make_scope(), "질문")
