"""짝 없는 도구 호출 복구와 화면용 메시지 추출 (대화 스펙 3.6 복구, `MessageOut`).

복구는 확정된 체크포인트 값(`checkpointer.aget_tuple`의 `channel_values`)만 보고 판정한다.
`aget_state`는 취소로 끝나지 못한 단계의 쓰기(pending writes)까지 합쳐 보여 주지만,
`aupdate_state`와 새 질문 입력은 확정 값 위에서 시작해 그 쓰기를 버린다. 두 쪽이 같은 값을 보게
해야 덧붙인 결과가 호출과 짝을 이룬다.

복구는 판정에 쓴 체크포인트에서 갈라진 체크포인트를 언제나 하나 쓴다. 취소된 턴의 체크포인트
쓰기는 `AsyncSqliteSaver`에서 취소가 끝난 뒤에도 늦게 반영될 수 있다(langgraph가 그래프 종료
정리를 별도 태스크로 남긴다). 그 체크포인트는 취소 전에 만들어져 ID(uuid6, 시각순)가 복구
체크포인트보다 작으므로 최신이 될 수 없다. 그래서 다음 턴은 언제나 복구가 판정한 값 위에서
시작하고, 늦은 쓰기는 조상이 아닌 곁가지로 남는다. 이때 버려지는 것은 이미 취소된 턴의 늦은
결과뿐이다.

- 덧붙일 결과가 있으면 읽은 체크포인트 위에 `tools` 노드 이름으로 덧붙인다
  (`aupdate_state(saved.config, ..., as_node="tools")`).
- 덧붙일 것이 없으면 읽은 체크포인트를 그대로 복제한다(`as_node="__copy__"`). 값과 다음 단계가
  같고 ID만 새롭다. 빈 메시지를 `tools`로 쓰면 정상 종료 스레드의 다음 단계가 `model`로 바뀐다.

전제: 그래프의 `messages` 채널은 `BinaryOperatorAggregate`라 `channel_values`에 전체 목록이
있다(테스트로 고정).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple
from langgraph.graph.state import CompiledStateGraph

INTERRUPTED_RESULT = "중단되어 결과가 없습니다"

Role = Literal["user", "assistant"]


@dataclass(frozen=True)
class VisibleMessage:
    """화면에 보이는 질문(`user`) 또는 답변(`assistant`) 하나."""

    role: Role
    text: str


def checkpoint_messages(saved: CheckpointTuple) -> list[BaseMessage]:
    """체크포인트에 확정된 메시지. 확정되지 않은 쓰기(pending writes)는 넣지 않는다."""
    return list(saved.checkpoint["channel_values"].get("messages", []))


def _missing_results(messages: Sequence[BaseMessage]) -> list[ToolMessage]:
    """마지막 도구 호출 응답 뒤가 도구 결과뿐이면, 결과 없는 호출의 중단 결과를 호출 순서대로."""
    end = len(messages)
    while end and isinstance(messages[end - 1], ToolMessage):
        end -= 1
    calling = messages[end - 1] if end else None
    if not isinstance(calling, AIMessage) or not calling.tool_calls:
        return []
    answered = {m.tool_call_id for m in messages[end:] if isinstance(m, ToolMessage)}
    missing: list[ToolMessage] = []
    for call in calling.tool_calls:
        call_id = call["id"] or ""  # 판정과 결과 ID에 같은 값을 쓴다
        if call_id not in answered:
            missing.append(
                ToolMessage(
                    INTERRUPTED_RESULT, status="error", tool_call_id=call_id, name=call["name"]
                )
            )
    return missing


async def repair_dangling_calls(
    agent: CompiledStateGraph[Any, Any, Any, Any], config: RunnableConfig
) -> int:
    """결과 없는 도구 호출마다 중단 결과를 `tools` 노드 이름으로 덧붙이고 덧붙인 수를 돌려준다.

    기존 메시지는 고치거나 지우지 않는다. 판정과 쓰기 방식(덧붙일 것이 없으면 복제, 늦게 반영되는
    쓰기)은 모듈 docstring을 따른다. 스레드가 없으면 아무것도 쓰지 않는다. 같은 스레드의 턴이 돌고
    있지 않을 때 부른다. 체크포인트를 쓰므로 메시지 조회 같은 읽기 경로에서는 부르지 않는다(실행
    중인 턴과 겹쳐 쓰게 된다).
    """
    checkpointer = agent.checkpointer
    if not isinstance(checkpointer, BaseCheckpointSaver):
        raise ValueError("체크포인터가 없는 그래프는 복구할 수 없습니다")
    saved = await checkpointer.aget_tuple(config)
    if saved is None:
        return 0
    missing = _missing_results(checkpoint_messages(saved))
    if missing:
        await agent.aupdate_state(saved.config, {"messages": missing}, as_node="tools")
    else:
        await agent.aupdate_state(saved.config, None, as_node="__copy__")
    return len(missing)


def visible_messages(messages: Sequence[BaseMessage]) -> list[VisibleMessage]:
    """체크포인트 순서대로 질문과 본문 있는 답변만. thinking·도구 호출·도구 결과는 뺀다."""
    visible: list[VisibleMessage] = []
    for message in messages:
        if not isinstance(message, HumanMessage | AIMessage):
            continue
        text = message.text
        if isinstance(message, HumanMessage):
            visible.append(VisibleMessage(role="user", text=text))
        elif text:
            visible.append(VisibleMessage(role="assistant", text=text))
    return visible
