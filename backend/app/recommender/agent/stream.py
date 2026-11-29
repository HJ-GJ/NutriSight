"""대화 그래프 `astream` 결과 → `ChatEvent` (대화 스펙 3.6 이벤트 변환).

`stream_mode=["messages", "updates"]`로 질문 하나를 돌리며 다음만 낸다.

- `messages`: `model` 노드의 `AIMessage`(조각 포함)에서 `text`가 비어 있지 않으면 `token`.
  `text`는 text 블록만 이으므로 thinking 조각·빈 text 조각·도구 입력 조각은 걸러진다.
  `tools` 노드에서 나온 메시지(도구 결과, 도구 안에서 부른 모델 조각)는 내지 않는다.
- `updates`: `model` 노드 `AIMessage.tool_calls` 각각 → `tool_start`, `tools` 노드 `ToolMessage` →
  `tool_end`, 저장이 성공한 결과의 `artifact.recommendation_id` → 바로 뒤에 `card_updated`.
  도구 결과는 `artifact`(`tools.ToolArtifact`)만 읽고 결과 본문은 읽지 않는다.

종료 이벤트(`done`·`error`)는 내지 않는다. 예외는 그대로 올라가며 분류는 턴 실행이 한다.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Mapping
from contextlib import aclosing
from typing import Any, cast

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import StreamMode

from app.recommender.agent.events import ChatEvent, card_updated, token, tool_end, tool_start

MODEL_NODE = "model"
TOOLS_NODE = "tools"
# LangGraph는 `list`일 때만 여러 모드로 보고 `(모드, 데이터)` 짝을 낸다(튜플은 안 된다).
STREAM_MODES: tuple[StreamMode, ...] = ("messages", "updates")
# 쓸 수 있는 `artifact`가 없는 도구 결과(인자 검증 실패 등)의 화면 요약. 그 결과 본문에는 모델
# 인자가 그대로 들어 있어 화면에 쓰지 않는다.
INVALID_TOOL_INPUT_SUMMARY = "도구 입력이 올바르지 않습니다"


def _token(part: tuple[Any, Mapping[str, Any]]) -> Iterator[ChatEvent]:
    message, metadata = part
    if metadata.get("langgraph_node") != MODEL_NODE or not isinstance(message, AIMessage):
        return
    text = message.text
    if text:
        yield token(str(text))


def _node_messages(update: object) -> list[Any]:
    """노드 갱신의 `messages`. 한 작업이 같은 채널에 여러 번 쓰면 갱신 목록으로 오므로 펼친다.

    갱신이 없거나 모양이 다르면 빈 목록이다.
    """
    if isinstance(update, list):
        return [message for item in update for message in _node_messages(item)]
    if not isinstance(update, Mapping):
        return []
    messages = update.get("messages")
    return messages if isinstance(messages, list) else []


def _usable_artifact(message: ToolMessage) -> Mapping[str, Any] | None:
    """`ToolArtifact` 모양으로 쓸 수 있는 `artifact`.

    요약이 비었거나 문자열이 아니거나 `ok`가 bool이 아니면 없는 것과 같다.
    """
    artifact = message.artifact
    if not isinstance(artifact, Mapping):
        return None
    summary = artifact.get("summary")
    if not (isinstance(summary, str) and summary and isinstance(artifact.get("ok"), bool)):
        return None
    return artifact


def _tool_result(message: ToolMessage) -> Iterator[ChatEvent]:
    """`tool_end`와, 저장이 성공했으면 바로 뒤의 `card_updated`.

    쓸 수 있는 `artifact`가 없으면(인자 검증 실패 등) `ok=false`와 고정 요약이다.
    `ok`는 `status == "success"`이고 `artifact["ok"]`가 참일 때다.
    """
    name = message.name or ""
    artifact = _usable_artifact(message)
    if artifact is None:
        yield tool_end(name, message.tool_call_id, ok=False, summary=INVALID_TOOL_INPUT_SUMMARY)
        return
    ok = message.status == "success" and artifact["ok"]
    yield tool_end(name, message.tool_call_id, ok=ok, summary=artifact["summary"])
    recommendation_id = artifact.get("recommendation_id")
    if ok and isinstance(recommendation_id, str) and recommendation_id:
        yield card_updated(recommendation_id)


def _updates(part: Mapping[str, Any]) -> Iterator[ChatEvent]:
    for node, update in part.items():
        for message in _node_messages(update):
            if node == MODEL_NODE and isinstance(message, AIMessage):
                for call in message.tool_calls:
                    yield tool_start(call["name"], call["id"] or "")
            elif node == TOOLS_NODE and isinstance(message, ToolMessage):
                yield from _tool_result(message)


async def chat_events(
    agent: CompiledStateGraph[Any, Any, Any, Any], thread_id: str, question: str
) -> AsyncIterator[ChatEvent]:
    """`thread_id` 스레드에 질문을 넣어 그래프를 돌리고 화면 이벤트를 차례로 낸다.

    도구 호출 앞 text도 `token`으로 내며, `tool_start`가 답변 덩어리를 나누는 경계다(덩어리
    하나 = 이번 턴 `model` 노드 `AIMessage` 하나의 text, 대화 기록의 답변 하나).

    짝 없는 호출 복구는 호출 측이 먼저 한다. 호출 측은 이 생성기를 끝까지 소비하거나
    취소한다. 중간에 멈출 때는 `aclose()`를 부른다. 안쪽 `astream`을 `aclosing`으로 감싸 그
    자리에서 그래프를 정리하고 실행 중인 도구를 취소한다(GC 시점의 정리에 기대지 않는다).
    """
    config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    # 선언 타입은 `AsyncIterator`지만 실제로는 `aclose`가 있는 비동기 생성기다.
    stream = cast(
        AsyncGenerator[Any, None],
        agent.astream(
            {"messages": [HumanMessage(question)]}, config, stream_mode=list(STREAM_MODES)
        ),
    )
    async with aclosing(stream):
        async for chunk in stream:
            # 모드를 여럿 주면 `(모드, 데이터)` 짝으로 온다.
            mode, part = cast(tuple[str, Any], chunk)
            events = _token(part) if mode == "messages" else _updates(part)
            for event in events:
                yield event
