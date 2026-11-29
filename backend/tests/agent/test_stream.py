"""그래프 스트림 → 대화 이벤트 변환 (대화 스펙 3.6 이벤트 변환, G2).

`chat_events`는 `token`·`tool_start`·`tool_end`·`card_updated`만 낸다. 종료 이벤트(`done`·`error`)는
턴 실행이 내므로 여기서는 생성자만 본다.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any, cast

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_core.tools import BaseTool, tool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.errors import GraphRecursionError
from langgraph.graph.state import CompiledStateGraph

from app.recommender.agent.events import (
    ERROR_MESSAGES,
    ChatEvent,
    ErrorCode,
    card_updated,
    done,
    error,
    token,
    tool_end,
    tool_start,
)
from app.recommender.agent.fake_model import FakeChatModel
from app.recommender.agent.graph import RECURSION_LIMIT, build_chat_agent
from app.recommender.agent.history import visible_messages
from app.recommender.agent.stream import INVALID_TOOL_INPUT_SUMMARY, chat_events
from app.services.fake_patient_data import ACTIVE_ID
from app.services.ports import StaleRecommendationError
from tests.agent.support import (
    DRAFT_TOOL,
    SEARCH_TOOL,
    SUMMARY_TOOL,
    THREAD_ID,
    Before,
    ScriptedModel,
    committed_messages,
    error_payload,
    make_agent,
    make_scope,
    memory_cards,
    thread_config,
    tool_call_message,
)
from tests.jobs.support import TIMEOUT

Agent = CompiledStateGraph[Any, Any, Any, Any]


class ChunkedModel(BaseChatModel):
    """응답마다 정해진 조각 목록을 스트림으로 낸다. 실제 Claude 조각 모양을 흉내 낼 때 쓴다."""

    responses: list[list[AIMessageChunk]]

    @property
    def _llm_type(self) -> str:
        return "chunked"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ChunkedModel:
        return self

    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        raise NotImplementedError("비동기 경로만 쓴다")

    async def _astream(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> AsyncIterator[ChatGenerationChunk]:
        answered = sum(isinstance(message, AIMessage) for message in messages)
        for chunk in self.responses[answered]:
            yield ChatGenerationChunk(message=chunk)


async def _collect(agent: Agent, question: str, thread_id: str = THREAD_ID) -> list[ChatEvent]:
    async with asyncio.timeout(TIMEOUT):
        return [event async for event in chat_events(agent, thread_id, question)]


async def _fake_events(question: str, **scope: Any) -> list[ChatEvent]:
    return await _collect(make_agent(FakeChatModel(), make_scope(**scope)), question)


def _names(events: Sequence[ChatEvent]) -> list[str]:
    """이벤트 이름 순서. 이어진 `token`은 하나로 줄인다."""
    names: list[str] = []
    for event in events:
        if not (event.name == "token" and names and names[-1] == "token"):
            names.append(event.name)
    return names


def _of(events: Sequence[ChatEvent], name: str) -> list[ChatEvent]:
    return [event for event in events if event.name == name]


def _token_text(events: Sequence[ChatEvent]) -> str:
    return "".join(str(event.data["text"]) for event in _of(events, "token"))


def _token_blocks(events: Sequence[ChatEvent]) -> list[str]:
    """`tool_start`를 경계로 나눈 답변 덩어리(이어진 `token`의 연결). 빈 덩어리는 뺀다."""
    blocks: list[str] = [""]
    for event in events:
        if event.name == "tool_start":
            blocks.append("")
        elif event.name == "token":
            blocks[-1] += str(event.data["text"])
    return [block for block in blocks if block]


def _saver(agent: Agent) -> BaseCheckpointSaver[Any]:
    assert isinstance(agent.checkpointer, BaseCheckpointSaver)
    return agent.checkpointer


async def _turn_messages(agent: Agent, thread_id: str = THREAD_ID) -> list[BaseMessage]:
    """확정된 체크포인트에서 마지막 질문부터 끝까지의 메시지."""
    messages = await committed_messages(_saver(agent), thread_config(thread_id))
    start = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
    return messages[start:]


async def _assert_tokens_match_turn(agent: Agent, events: Sequence[ChatEvent]) -> None:
    """덩어리가 이번 턴 AI text(비어 있지 않은 것)·화면 답변과 순서대로 하나씩 맞는다.

    덩어리를 이으면 token 연결이므로 token 연결 = 이번 턴 AI text 연결도 함께 성립한다.
    """
    turn = await _turn_messages(agent)
    texts = [m.text for m in turn if isinstance(m, AIMessage) and m.text]
    assert _token_blocks(events) == texts
    assert [m.text for m in visible_messages(turn) if m.role == "assistant"] == texts


PAIR = ["tool_start", "tool_end"]


# ---- 이벤트 생성자 -------------------------------------------------------------------------


def test_event_constructors_build_spec_payloads() -> None:
    assert token("안녕") == ChatEvent("token", {"text": "안녕"})
    assert tool_start(SUMMARY_TOOL, "c1") == ChatEvent(
        "tool_start", {"tool": SUMMARY_TOOL, "call_id": "c1"}
    )
    assert tool_end(DRAFT_TOOL, "c2", ok=False, summary="실패") == ChatEvent(
        "tool_end", {"tool": DRAFT_TOOL, "call_id": "c2", "ok": False, "summary": "실패"}
    )
    assert card_updated("rec_1") == ChatEvent("card_updated", {"recommendation_id": "rec_1"})
    assert done("thr_1") == ChatEvent("done", {"thread_id": "thr_1"})


def test_error_codes_are_spec_values() -> None:
    assert {code.value for code in ErrorCode} == {
        "timeout",
        "tool_limit",
        "model_error",
        "internal_error",
    }


@pytest.mark.parametrize("code", list(ErrorCode))
def test_error_event_has_fixed_korean_message(code: ErrorCode) -> None:
    event = error(code)

    assert event == ChatEvent("error", error_payload(code))
    assert any("가" <= char <= "힣" for char in ERROR_MESSAGES[code])


def test_error_messages_differ_by_code() -> None:
    assert len(set(ERROR_MESSAGES.values())) == len(ErrorCode)


def test_event_data_is_read_only_copy() -> None:
    source: dict[str, object] = {"text": "a"}
    event = ChatEvent("token", source)
    source["text"] = "b"

    assert event.data["text"] == "a"
    with pytest.raises(TypeError):
        event.data["text"] = "c"  # type: ignore[index]


@pytest.mark.parametrize(
    "event",
    [
        token("섭취가 줄었습니다"),
        tool_start(SUMMARY_TOOL, "c1"),
        tool_end(DRAFT_TOOL, "c2", ok=False, summary="실패"),
        card_updated("rec_1"),
        done("thr_1"),
        error(ErrorCode.TIMEOUT),
    ],
    ids=lambda event: event.name,
)
def test_event_to_json_round_trips_data(event: ChatEvent) -> None:
    text = event.to_json()

    assert json.loads(text) == dict(event.data)


def test_event_to_json_keeps_korean() -> None:
    assert token("한글").to_json() == '{"text": "한글"}'


# ---- 질문 유형별 순서 (G2에서 마지막 done을 뺀 것) -----------------------------------------


async def test_general_question_events() -> None:
    events = await _fake_events("최근 섭취는 어떤가요")

    assert _names(events) == [*PAIR, "token"]
    assert [e.data["tool"] for e in events[:2]] == [SUMMARY_TOOL] * 2


async def test_evidence_question_events() -> None:
    events = await _fake_events("가이드라인 근거를 알려 주세요")

    assert _names(events) == [*PAIR, "token"]
    assert [e.data["tool"] for e in events[:2]] == [SEARCH_TOOL] * 2
    assert events[1].data["ok"] is True


async def test_edit_success_events() -> None:
    cards = memory_cards()

    events = await _fake_events("카드 수정해 주세요", cards=cards)

    assert _names(events) == [*PAIR, *PAIR, "card_updated", "token"]
    assert [e.data["tool"] for e in events[:4]] == [SUMMARY_TOOL] * 2 + [DRAFT_TOOL] * 2
    draft_end = events[3]
    assert draft_end.data["ok"] is True
    assert draft_end.data["summary"] == "추천 카드를 수정했습니다(항목 3개)"
    assert events[4] == card_updated(ACTIVE_ID)
    assert len(cards.saves) == 1


async def test_edit_rejected_as_card_changed_events() -> None:
    cards = memory_cards(save_error=StaleRecommendationError("다른 수정이 먼저"))

    events = await _fake_events("카드 수정해 주세요", cards=cards)

    assert _names(events) == [*PAIR, *PAIR, "token"]
    draft_end = events[3]
    assert draft_end.data["tool"] == DRAFT_TOOL
    assert draft_end.data["ok"] is False
    assert draft_end.data["summary"]
    assert not _of(events, "card_updated")


async def test_no_card_events() -> None:
    events = await _fake_events("카드 수정해 주세요", cards=memory_cards(()))

    assert _names(events) == [*PAIR, "token"]
    assert events[0].data["tool"] == SUMMARY_TOOL
    assert not _of(events, "card_updated")


@pytest.mark.parametrize(
    "question", ["최근 섭취는 어떤가요", "근거 알려 주세요", "카드 수정", "카드 추가"]
)
async def test_stream_has_no_terminal_events(question: str) -> None:
    events = await _fake_events(question)

    assert not _of(events, "done")
    assert not _of(events, "error")


# ---- 순서 규칙 ---------------------------------------------------------------------------


async def test_tool_end_follows_matching_start_and_card_updated_follows_its_end() -> None:
    events = await _fake_events("카드 수정")

    starts = {e.data["call_id"]: i for i, e in enumerate(events) if e.name == "tool_start"}
    ends = {e.data["call_id"]: i for i, e in enumerate(events) if e.name == "tool_end"}
    assert starts.keys() == ends.keys()
    assert len(starts) == 2
    assert all(str(call_id).startswith("fake_call_") for call_id in starts)
    assert all(starts[call_id] < ends[call_id] for call_id in starts)
    (updated,) = [i for i, e in enumerate(events) if e.name == "card_updated"]
    previous = events[updated - 1]
    assert previous.name == "tool_end"
    assert previous.data["tool"] == DRAFT_TOOL and previous.data["ok"] is True


async def test_parallel_calls_each_end_after_their_start() -> None:
    model = ScriptedModel(
        script=[
            (
                None,
                tool_call_message(
                    ("a", SUMMARY_TOOL, {"days": 7}), ("b", SEARCH_TOOL, {"query": "단백질"})
                ),
            ),
            (None, AIMessage("끝")),
        ]
    )

    events = await _collect(make_agent(model), "질문")

    assert [e.name for e in events[:2]] == ["tool_start"] * 2
    assert [e.data["call_id"] for e in events[:2]] == ["a", "b"]
    assert sorted(str(e.data["call_id"]) for e in _of(events, "tool_end")) == ["a", "b"]
    assert all(e.data["ok"] is True for e in _of(events, "tool_end"))


# ---- 인자 검증 실패 ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "args"),
    [
        (SEARCH_TOOL, {"query": "가" * 201}),
        (DRAFT_TOOL, {"items": []}),
        (SUMMARY_TOOL, {"days": 99}),
    ],
    ids=["query_too_long", "empty_items", "days_out_of_range"],
)
async def test_invalid_tool_input_gives_fixed_summary(name: str, args: dict[str, Any]) -> None:
    model = ScriptedModel(
        script=[(None, tool_call_message(("bad", name, args))), (None, AIMessage("끝"))]
    )
    agent = make_agent(model)

    events = await _collect(agent, "질문")

    assert _names(events) == [*PAIR, "token"]
    assert events[1] == tool_end(name, "bad", ok=False, summary=INVALID_TOOL_INPUT_SUMMARY)
    assert not _of(events, "card_updated")
    # 모델 인자가 그대로 든 오류 본문은 체크포인트에만 있고 화면 요약으로 나가지 않는다.
    messages = await committed_messages(_saver(agent), thread_config())
    (result,) = [m for m in messages if isinstance(m, ToolMessage)]
    assert result.status == "error" and result.artifact is None


def test_invalid_tool_input_summary_is_spec_sentence() -> None:
    assert INVALID_TOOL_INPUT_SUMMARY == "도구 입력이 올바르지 않습니다"


async def test_tool_message_without_artifact_is_not_ok() -> None:
    """`artifact`가 없으면 성공 상태여도 `ok=false`와 고정 요약이다(스펙 3.6)."""

    @tool
    async def plain() -> str:
        """본문만 돌려주는 도구."""
        return '{"ok": true}'

    events = await _collect(_agent_with(plain, "plain"), "질문")

    assert events[1] == tool_end("plain", "p", ok=False, summary=INVALID_TOOL_INPUT_SUMMARY)


@pytest.mark.parametrize(
    ("content", "artifact_ok"),
    [("완료", True), ('{"ok": false}', True), ('{"ok": true}', False)],
    ids=["non_json_body", "body_says_fail", "body_says_ok"],
)
async def test_artifact_ok_decides_regardless_of_body(content: str, artifact_ok: bool) -> None:
    """`ok`는 결과 본문이 아니라 `artifact["ok"]`로 정한다."""

    @tool(response_format="content_and_artifact")
    async def texty() -> tuple[str, dict[str, object]]:
        """본문과 artifact를 돌려주는 도구."""
        return content, {"summary": "요약", "ok": artifact_ok}

    events = await _collect(_agent_with(texty, "texty"), "질문")

    assert events[1] == tool_end("texty", "p", ok=artifact_ok, summary="요약")


async def test_recommendation_id_on_failed_result_gives_no_card_update() -> None:
    @tool(response_format="content_and_artifact")
    async def odd() -> tuple[str, dict[str, object]]:
        """실패 결과에 카드 ID가 붙은 도구."""
        return "{}", {"summary": "실패", "ok": False, "recommendation_id": "rec_x"}

    events = await _collect(_agent_with(odd, "odd"), "질문")

    assert events[1] == tool_end("odd", "p", ok=False, summary="실패")
    assert not _of(events, "card_updated")


def _agent_with(extra: BaseTool, name: str) -> Agent:
    model = ScriptedModel(
        script=[(None, tool_call_message(("p", name, {}))), (None, AIMessage("끝"))]
    )
    return build_chat_agent(model, [extra], InMemorySaver())


# ---- token 조각 -------------------------------------------------------------------------


def _claude_like_answer() -> list[AIMessageChunk]:
    """thinking·text 블록이 섞인 langchain-anthropic 스트림 조각 (thinking 사용 시 모양)."""
    return [
        AIMessageChunk(content=""),  # message_start
        AIMessageChunk(content=[{"type": "thinking", "thinking": "", "index": 0}]),
        AIMessageChunk(content=[{"type": "thinking", "thinking": "생각 중", "index": 0}]),
        AIMessageChunk(
            content=[{"type": "thinking", "thinking": "", "signature": "sig", "index": 0}]
        ),
        AIMessageChunk(content=[{"type": "text", "text": "", "index": 1}]),
        AIMessageChunk(content=[{"type": "text", "text": "섭취가 ", "index": 1}]),
        AIMessageChunk(content=[{"type": "text", "text": "줄었습니다.", "index": 1}]),
        AIMessageChunk(content=""),  # message_delta
    ]


async def test_thinking_and_empty_text_chunks_are_not_tokens() -> None:
    model = ChunkedModel(responses=[_claude_like_answer()])
    agent = make_agent(model)

    events = await _collect(agent, "질문")

    assert [e.data["text"] for e in events] == ["섭취가 ", "줄었습니다."]
    assert _token_text(events) == "섭취가 줄었습니다."
    await _assert_tokens_match_turn(agent, events)


def _claude_like_tool_call(*before: str) -> list[AIMessageChunk]:
    """thinking → (text 조각 `before`) → tool_use 조각 순서의 langchain-anthropic 도구 호출 응답."""
    text = [AIMessageChunk(content=[{"type": "text", "text": part, "index": 1}]) for part in before]
    return [
        AIMessageChunk(content=[{"type": "thinking", "thinking": "조회", "index": 0}]),
        *text,
        AIMessageChunk(
            content=[{"type": "tool_use", "id": "toolu_1", "name": SUMMARY_TOOL, "index": 2}],
            tool_call_chunks=[
                {
                    "type": "tool_call_chunk",
                    "id": "toolu_1",
                    "name": SUMMARY_TOOL,
                    "args": "",
                    "index": 2,
                }
            ],
        ),
        AIMessageChunk(
            content=[{"type": "input_json_delta", "partial_json": '{"days": 7}', "index": 2}],
            tool_call_chunks=[
                {
                    "type": "tool_call_chunk",
                    "id": None,
                    "name": None,
                    "args": '{"days": 7}',
                    "index": 2,
                }
            ],
        ),
    ]


async def test_claude_like_tool_call_response_has_no_token() -> None:
    model = ChunkedModel(responses=[_claude_like_tool_call(), _claude_like_answer()])
    agent = make_agent(model)

    events = await _collect(agent, "질문")

    assert _names(events) == [*PAIR, "token"]
    assert events[0] == tool_start(SUMMARY_TOOL, "toolu_1")
    assert events[1].data["ok"] is True
    await _assert_tokens_match_turn(agent, events)


async def test_text_before_tool_call_is_a_separate_answer_block() -> None:
    """도구 호출 앞 text도 `token`으로 나가고, `tool_start`가 답변 덩어리를 나눈다."""
    responses = [_claude_like_tool_call("조회", "하겠습니다."), _claude_like_answer()]
    agent = make_agent(ChunkedModel(responses=responses))

    events = await _collect(agent, "질문")

    assert _names(events) == ["token", *PAIR, "token"]
    assert [e.data["text"] for e in events[:2]] == ["조회", "하겠습니다."]
    assert events[2] == tool_start(SUMMARY_TOOL, "toolu_1")
    assert _token_blocks(events) == ["조회하겠습니다.", "섭취가 줄었습니다."]
    await _assert_tokens_match_turn(agent, events)


async def test_tools_node_messages_are_not_tokens() -> None:
    """도구 안에서 부른 모델의 조각도 `tools` 노드라 `token`이 되지 않는다."""
    inner = ChunkedModel(responses=[[AIMessageChunk(content="안쪽 모델 조각")]])

    @tool(response_format="content_and_artifact")
    async def nested() -> tuple[str, dict[str, object]]:
        """안쪽 모델을 스트림으로 부르는 도구."""
        parts = [chunk.text async for chunk in inner.astream("x")]
        return "".join(parts), {"summary": "안쪽 호출", "ok": True}

    events = await _collect(_agent_with(nested, "nested"), "질문")

    assert [e.data["text"] for e in _of(events, "token")] == ["끝"]
    assert "안쪽" not in _token_text(events)


async def test_fake_model_tool_results_are_not_tokens() -> None:
    events = await _fake_events("카드 수정")

    assert "period_start" not in _token_text(events)
    assert '"ok"' not in _token_text(events)


@pytest.mark.parametrize(
    "question", ["최근 섭취는 어떤가요", "근거 알려 주세요", "카드 수정", "가" * 250 + " 근거"]
)
async def test_tokens_join_to_turn_answers(question: str) -> None:
    agent = make_agent(FakeChatModel())

    events = await _collect(agent, question)

    assert len(_of(events, "token")) >= 2
    assert all(event.data["text"] for event in _of(events, "token"))
    await _assert_tokens_match_turn(agent, events)


async def test_tokens_of_second_turn_are_only_its_answers() -> None:
    agent = make_agent(FakeChatModel())
    await _collect(agent, "최근 섭취는 어떤가요")

    events = await _collect(agent, "근거 알려 주세요")

    assert _names(events) == [*PAIR, "token"]
    await _assert_tokens_match_turn(agent, events)


async def test_non_streaming_answer_becomes_one_token() -> None:
    model = ScriptedModel(script=[(None, AIMessage("한 번에 온 답"))])

    events = await _collect(make_agent(model), "질문")

    assert events == [token("한 번에 온 답")]


# ---- 스레드 --------------------------------------------------------------------------------


async def test_events_run_on_given_thread() -> None:
    agent = make_agent(FakeChatModel())

    await _collect(agent, "최근 섭취는 어떤가요", thread_id="thr_other")

    assert await committed_messages(_saver(agent), thread_config()) == []
    other = await committed_messages(_saver(agent), thread_config("thr_other"))
    assert other[0].text == "최근 섭취는 어떤가요"


async def test_step_limit_error_propagates_after_partial_events() -> None:
    """상한을 넘으면 낸 이벤트 뒤에 `GraphRecursionError`가 그대로 올라간다(분류는 턴 실행)."""
    looping: list[tuple[Before | None, AIMessage]] = [
        (None, tool_call_message((f"c{index}", SUMMARY_TOOL, {"days": 7})))
        for index in range(RECURSION_LIMIT)
    ]
    received: list[ChatEvent] = []

    with pytest.raises(GraphRecursionError, match=f"Recursion limit of {RECURSION_LIMIT} "):
        async with asyncio.timeout(TIMEOUT):
            async for event in chat_events(
                make_agent(ScriptedModel(script=looping)), THREAD_ID, "q"
            ):
                received.append(event)

    assert _names(received) == PAIR * (RECURSION_LIMIT // 2)


class _StubAgent:
    """`astream`이 정해진 `(모드, 데이터)`를 내는 그래프 대역."""

    def __init__(self, parts: list[tuple[str, Any]]) -> None:
        self._parts = parts

    async def astream(self, *args: Any, **kwargs: Any) -> AsyncIterator[tuple[str, Any]]:
        for part in self._parts:
            yield part


async def _stub_events(*parts: tuple[str, Any]) -> list[ChatEvent]:
    """`parts`를 내는 그래프 대역으로 `chat_events`를 끝까지 읽는다."""
    return await _collect(cast(Agent, _StubAgent(list(parts))), "질문")


async def test_node_updates_without_messages_are_ignored() -> None:
    """갱신 없는 노드(`None`)나 `messages`가 없는 갱신은 이벤트가 되지 않는다."""
    events = await _stub_events(
        ("updates", {"SomeMiddleware.before_model": None}),
        ("updates", {"model": {"jump_to": None}}),
        ("updates", {"model": {"messages": [tool_call_message(("c", SUMMARY_TOOL, {}))]}}),
    )

    assert events == [tool_start(SUMMARY_TOOL, "c")]


def _tool_update(*messages: ToolMessage) -> tuple[str, Any]:
    return ("updates", {"tools": {"messages": list(messages)}})


def _result_message(
    status: str = "success", artifact: object = None, content: str = "{}"
) -> ToolMessage:
    return ToolMessage(content, tool_call_id="c", name=DRAFT_TOOL, status=status, artifact=artifact)


async def test_error_status_with_artifact_is_not_ok() -> None:
    """`status == "error"`이면 artifact·본문과 무관하게 `ok=false`다."""
    artifact = {"summary": "요약", "ok": True, "recommendation_id": "rec_x"}

    events = await _stub_events(_tool_update(_result_message("error", artifact)))

    assert events == [tool_end(DRAFT_TOOL, "c", ok=False, summary="요약")]


@pytest.mark.parametrize(
    "changes",
    [{"summary": ""}, {"summary": 3}, {"summary": None}, {"ok": None}, {"ok": "true"}],
    ids=["empty_summary", "summary_not_string", "no_summary", "no_ok", "ok_not_bool"],
)
async def test_unusable_artifact_is_treated_as_missing(changes: dict[str, object]) -> None:
    """요약이 비었거나 문자열이 아니거나, `ok`가 bool이 아니면 artifact가 없는 것과 같다.

    `ok=false`, 고정 문장이고 `card_updated`를 내지 않는다. 값이 `None`인 키는 뺀다.
    """
    full: dict[str, object] = {"summary": "요약", "ok": True, "recommendation_id": "rec_x"}
    artifact = {k: v for k, v in {**full, **changes}.items() if v is not None}

    events = await _stub_events(_tool_update(_result_message(artifact=artifact)))

    assert events == [tool_end(DRAFT_TOOL, "c", ok=False, summary=INVALID_TOOL_INPUT_SUMMARY)]


async def test_empty_recommendation_id_gives_no_card_update() -> None:
    artifact = {"summary": "수정함", "ok": True, "recommendation_id": ""}

    events = await _stub_events(_tool_update(_result_message(artifact=artifact)))

    assert events == [tool_end(DRAFT_TOOL, "c", ok=True, summary="수정함")]


async def test_list_node_updates_are_flattened() -> None:
    """한 작업이 같은 채널에 두 번 쓰면 노드 값이 갱신 목록으로 온다. 모두 펼쳐 처리한다."""
    first = ToolMessage(
        "{}", tool_call_id="a", name=SUMMARY_TOOL, artifact={"summary": "요약", "ok": True}
    )
    second = ToolMessage(
        "{}",
        tool_call_id="b",
        name=DRAFT_TOOL,
        artifact={"summary": "수정함", "ok": True, "recommendation_id": "rec_1"},
    )

    events = await _stub_events(
        (
            "updates",
            {
                "model": [
                    {"messages": [tool_call_message(("a", SUMMARY_TOOL, {}))]},
                    {"messages": [tool_call_message(("b", DRAFT_TOOL, {}))]},
                ]
            },
        ),
        ("updates", {"tools": [{"messages": [first]}, None, {"messages": [second]}]}),
    )

    assert events == [
        tool_start(SUMMARY_TOOL, "a"),
        tool_start(DRAFT_TOOL, "b"),
        tool_end(SUMMARY_TOOL, "a", ok=True, summary="요약"),
        tool_end(DRAFT_TOOL, "b", ok=True, summary="수정함"),
        card_updated("rec_1"),
    ]


async def test_closing_events_early_cancels_running_tool() -> None:
    """소비자가 중간에 `aclose`하면 그 자리에서 그래프가 정리되어 실행 중인 도구가 취소된다."""
    started = asyncio.Event()
    cancelled: list[bool] = []

    @tool
    async def hang() -> str:
        """끝나지 않는 도구."""
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return ""

    @tool
    async def quick() -> str:
        """`hang`이 시작된 뒤 끝나는 도구."""
        await started.wait()
        return "{}"

    model = ScriptedModel(
        script=[
            (None, tool_call_message(("h", "hang", {}), ("q", "quick", {}))),
            (None, AIMessage("끝")),
        ]
    )
    events = chat_events(build_chat_agent(model, [hang, quick], InMemorySaver()), THREAD_ID, "q")

    async with asyncio.timeout(TIMEOUT):
        async for event in events:
            if event.name == "tool_end":
                break
        assert started.is_set() and not cancelled
        await events.aclose()

    # 늦은 GC 정리에 기대지 않는다: `aclose`가 돌아온 시점에 이미 취소돼 있어야 한다.
    assert cancelled == [True]


async def test_tool_artifacts_round_trip_through_sqlite_checkpoint(tmp_path: Path) -> None:
    """artifact(`summary`·`ok`·`recommendation_id`)가 앱 체크포인터에 그대로 저장·복원된다."""
    path = str(tmp_path / "checkpoints.db")
    async with AsyncSqliteSaver.from_conn_string(path) as saver:
        await _collect(make_agent(FakeChatModel(), checkpointer=saver), "카드 수정")
    async with AsyncSqliteSaver.from_conn_string(path) as saver:
        messages = await committed_messages(saver, thread_config())

    artifacts = [m.artifact for m in messages if isinstance(m, ToolMessage)]
    assert [set(a) for a in artifacts] == [
        {"summary", "ok"},
        {"summary", "ok", "recommendation_id"},
    ]
    assert [a["ok"] for a in artifacts] == [True, True]
    assert artifacts[1]["recommendation_id"] == ACTIVE_ID
