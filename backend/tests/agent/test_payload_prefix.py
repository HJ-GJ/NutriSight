"""실제 모델 경로의 요청 접두부 고정 (대화 스펙 G6, 계획 Story 9).

`AGENT_MODELS["real"]`의 `ChatAnthropic`을 모의 전송에 붙이고, 턴마다 도구·그래프를 새로 만들어
대화 턴과 같은 `stream_mode`로 돌린다. 체크포인터는 `tmp_path`의 `AsyncSqliteSaver`다.
모은 요청 본문에서 다음을 본다.

- 모든 요청의 `system`·`tools` 직렬화 바이트가 같다.
- 앞 요청의 `messages`가 뒤 요청 `messages`의 접두부다.
- 응답에서 받은 thinking 블록이 뒤 요청마다 같은 `thinking`·`signature`로 실린다.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver

from app.recommender.agent.history import INTERRUPTED_RESULT, repair_dangling_calls
from tests.agent.payloads import (
    MockAnthropic,
    Reply,
    body_text,
    json_bytes,
    mocked_real_model,
    reply_thinking,
    request_thinking,
    section_bytes,
    text_reply,
    tool_reply,
    unanswered_tool_uses,
)
from tests.agent.support import (
    DRAFT_TOOL,
    SUMMARY_TOOL,
    HangingCards,
    active_card,
    committed_messages,
    drain,
    items_args,
    make_agent,
    make_scope,
    memory_cards,
    open_saver,
    thread_config,
)
from tests.jobs.support import TIMEOUT

# system·tools 지문 (리뷰 Note 1). 값의 근거:
#   `fingerprint(body)` =
#       SHA-256(section_bytes(body, "system") + b"\n" + section_bytes(body, "tools"))
#   `section_bytes`는 요청 본문을 `json.loads`한 뒤 그 절을 키 정렬 없이
#   `json.dumps(..., ensure_ascii=False, separators=(",", ":"))`로 UTF-8 직렬화한 바이트다.
#   첫 요청(질문 하나, NS01·2026-11-26 scope) 본문에서 계산했다. 계산 당시의 입력은
#   graph.SYSTEM_PROMPT, tools._TOOL_SPECS(이름·설명·인자 모델·순서), card_schema.DraftItem과
#   langchain-anthropic 1.7.13 · langchain-core 1.8.5 · anthropic 2.14.0의 직렬화다.
SYSTEM_TOOLS_SHA256 = "733b896a9461d0ad706ab5c2cb227ed6711f26f57880fea3f82047eeb23cc231"
FINGERPRINT_CHANGED = (
    "요청의 system·tools가 바뀌었다. 기존 스레드의 thinking 접두부가 깨질 수 있다. "
    "`docs/specs/agent-chat.md`의 리셋 절차를 따르고 상수를 갱신한다"
)

FIRST_QUESTION = "최근 섭취는 어때?"
SECOND_QUESTION = "카드 제목을 고쳐 줘"
EDITED_TITLE = "식사 강화 10일"


def fingerprint(body: dict[str, Any]) -> str:
    return hashlib.sha256(
        section_bytes(body, "system") + b"\n" + section_bytes(body, "tools")
    ).hexdigest()


def edited_items() -> list[dict[str, Any]]:
    """NS01 active 카드의 첫 항목 제목만 바꾼 `draft_prescription` 인자."""
    first, *rest = active_card().items
    return items_args((replace(first, title=EDITED_TITLE), *rest))


async def run_question(model: Any, saver: BaseCheckpointSaver[Any], question: str) -> None:
    """도구·그래프를 새로 만들어 질문 하나를 대화 턴과 같은 모드로 끝까지 돌린다."""
    agent = make_agent(model, make_scope(), saver)
    async with asyncio.timeout(TIMEOUT):
        await drain(agent, question, thread_config())


def assert_prefix_kept(bodies: Sequence[dict[str, Any]], replies: Sequence[Reply]) -> None:
    """G6 세 조건을 모든 요청 본문에 대해 확인한다."""
    assert len(bodies) >= 2
    for key in ("system", "tools"):
        assert {section_bytes(body, key) for body in bodies} == {section_bytes(bodies[0], key)}
    for earlier, later in pairwise(bodies):
        prefix = later["messages"][: len(earlier["messages"])]
        assert json_bytes(prefix) == json_bytes(earlier["messages"])
    for index, reply in enumerate(replies[: len(bodies)]):
        received = reply_thinking([reply])
        assert received, "모의 응답마다 thinking 블록이 있어야 왕복을 볼 수 있다"
        for later in bodies[index + 1 :]:
            carried = request_thinking(later)
            assert all(block in carried for block in received)


@dataclass(frozen=True)
class TwoTurns:
    mock: MockAnthropic
    tool_messages: tuple[ToolMessage, ...]


# 1턴: 요약 조회 → 답변. 2턴: 요약 조회 → 카드 수정 → 답변.
TWO_TURN_REPLIES: tuple[Reply, ...] = (
    tool_reply("sig-1", ("toolu_1", SUMMARY_TOOL, {"days": 7})),
    text_reply("sig-2", "최근 섭취가 목표보다 낮습니다."),
    tool_reply("sig-3", ("toolu_2", SUMMARY_TOOL, {"days": 7})),
    tool_reply("sig-4", ("toolu_3", DRAFT_TOOL, {"items": edited_items()})),
    text_reply("sig-5", "카드 제목을 고쳤습니다."),
)


@pytest.fixture
async def two_turns(tmp_path: Path) -> TwoTurns:
    model, mock = mocked_real_model(TWO_TURN_REPLIES)
    async with open_saver("sqlite", tmp_path) as saver:
        await run_question(model, saver, FIRST_QUESTION)
        await run_question(model, saver, SECOND_QUESTION)
        messages = await committed_messages(saver, thread_config())
    tool_messages = tuple(m for m in messages if isinstance(m, ToolMessage))
    return TwoTurns(mock, tool_messages)


async def test_two_turns_with_tools_keep_system_tools_and_message_prefix(
    two_turns: TwoTurns,
) -> None:
    bodies = two_turns.mock.bodies

    assert len(bodies) == len(TWO_TURN_REPLIES)
    assert all(body["stream"] is True for body in bodies)
    assert_prefix_kept(two_turns.mock.bodies, TWO_TURN_REPLIES)


async def test_thinking_blocks_return_with_same_thinking_and_signature(
    two_turns: TwoTurns,
) -> None:
    last = two_turns.mock.bodies[-1]

    # 마지막 요청 앞의 응답 4개가 낸 thinking이 순서대로, 값 그대로 실린다.
    assert request_thinking(last) == reply_thinking(TWO_TURN_REPLIES[:-1])


async def test_tool_artifact_is_not_in_request_body(two_turns: TwoTurns) -> None:
    artifacts = [m.artifact for m in two_turns.tool_messages]
    assert len(artifacts) == 3
    assert any("recommendation_id" in artifact for artifact in artifacts)

    for body in two_turns.mock.bodies:
        text = body_text(body)
        for artifact in artifacts:
            assert artifact["summary"] not in text
        assert "recommendation_id" not in text


async def test_cancelled_tool_is_repaired_and_prefix_is_kept(tmp_path: Path) -> None:
    replies = (
        tool_reply("sig-1", ("toolu_1", SUMMARY_TOOL, {"days": 7})),
        tool_reply("sig-2", ("toolu_2", SUMMARY_TOOL, {"days": 7})),
        text_reply("sig-3", "다시 조회했습니다."),
    )
    model, mock = mocked_real_model(replies)
    cards = HangingCards(memory_cards())
    async with open_saver("sqlite", tmp_path) as saver:
        agent = make_agent(model, make_scope(cards=cards), saver)
        task = asyncio.create_task(drain(agent, FIRST_QUESTION, thread_config()))
        async with asyncio.timeout(TIMEOUT):
            await cards.started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            added = await repair_dangling_calls(agent, thread_config())
        await run_question(model, saver, SECOND_QUESTION)

    assert added == 1
    assert len(mock.bodies) == len(replies)
    assert_prefix_kept(mock.bodies, replies)
    assert all(unanswered_tool_uses(body) == [] for body in mock.bodies)
    assert INTERRUPTED_RESULT in body_text(mock.bodies[1])


async def test_reopened_checkpointer_keeps_prefix(tmp_path: Path) -> None:
    replies = TWO_TURN_REPLIES[:2] + (text_reply("sig-3", "다시 열어도 이어집니다."),)
    model, mock = mocked_real_model(replies)
    async with open_saver("sqlite", tmp_path) as saver:
        await run_question(model, saver, FIRST_QUESTION)
    async with open_saver("sqlite", tmp_path) as reopened:
        await run_question(model, reopened, SECOND_QUESTION)

    assert len(mock.bodies) == len(replies)
    assert_prefix_kept(mock.bodies, replies)


async def test_system_and_tools_fingerprint_is_pinned(two_turns: TwoTurns) -> None:
    first = two_turns.mock.bodies[0]

    assert fingerprint(first) == SYSTEM_TOOLS_SHA256, FINGERPRINT_CHANGED
