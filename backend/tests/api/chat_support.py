"""대화 SSE 라우트 테스트가 함께 쓰는 요청·파싱 도우미와 테스트 채팅 모델.

요청은 `running_app`의 `httpx.AsyncClient`로 보낸다(끝나는 스트림). 끝나지 않거나 끊기는
스트림은 `tests/api/asgi_call.py`를 쓴다. 테스트 모델은 `install_model`로 `wiring.AGENT_MODELS`에
`monkeypatch.setitem`으로 등록해 실제 앱 생성 경로(`create_app` → `build_components`)로 들어간다.
모델은 비동기 스트림 경로(`_astream`)로 불린다(그래프가 `messages` 모드로 돈다). 멈춤은
`asyncio.Event`로 표시해 테스트가 `TIMEOUT` 상한으로 기다리게 한다.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from pydantic import Field

from app import wiring
from app.recommender.agent.fake_model import FakeChatModel
from tests.api.pipeline_support import RunningApp
from tests.jobs.support import TIMEOUT
from tests.services.chat_turn_support import AsyncOnlyModel

TEST_AGENT = "chat-test"
PATIENT_ARG = "patient_id"


@dataclass(frozen=True)
class Sse:
    """SSE 이벤트 하나(`event`·`data` JSON)."""

    event: str
    data: dict[str, Any]


def parse_sse(body: str) -> list[Sse]:
    """본문을 이벤트로 나눈다. 주석(`:`)만 있는 덩어리는 건너뛴다."""
    events: list[Sse] = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.split("\n"):
            if not line or line.startswith(":"):
                continue
            name, _, value = line.partition(":")
            fields[name] = value.removeprefix(" ")
        if "event" in fields:
            events.append(Sse(fields["event"], json.loads(fields["data"])))
    return events


async def create_thread(api: RunningApp, patient_id: str) -> str:
    response = await api.client.post(f"/api/patients/{patient_id}/threads")
    assert response.status_code == 201, response.text
    return response.json()["thread_id"]


def messages_url(thread_id: str) -> str:
    return f"/api/threads/{thread_id}/messages"


async def post_message(api: RunningApp, thread_id: str, body: object) -> httpx.Response:
    return await api.client.post(messages_url(thread_id), json=body)


def assert_done(events: list[Sse], thread_id: str) -> None:
    """마지막이 `done` 하나이고 `error`가 없다."""
    assert [e.event for e in events].count("done") == 1
    assert events[-1] == Sse("done", {"thread_id": thread_id})
    assert all(e.event != "error" for e in events)


async def ask(api: RunningApp, thread_id: str, text: str) -> list[Sse]:
    """질문을 보내 끝난 스트림의 이벤트를 돌려준다. 마지막은 `done` 하나다."""
    response = await post_message(api, thread_id, {"text": text})
    assert response.status_code == 200, response.text
    events = parse_sse(response.text)
    assert_done(events, thread_id)
    return events


async def get_messages(api: RunningApp, thread_id: str) -> dict[str, Any]:
    """`GET .../messages` 본문."""
    response = await api.client.get(messages_url(thread_id))
    assert response.status_code == 200, response.text
    return response.json()


def install_model(monkeypatch: pytest.MonkeyPatch, model: BaseChatModel) -> None:
    """`model`을 등록부에 넣고 `AGENT`로 고른다. 이후 만드는 앱은 모두 이 인스턴스를 쓴다."""
    monkeypatch.setitem(wiring.AGENT_MODELS, TEST_AGENT, lambda settings: model)
    monkeypatch.setenv("AGENT", TEST_AGENT)


def message_text(messages: Sequence[BaseMessage]) -> str:
    """메시지의 본문·도구 호출 인자·도구 결과를 모두 이은 문자열(포함 여부 검사용)."""
    parts: list[str] = []
    for message in messages:
        parts.append(str(message.content))
        if isinstance(message, AIMessage):
            parts.append(json.dumps(message.tool_calls, ensure_ascii=False))
    return "\n".join(parts)


class RecordingModel(FakeChatModel):
    """`FakeChatModel`과 같이 답하고 호출마다 받은 메시지를 기록한다.

    - `foreign_patient_id`: 주면 모든 도구 호출 인자에 `patient_id`로 넣는다(묶이지 않은 환자).
    - `rendezvous`: 주면 질문 직후 첫 호출이 이 장벽에서 다른 턴을 기다린다(동시 실행 보장).
    - `fail_on_call`: 주면 그 번째(1부터) 호출에서 `RuntimeError`를 낸다.
    """

    inputs: list[list[BaseMessage]] = Field(default_factory=list)
    foreign_patient_id: str | None = None
    rendezvous: asyncio.Barrier | None = None
    fail_on_call: int | None = None

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        self.inputs.append(list(messages))
        if len(self.inputs) == self.fail_on_call:
            raise RuntimeError("모델 호출 실패(테스트)")
        if self.rendezvous is not None and isinstance(messages[-1], HumanMessage):
            await asyncio.wait_for(self.rendezvous.wait(), TIMEOUT)
        async for chunk in super()._astream(messages, stop, run_manager, **kwargs):
            yield self._inject(chunk)

    def _inject(self, chunk: ChatGenerationChunk) -> ChatGenerationChunk:
        message, foreign = chunk.message, self.foreign_patient_id
        if foreign is None or not isinstance(message, AIMessageChunk):
            return chunk
        if not message.tool_call_chunks:
            return chunk
        calls = [
            {**call, "args": json.dumps({**json.loads(call["args"] or "{}"), PATIENT_ARG: foreign})}
            for call in message.tool_call_chunks
        ]
        return ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=calls))

    def inputs_with(self, marker: str) -> list[list[BaseMessage]]:
        """`marker`가 든 질문을 마지막 질문으로 받은 호출들의 입력."""
        return [messages for messages in self.inputs if marker in _last_question(messages)]


def _last_question(messages: Sequence[BaseMessage]) -> str:
    questions = [m for m in messages if isinstance(m, HumanMessage)]
    return questions[-1].text if questions else ""


class PausingModel(AsyncOnlyModel):
    """답변 어절 `before`개를 낸 뒤 `entered`를 켜고 `release`까지 멈췄다가 나머지를 낸다."""

    words: list[str]
    before: int = 0
    entered: asyncio.Event = Field(default_factory=asyncio.Event)
    release: asyncio.Event = Field(default_factory=asyncio.Event)

    @property
    def answer(self) -> str:
        return "".join(self.words)

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kw: Any) -> ChatResult:
        raise NotImplementedError("스트림 경로만 쓴다")

    async def _astream(
        self, messages: list[BaseMessage], *args: Any, **kw: Any
    ) -> AsyncIterator[ChatGenerationChunk]:
        for word in self.words[: self.before]:
            yield ChatGenerationChunk(message=AIMessageChunk(content=word))
        self.entered.set()
        await self.release.wait()
        for word in self.words[self.before :]:
            yield ChatGenerationChunk(message=AIMessageChunk(content=word))
