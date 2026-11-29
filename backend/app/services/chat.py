"""대화 한 턴을 잇는 부품: 실행 예약·이벤트 채널·카드 접근·의존성 묶음 (대화 스펙 3.6).

- `BusyThreads`는 스레드별 실행 예약이다. 이벤트 루프 스레드에서 `await` 없이 확인·등록하므로
  같은 스레드의 두 요청 중 하나만 성공한다.
- `TurnChannel`은 턴 전용 이벤트 큐(최대 `TURN_QUEUE_SIZE`개)다. 넣기는 막히지 않고, 읽는 쪽이
  느려 큐가 가득 차면 끊긴 것과 같이 분리해 소비자를 바로 끝낸다. 실행과 기록은 계속된다.
- `SqliteChatCards`는 `ChatCards`의 SQLite 구현이다. 읽기는 `to_thread`, 쓰기는 `run_shielded` +
  쓰기 실행기라 호출자가 취소돼도 시작된 쓰기는 커밋·발행까지 끝난다.
- `ChatDeps`는 앱이 만든 대화 의존성이다. 체크포인터는 lifespan에서 열리므로 변경 가능한
  `CheckpointerSlot`에 담는다(계획 D6).
- `start_turn`은 예약 뒤 `run_turn`을 앱 소유 태스크로 띄우고 채널을 돌려준다. `run_turn`은
  제목 저장부터 종료 이벤트(`done` 또는 `error` 하나)·예약 해제·종료 표식까지 책임진다.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.errors import GraphRecursionError
from langgraph.graph.state import CompiledStateGraph
from langsmith import tracing_context

from app.recommender.agent import events as chat_event
from app.recommender.agent.events import ChatEvent, ErrorCode
from app.recommender.agent.graph import ModelCallError, build_chat_agent
from app.recommender.agent.history import repair_dangling_calls
from app.recommender.agent.stream import chat_events
from app.recommender.agent.tools import PatientScope, build_patient_tools
from app.recommender.guideline_types import GuidelineSearch
from app.services import recommendations as rec_service
from app.services.clock import format_app_timestamp
from app.services.ports import PatientDataPort, RecommendationCard, RecommendationItem
from app.services.runtime import AppRuntime
from app.services.threads import set_first_title
from app.services.unit_of_work import WriteResult, run_in_db
from app.storage import queries

logger = logging.getLogger(__name__)

TURN_QUEUE_SIZE = 1000
# 실패한 턴 뒤 복구 한 번의 시간 상한(초). 턴 상한이 더 짧으면 그 값을 쓴다.
REPAIR_TIMEOUT_S = 5.0


class ThreadBusyError(RuntimeError):
    """이미 실행 중인 턴이 있는 스레드에 새 턴을 예약하려 했다."""


class BusyThreads:
    """실행 중인 스레드 ID 집합. 이벤트 루프 스레드에서만 다룬다."""

    def __init__(self) -> None:
        self._running: set[str] = set()

    def reserve(self, thread_id: str) -> None:
        """예약한다. 이미 예약돼 있으면 `ThreadBusyError`. 확인과 등록 사이에 `await`가 없다."""
        if thread_id in self._running:
            raise ThreadBusyError(f"이미 실행 중인 대화다: {thread_id}")
        self._running.add(thread_id)

    def release(self, thread_id: str) -> None:
        """예약을 푼다. 예약이 없어도 아무 일도 하지 않는다(여러 번 불러도 안전)."""
        self._running.discard(thread_id)

    def is_running(self, thread_id: str) -> bool:
        """그 스레드에 실행 중인 턴이 있는가."""
        return thread_id in self._running


class TurnChannel:
    """턴 하나의 이벤트 큐. 종료 표식 `None`이 들어가면 `events()`가 끝난다.

    분리(`detach`)는 소비자가 떠났다는 표시다. 분리 뒤 `send`는 이벤트를 버린다. 큐가 가득 차
    넣을 수 없으면(`send`·`finish` 모두) 분리하고 남은 이벤트를 비운 뒤 종료 표식을 넣어,
    소비자가 남은 이벤트 없이 바로 끝나게 한다.

    이벤트 버스 구독자(`app/events/bus.py`)는 넘치면 남은 이벤트를 낸 뒤 예외로 끝나지만, 이 채널은
    남은 이벤트를 버리고 조용히 끝난다. 대화 기록은 체크포인트에 남으므로 화면이 종료 이벤트 없는
    스트림 끝을 끊김으로 보고 메시지를 다시 읽으면 된다(스펙 리뷰 Note 2).

    `asyncio.Queue`를 쓰므로 모든 메서드는 이벤트 루프 스레드에서만 부른다.
    """

    def __init__(self, thread_id: str, maxsize: int = TURN_QUEUE_SIZE) -> None:
        self._thread_id = thread_id
        self._queue: asyncio.Queue[ChatEvent | None] = asyncio.Queue(maxsize=maxsize)
        self._detached = False
        self._ended = False

    @property
    def detached(self) -> bool:
        """소비자가 분리됐는가(끊김 또는 넘침)."""
        return self._detached

    @property
    def pending(self) -> int:
        """큐에 남은 항목 수(종료 표식 포함)."""
        return self._queue.qsize()

    def send(self, event: ChatEvent) -> None:
        """이벤트를 막히지 않게 넣는다. 분리 뒤면 버리고, 가득 차 있으면 넘침 처리한다."""
        if self._detached or self._ended:
            return
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            self._overflow()

    async def put(self, event: ChatEvent) -> None:
        """`send` 뒤, 분리되지 않았고 큐가 상한의 절반 이상 찼으면 루프에 한 번 양보한다.

        그래프 스트림은 한꺼번에 도착한 조각을 루프에 양보하지 않고 연달아 낸다. 반쯤 찼을 때
        양보하면 느리지 않은 소비자가 따라잡아 상한에 걸리지 않는다. 느린 소비자는 그래도 넘친다.
        """
        self.send(event)
        if not self._detached and self._queue.qsize() >= self._queue.maxsize // 2:
            await asyncio.sleep(0)

    def finish(self) -> None:
        """종료 표식을 넣는다. 가득 차 있으면 넘침 처리한다. 두 번째 호출부터는 무시한다."""
        if self._ended:
            return
        try:
            self._queue.put_nowait(None)
        except asyncio.QueueFull:
            self._overflow()
            return
        self._ended = True

    def detach(self) -> None:
        """소비자가 떠났음을 표시하고 남은 이벤트를 버린다. 이후 `send`는 버린다.

        이미 들어간 종료 표식까지 버리므로 `events()`를 읽는 소비자 자신(SSE 생성기의 `finally`)만
        부른다. 다른 곳에서 부르면 기다리던 소비자가 끝나지 않는다.
        """
        self._detached = True
        self._drain()

    async def events(self) -> AsyncIterator[ChatEvent]:
        """넣은 순서대로 이벤트를 내고 종료 표식에서 끝난다."""
        while True:
            event = await self._queue.get()
            if event is None:
                return
            yield event

    def _overflow(self) -> None:
        # 스레드 ID만 남긴다. 이벤트 본문(질문·환자 정보)은 로그에 넣지 않는다.
        logger.warning("대화 이벤트 큐가 가득 차 소비자를 분리한다: thread_id=%s", self._thread_id)
        self.detach()
        self._queue.put_nowait(None)  # 방금 비웠으므로 자리가 있다
        self._ended = True

    def _drain(self) -> None:
        while not self._queue.empty():
            self._queue.get_nowait()


class SqliteChatCards:
    """환자와 대화에 묶인 업무 DB 카드 접근(`ChatCards` 구현)."""

    def __init__(self, runtime: AppRuntime, patient_id: str, thread_id: str) -> None:
        """읽기·쓰기 모두 `runtime` 쓰기 실행기의 DB를 쓴다. DB 파일은 열지 않는다."""
        self._runtime = runtime
        self._patient_id = patient_id
        self._thread_id = thread_id

    async def current(self) -> RecommendationCard | None:
        """묶인 환자의 현재 카드. 없으면 `None`, 없는 환자면 `PatientNotFoundError`."""
        return await asyncio.to_thread(
            run_in_db,
            self._runtime.writer.db_path,
            lambda conn: rec_service.current_card(conn, self._patient_id),
            mode="read",
        )

    async def save(
        self,
        recommendation_id: str,
        edits: tuple[RecommendationItem, ...],
        expected_updated_at: datetime,
    ) -> RecommendationCard:
        """`edit_by_chat`으로 저장한다. 판정 순서는 `ChatCards.save`와 같다.

        `expected_updated_at`은 저장 문자열로 바꿔 비교한다(시간대 있는 값은 `ValueError`, D3).
        수정 시각은 쓰기 함수 안에서 읽어 쓰기 실행 순서와 시각 순서가 어긋나지 않게 한다.
        """
        expected = format_app_timestamp(expected_updated_at)
        runtime = self._runtime

        def write(conn: sqlite3.Connection) -> WriteResult[RecommendationCard]:
            # 호출 시점에 모듈 속성으로 찾아, 대화 수정이 `edit_by_chat` 한 곳을 거치게 한다.
            return rec_service.edit_by_chat(
                conn,
                self._patient_id,
                recommendation_id,
                edits,
                self._thread_id,
                expected,
                runtime.clock.now(),
            )

        return await runtime.tasks.run_shielded(
            runtime.writer.run_write(write),
            label=f"대화 추천 카드 수정 {recommendation_id}",
        )


class CheckpointerSlot:
    """lifespan이 열고 닫는 체크포인터 자리. 열리기 전·닫힌 뒤 `get()`은 `RuntimeError`."""

    def __init__(self) -> None:
        self._saver: BaseCheckpointSaver[Any] | None = None

    def set(self, saver: BaseCheckpointSaver[Any]) -> None:
        """열린 체크포인터를 둔다."""
        self._saver = saver

    def get(self) -> BaseCheckpointSaver[Any]:
        """열린 체크포인터. 없으면 `RuntimeError`."""
        if self._saver is None:
            raise RuntimeError("대화 체크포인터가 열려 있지 않다")
        return self._saver

    def clear(self) -> None:
        """체크포인터를 비운다(닫기 직전)."""
        self._saver = None


@dataclass(frozen=True)
class ChatDeps:
    """대화 턴 실행에 필요한 의존성. `create_app`이 만들고 체크포인터는 lifespan이 채운다."""

    runtime: AppRuntime
    db_path: Path
    model: BaseChatModel
    patient_data: PatientDataPort
    guideline_search: GuidelineSearch
    busy: BusyThreads
    checkpointer: CheckpointerSlot
    turn_timeout_s: float


_Agent = CompiledStateGraph[Any, Any, Any, Any]


def start_turn(deps: ChatDeps, *, patient_id: str, thread_id: str, question: str) -> TurnChannel:
    """스레드를 예약하고 `run_turn`을 앱 소유 태스크로 띄운 뒤 이벤트 채널을 돌려준다.

    예약과 태스크 생성 사이에 `await`가 없다. 이미 실행 중이면 `ThreadBusyError`(태스크를 만들지
    않는다). 태스크를 만들지 못하면(`RuntimeClosedError` 등) 예약을 풀고 다시 던진다(만들다 만
    코루틴은 `spawn`이 닫는다). 태스크가 첫 단계 전에 취소되면 `run_turn` 본문이 돌지 않으므로,
    완료 콜백으로도 예약 해제와 종료 표식을 보장한다(둘 다 여러 번 불러도 안전).
    스레드 존재와 환자 소속은 호출자가 먼저 확인한다.
    """
    channel = TurnChannel(thread_id)
    deps.busy.reserve(thread_id)
    try:
        task = deps.runtime.tasks.spawn(
            run_turn(deps, channel, patient_id=patient_id, thread_id=thread_id, question=question)
        )
    except BaseException:
        deps.busy.release(thread_id)
        raise
    task.add_done_callback(lambda _: _end_turn(deps.busy, channel, thread_id))
    return channel


def _end_turn(busy: BusyThreads, channel: TurnChannel, thread_id: str) -> None:
    """예약을 풀고 종료 표식을 넣는다. 여러 번 불러도 안전하다."""
    busy.release(thread_id)
    channel.finish()


async def run_turn(
    deps: ChatDeps, channel: TurnChannel, *, patient_id: str, thread_id: str, question: str
) -> None:
    """질문 하나를 돌려 이벤트를 채널에 넣는다. 끝나면 예약을 풀고 종료 표식을 넣는다.

    순서: 제목 저장 → 시연일 읽기 → 도구·그래프 생성 → 짝 없는 호출 복구 → 스트림. 전체를
    `turn_timeout_s`로 감싼다. 정상 종료는 `done`, 실패는 코드별 고정 문장의 `error` 하나다(D10).
    실패 뒤에는 예약을 풀기 전에 복구를 한 번 더 시도한다(턴 시간 제한 블록 밖, 별도 상한
    `REPAIR_TIMEOUT_S`, 실패하면 로그만). 전체를 `tracing_context(enabled=False)`로 감싼다.
    취소(`CancelledError`)는 종료 이벤트·복구 없이 다시 던진다. 채널 분리는 소비자만 한다.
    """
    agent: _Agent | None = None
    deadline = asyncio.timeout(deps.turn_timeout_s)
    # 셸 설정과 무관하게 이 턴의 그래프 실행(복구 포함)은 LangSmith로 추적하지 않는다.
    with tracing_context(enabled=False):
        try:
            async with deadline:
                agent = await _prepare(deps, patient_id, thread_id, question)
                await _stream(agent, channel, thread_id, question)
        except Exception as err:  # 분류해 error 이벤트로 알리고 로그를 남긴다(무시하지 않는다)
            code = _classify(err, expired=deadline.expired())
            # 예외 문자열에는 질문·환자 정보·요청 본문이 섞일 수 있어 종류와 스레드 ID만 남긴다.
            logger.error(
                "대화 턴 실패: code=%s error=%s thread_id=%s",
                code.value,
                type(err).__name__,
                thread_id,
            )
            channel.send(chat_event.error(code))
            if agent is not None:
                await _repair_after_failure(agent, thread_id, deps.turn_timeout_s)
        else:
            channel.send(chat_event.done(thread_id))
        finally:
            _end_turn(deps.busy, channel, thread_id)


def _classify(err: Exception, *, expired: bool) -> ErrorCode:
    """실패 예외의 `error.code`. 시간 제한이 지났으면 예외 종류와 무관하게 `timeout`이다."""
    if expired:
        return ErrorCode.TIMEOUT
    if isinstance(err, ModelCallError):
        return ErrorCode.MODEL_ERROR
    if isinstance(err, GraphRecursionError):
        return ErrorCode.TOOL_LIMIT
    return ErrorCode.INTERNAL_ERROR


def _config(thread_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id}}


async def _prepare(deps: ChatDeps, patient_id: str, thread_id: str, question: str) -> _Agent:
    """제목을 저장하고 시연일을 읽어 이번 턴의 도구로 그래프를 만든다."""
    runtime = deps.runtime
    await runtime.writer.run_write(lambda conn: set_first_title(conn, thread_id, question))
    # 모듈 속성으로 찾아, 시연일 읽기를 한 곳(`queries.get_demo_date`)으로 모은다.
    on = await asyncio.to_thread(run_in_db, deps.db_path, queries.get_demo_date, mode="read")
    scope = PatientScope(
        patient_id=patient_id,
        thread_id=thread_id,
        on=on,
        patient_data=deps.patient_data,
        guideline_search=deps.guideline_search,
        cards=SqliteChatCards(runtime, patient_id, thread_id),
    )
    return build_chat_agent(deps.model, build_patient_tools(scope), deps.checkpointer.get())


async def _stream(agent: _Agent, channel: TurnChannel, thread_id: str, question: str) -> None:
    """짝 없는 호출을 복구한 뒤 질문을 넣어 이벤트를 채널로 보낸다(반쯤 차면 양보, `put`)."""
    await repair_dangling_calls(agent, _config(thread_id))
    async for event in chat_events(agent, thread_id, question):
        await channel.put(event)


async def _repair_after_failure(agent: _Agent, thread_id: str, turn_timeout_s: float) -> None:
    """실패한 턴 뒤 복구를 한 번 시도한다. 실패하면 로그만 남긴다(다음 턴이 다시 시도한다).

    시간 상한은 턴 상한과 별개인 `REPAIR_TIMEOUT_S`이며, 턴 상한이 더 짧으면 그 값이다. 복구가
    멈춰도 예약이 풀리게 한다. 시간 초과도 다른 실패처럼 로그만 남긴다.
    """
    try:
        async with asyncio.timeout(min(REPAIR_TIMEOUT_S, turn_timeout_s)):
            await repair_dangling_calls(agent, _config(thread_id))
    except Exception as err:  # 로그만 남기고 예약 해제로 넘어간다(다음 턴이 다시 복구한다)
        logger.error(
            "실패한 대화 턴 뒤 복구 실패: error=%s thread_id=%s", type(err).__name__, thread_id
        )
