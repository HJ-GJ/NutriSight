"""대화 턴 테스트 도우미: 채널 수집, 실패·멈춤 모델, 실패하는 체크포인터, 멈추는 환자 데이터.

모두 비동기 경로(`_agenerate`·`_astream`)만 쓴다. 멈춤은 `asyncio.Event`로 표시해, 테스트가
`sleep` 경과 대신 그 표식을 `TIMEOUT` 상한으로 기다리게 한다.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import date
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, Checkpoint, CheckpointMetadata
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ConfigDict, Field

from app.recommender.agent.events import ChatEvent
from app.services.chat import TurnChannel
from app.services.ports import IntakeSummary, PatientDataPort
from tests.agent.support import SUMMARY_TOOL, tool_call_message
from tests.services.generation import TIMEOUT

SECRET = "SECRET-MARK"


async def collect(channel: TurnChannel) -> list[ChatEvent]:
    """채널이 끝날 때까지 받은 이벤트. `TIMEOUT` 안에 끝나지 않으면 `TimeoutError`."""

    async def run() -> list[ChatEvent]:
        return [event async for event in channel.events()]

    return await asyncio.wait_for(run(), TIMEOUT)


class AsyncOnlyModel(BaseChatModel):
    """도구 정의를 쓰지 않고 비동기 경로만 쓰는 모델의 공통 부분."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    @property
    def _llm_type(self) -> str:
        return "turn-test"

    def bind_tools(self, tools: Any, **kwargs: Any) -> BaseChatModel:
        return self

    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        raise NotImplementedError("비동기 경로만 쓴다")


class RaisingModel(AsyncOnlyModel):
    """호출되면 `error`를 낸다."""

    error: Exception

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kw: Any) -> ChatResult:
        raise self.error


class HangingModel(AsyncOnlyModel):
    """호출되면 `entered`를 켜고 끝없이 멈춘다."""

    entered: asyncio.Event = Field(default_factory=asyncio.Event)

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kw: Any) -> ChatResult:
        self.entered.set()
        await asyncio.Event().wait()
        raise AssertionError("도달하지 않는다")


class EndlessToolModel(AsyncOnlyModel):
    """매번 요약 도구를 부른다(단계 상한에 걸린다)."""

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kw: Any) -> ChatResult:
        call_no = sum(isinstance(m, AIMessage) for m in messages)
        message = tool_call_message((f"call-{call_no}", SUMMARY_TOOL, {"days": 7}))
        return ChatResult(generations=[ChatGeneration(message=message)])


class HookedAnswerModel(AsyncOnlyModel):
    """호출 시점에 `hook`을 부르고 `text`로 답한다."""

    hook: Callable[[], None]
    text: str = "답변"

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kw: Any) -> ChatResult:
        self.hook()
        return ChatResult(generations=[ChatGeneration(message=AIMessage(self.text))])


class BurstModel(AsyncOnlyModel):
    """`count`개의 답변 조각을 사이에 `await` 없이 한꺼번에 낸다."""

    count: int

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kw: Any) -> ChatResult:
        text = "".join(f"{index} " for index in range(self.count))
        return ChatResult(generations=[ChatGeneration(message=AIMessage(text))])

    async def _astream(
        self, messages: list[BaseMessage], *args: Any, **kw: Any
    ) -> AsyncIterator[ChatGenerationChunk]:
        for index in range(self.count):
            yield ChatGenerationChunk(message=AIMessageChunk(content=f"{index} "))


class FailingSaver(InMemorySaver):
    """`armed`가 켜진 뒤 체크포인트 쓰기(`aput`)가 `sqlite3.OperationalError`를 낸다."""

    def __init__(self) -> None:
        super().__init__()
        self.armed = False

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        if self.armed:
            raise sqlite3.OperationalError(f"database is locked {SECRET}")
        return await super().aput(config, checkpoint, metadata, new_versions)


class HangingPatientData:
    """`hang`이 켜져 있으면 섭취 요약에서 멈추고 `entered`를 켠다. 나머지는 `inner`에 맡긴다."""

    def __init__(self, inner: PatientDataPort) -> None:
        self._inner = inner
        self.hang = True
        self.entered = asyncio.Event()

    async def get_intake_summary(self, patient_id: str, days: int, on: date) -> IntakeSummary:
        if self.hang:
            self.entered.set()
            await asyncio.Event().wait()
        return await self._inner.get_intake_summary(patient_id, days, on)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def dangling_call_ids(messages: Sequence[BaseMessage]) -> list[str]:
    """결과(`ToolMessage`)가 없는 도구 호출 ID들."""
    answered = {getattr(m, "tool_call_id", None) for m in messages if m.type == "tool"}
    return [
        call["id"] or ""
        for m in messages
        if isinstance(m, AIMessage)
        for call in m.tool_calls
        if call["id"] not in answered
    ]
