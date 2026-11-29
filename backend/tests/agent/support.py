"""대화 도구 테스트가 함께 쓰는 scope·도구 호출 도우미.

기본 scope는 `FakePatientData`의 NS01(active 카드 `ACTIVE_ID`)이다. 도구는 그래프 없이 모델의
`tool_call` 모양으로 부르므로 결과가 `ToolMessage`(본문·`artifact`)로 온다.
`run_turn`은 실제 대화 그래프로 질문 하나를 돌린다.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph.state import CompiledStateGraph

from app.recommender.agent.events import ERROR_MESSAGES, ErrorCode
from app.recommender.agent.graph import RECURSION_LIMIT, build_chat_agent
from app.recommender.agent.history import checkpoint_messages
from app.recommender.agent.memory_cards import InMemoryChatCards
from app.recommender.agent.tools import ChatCards, PatientScope, build_patient_tools
from app.recommender.fake_guideline import FakeGuidelineSearch
from app.recommender.guideline_types import GuidelineSearch
from app.services.fake_patient_data import (
    ACTIVE_ID,
    PATIENT_WITH_ACTIVE,
    SUMMARY_ON,
    FakePatientData,
    default_cards,
)
from app.services.ports import PatientDataPort, RecommendationCard, RecommendationItem
from tests.jobs.support import TIMEOUT

THREAD_ID = "thr_test"
SUMMARY_TOOL = "get_intake_summary"
SEARCH_TOOL = "search_guidelines"
DRAFT_TOOL = "draft_prescription"


def error_payload(code: ErrorCode) -> dict[str, str]:
    """`code`의 `error` 이벤트 데이터(코드와 고정 문장)."""
    return {"code": code.value, "message": ERROR_MESSAGES[code]}


Before = Callable[[], Awaitable[object]]  # 모델이 그 응답을 내기 직전에 일어나는 일


class RecordingChatCards:
    """`InMemoryChatCards`에 맡기고 `save` 인자를 기록한다. `save_error`가 있으면 그 예외를 낸다."""

    def __init__(self, inner: ChatCards, save_error: BaseException | None = None) -> None:
        self._inner = inner
        self.save_error = save_error
        self.saves: list[tuple[str, tuple[RecommendationItem, ...], datetime]] = []

    async def current(self) -> RecommendationCard | None:
        return await self._inner.current()

    async def save(
        self,
        recommendation_id: str,
        edits: tuple[RecommendationItem, ...],
        expected_updated_at: datetime,
    ) -> RecommendationCard:
        self.saves.append((recommendation_id, edits, expected_updated_at))
        if self.save_error is not None:
            raise self.save_error
        return await self._inner.save(recommendation_id, edits, expected_updated_at)


def active_card(
    items: tuple[RecommendationItem, ...] | None = None, **changes: Any
) -> RecommendationCard:
    """NS01의 active 카드. `items`와 다른 필드를 바꿀 수 있다."""
    card = next(c for c in default_cards() if c.recommendation_id == ACTIVE_ID)
    if items is not None:
        changes["items"] = items
    return replace(card, **changes)


def memory_cards(
    cards: Iterable[RecommendationCard] | None = None,
    *,
    patient_id: str = PATIENT_WITH_ACTIVE,
    save_error: BaseException | None = None,
) -> RecordingChatCards:
    """`cards`(기본 `default_cards()`)를 가진, `patient_id`에 묶인 카드 접근."""
    source = default_cards() if cards is None else cards
    return RecordingChatCards(InMemoryChatCards(patient_id, THREAD_ID, source), save_error)


def make_scope(
    *,
    patient_id: str = PATIENT_WITH_ACTIVE,
    thread_id: str = THREAD_ID,
    on: date = SUMMARY_ON,
    patient_data: PatientDataPort | None = None,
    guideline_search: GuidelineSearch | None = None,
    cards: ChatCards | None = None,
) -> PatientScope:
    """한 턴의 scope. 주지 않은 값은 NS01·Fake 구현을 쓴다."""
    return PatientScope(
        patient_id=patient_id,
        thread_id=thread_id,
        on=on,
        patient_data=patient_data or FakePatientData(),
        guideline_search=guideline_search or FakeGuidelineSearch(),
        cards=cards or memory_cards(patient_id=patient_id),
    )


class Tools:
    """scope 하나로 만든 도구 묶음. 이름으로 부른다.

    호출마다 그래프 단계(`langgraph_step`)를 하나씩 올려, 모델이 앞 결과를 본 뒤 다음 도구를 부른
    것과 같게 만든다. 한 응답의 병렬 호출은 실제 그래프로 확인한다(`test_tool_steps.py`).
    """

    def __init__(self, scope: PatientScope) -> None:
        self.all: tuple[BaseTool, ...] = build_patient_tools(scope)
        self._step = 0

    async def call(self, name: str, **args: Any) -> ToolMessage:
        """모델의 도구 호출 모양으로 부른다."""
        self._step += 1
        return await self.call_at(self._step, name, **args)

    async def call_at(self, step: int | None, name: str, **args: Any) -> ToolMessage:
        """그래프 단계를 정해 부른다. `None`이면 단계 정보 없이 부른다."""
        tool = next(t for t in self.all if t.name == name)
        message = await tool.ainvoke(
            {"type": "tool_call", "id": "call-1", "name": name, "args": args},
            {"metadata": {} if step is None else {"langgraph_step": step}},
        )
        assert isinstance(message, ToolMessage)
        return message

    async def read_card(self) -> dict[str, Any]:
        """요약 도구로 카드를 읽는다(수정 도구의 선행 조건)."""
        return body(await self.call(SUMMARY_TOOL, days=7))

    async def draft(self, items: Iterable[RecommendationItem]) -> ToolMessage:
        return await self.call(DRAFT_TOOL, items=items_args(items))


def body(message: ToolMessage) -> dict[str, Any]:
    """도구가 모델에 준 JSON 본문."""
    assert isinstance(message.content, str)
    return json.loads(message.content)


def draft_args(item: RecommendationItem) -> dict[str, Any]:
    """항목을 모델이 보내는 `DraftItem` 인자(JSON 값)로 바꾼다."""
    return {
        "item_id": item.item_id,
        "type": item.type.value,
        "title": item.title,
        "detail": item.detail,
        "duration_days": item.duration_days,
        "review_date": item.review_date.isoformat() if item.review_date else None,
        "evidence": [{"doc_id": ref.doc_id, "section": ref.section} for ref in item.evidence],
    }


def items_args(items: Iterable[RecommendationItem]) -> list[dict[str, Any]]:
    """수정 도구의 `items` 인자."""
    return [draft_args(item) for item in items]


def numbered_items(template: RecommendationItem, count: int) -> tuple[RecommendationItem, ...]:
    """`item_id`만 다른 항목 `count`개."""
    return tuple(replace(template, item_id=f"n{index}") for index in range(count))


class ScriptedModel(BaseChatModel):
    """정해진 응답을 차례로 낸다. 응답마다 직전에 할 일을 둘 수 있다."""

    script: list[tuple[Before | None, AIMessage]]

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedModel:
        return self

    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        raise NotImplementedError("비동기 경로만 쓴다")

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kw: Any) -> ChatResult:
        answered = sum(isinstance(message, AIMessage) for message in messages)
        before, response = self.script[answered]
        if before is not None:
            await before()
        return ChatResult(generations=[ChatGeneration(message=response)])


def thread_config(thread_id: str = THREAD_ID) -> RunnableConfig:
    """`thread_id`(기본 `THREAD_ID`) 스레드의 그래프 실행 설정."""
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": RECURSION_LIMIT}


async def committed_messages(
    checkpointer: BaseCheckpointSaver[Any], config: RunnableConfig
) -> list[BaseMessage]:
    """확정된 체크포인트의 메시지. 스레드가 없으면 빈 목록."""
    return checkpoint_messages(saved) if (saved := await checkpointer.aget_tuple(config)) else []


def tool_call_message(*calls: tuple[str, str, dict[str, Any]]) -> AIMessage:
    """본문 없이 도구 호출 `calls`(호출 ID, 도구 이름, 인자)만 있는 모델 응답."""
    return AIMessage(
        "",
        tool_calls=[
            {"type": "tool_call", "id": call_id, "name": name, "args": args}
            for call_id, name, args in calls
        ],
    )


def make_agent(
    model: BaseChatModel,
    scope: PatientScope | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """`scope`(기본 `make_scope()`)의 도구로 만든 그래프. 체크포인터 기본은 새 `InMemorySaver`."""
    tools = build_patient_tools(scope or make_scope())
    return build_chat_agent(model, tools, checkpointer or InMemorySaver())


async def run_turn(
    model: BaseChatModel,
    scope: PatientScope,
    question: str,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> list[BaseMessage]:
    """`scope`의 도구로 그래프를 새로 만들어 질문 하나를 돌리고 이번 턴의 메시지를 돌려준다.

    `checkpointer`를 다시 넘기면 같은 스레드를 잇는다. 없으면 새 `InMemorySaver`다.
    """
    agent = make_agent(model, scope, checkpointer)
    async with asyncio.timeout(TIMEOUT):
        earlier = (await agent.aget_state(thread_config())).values.get("messages", [])
        state = await agent.ainvoke({"messages": [HumanMessage(question)]}, thread_config())
    return state["messages"][len(earlier) :]


class HangingCards:
    """카드 읽기에서 멈춘다. 멈춘 순간 `started`가 켜진다."""

    def __init__(self, inner: ChatCards) -> None:
        self._inner = inner
        self.started = asyncio.Event()

    async def current(self) -> RecommendationCard | None:
        self.started.set()
        await asyncio.Event().wait()
        return await self._inner.current()

    async def save(
        self,
        recommendation_id: str,
        edits: tuple[RecommendationItem, ...],
        expected_updated_at: datetime,
    ) -> RecommendationCard:
        return await self._inner.save(recommendation_id, edits, expected_updated_at)


async def drain(
    agent: CompiledStateGraph[Any, Any, Any, Any],
    question: str,
    config: RunnableConfig,
    **kwargs: Any,
) -> None:
    """질문 하나를 넣고 대화 턴과 같은 `stream_mode`로 스트림을 끝까지 읽는다."""
    async for _ in agent.astream(
        {"messages": [HumanMessage(question)]},
        config,
        stream_mode=["messages", "updates"],
        **kwargs,
    ):
        pass


@asynccontextmanager
async def open_saver(kind: str, tmp_path: Path) -> AsyncIterator[BaseCheckpointSaver[Any]]:
    """`kind`가 `memory`면 새 `InMemorySaver`, 아니면 `tmp_path/checkpoints.db`를 연
    `AsyncSqliteSaver`."""
    if kind == "memory":
        yield InMemorySaver()
        return
    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "checkpoints.db")) as saver:
        yield saver
