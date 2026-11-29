"""대화 한 턴 실행 테스트 (대화 스펙 3.6 예약과 실행·오류 코드·복구, 계획 D10).

실제 `AppRuntime`(`GenerationEnvs`) + 시드 DB 복사본(`service_db`) + `InMemorySaver`로 돈다.
환자는 시드의 NS07, 스레드는 테스트마다 새로 만든다. 기다림은 모두 `TIMEOUT` 상한을 두고
멈춤 표식(`asyncio.Event`)을 기다린다(sleep 경과에 기대지 않는다).
"""

from __future__ import annotations

import asyncio
import dataclasses
import gc
import logging
import warnings
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langsmith.utils import get_env_var, tracing_is_enabled

from app.nutrition.fake import FakeNutritionEngine
from app.recommender.agent import stream as stream_module
from app.recommender.agent.events import ChatEvent, ErrorCode
from app.recommender.agent.fake_model import FakeChatModel
from app.recommender.fake_guideline import FakeGuidelineSearch
from app.services import chat
from app.services import threads as thread_service
from app.services.chat import BusyThreads, ChatDeps, CheckpointerSlot, start_turn
from app.services.ports import PatientDataPort
from app.services.runtime import AppRuntime, RuntimeClosedError
from app.services.sqlite_patient_data import SqlitePatientData
from app.services.unit_of_work import run_in_db
from app.storage import queries
from tests.agent.conftest import TRACING_ENV_NAMES
from tests.agent.conftest import tracing_disabled as tracing_disabled  # autouse 재사용
from tests.agent.support import committed_messages, error_payload, thread_config
from tests.services.chat_turn_support import (
    SECRET,
    BurstModel,
    EndlessToolModel,
    FailingSaver,
    HangingModel,
    HangingPatientData,
    HookedAnswerModel,
    RaisingModel,
    collect,
    dangling_call_ids,
)
from tests.services.generation import PATIENT, TIMEOUT, GenerationEnv, GenerationEnvs

FIRST_QUESTION = "  최근 일주일\n섭취는 어떤가요?  "
FIRST_TITLE = "최근 일주일 섭취는 어떤가요?"
SHORT_TIMEOUT_S = 0.2


@pytest.fixture
async def envs(service_db: Path) -> AsyncIterator[GenerationEnvs]:
    async with GenerationEnvs(service_db) as factory:
        yield factory


@pytest.fixture
async def env(envs: GenerationEnvs) -> GenerationEnv:
    return envs()


@pytest.fixture
def runtime(env: GenerationEnv) -> AppRuntime:
    return env.runtime


@pytest.fixture
async def thread_id(runtime: AppRuntime) -> str:
    """NS07의 새 스레드(제목 없음)."""
    thread = await runtime.writer.run_write(
        lambda conn: thread_service.create_thread(conn, PATIENT, runtime.clock.now())
    )
    return thread.thread_id


def make_deps(
    runtime: AppRuntime,
    model: BaseChatModel | None = None,
    *,
    saver: BaseCheckpointSaver[Any] | None = None,
    patient_data: PatientDataPort | None = None,
    turn_timeout_s: float = TIMEOUT,
) -> ChatDeps:
    db = runtime.writer.db_path
    slot = CheckpointerSlot()
    slot.set(saver if saver is not None else InMemorySaver())
    return ChatDeps(
        runtime=runtime,
        db_path=db,
        model=model if model is not None else FakeChatModel(),
        patient_data=patient_data or SqlitePatientData(db, runtime, FakeNutritionEngine()),
        guideline_search=FakeGuidelineSearch(),
        busy=BusyThreads(),
        checkpointer=slot,
        turn_timeout_s=turn_timeout_s,
    )


async def ask(
    env: GenerationEnv, deps: ChatDeps, thread_id: str, question: str = FIRST_QUESTION
) -> list[ChatEvent]:
    """질문 하나를 돌려 끝까지 받은 이벤트를 돌려준다. 턴 태스크가 끝날 때까지 기다린다."""
    channel = start_turn(deps, patient_id=PATIENT, thread_id=thread_id, question=question)
    events = await collect(channel)
    await env.drain()
    return events


def thread_title(runtime: AppRuntime, thread_id: str) -> str | None:
    return run_in_db(
        runtime.writer.db_path,
        lambda conn: thread_service.get_thread(conn, thread_id),
        mode="read",
    ).title


async def stored(deps: ChatDeps, thread_id: str) -> list[BaseMessage]:
    return await committed_messages(deps.checkpointer.get(), thread_config(thread_id))


def names(events: list[ChatEvent]) -> list[str]:
    return [event.name for event in events]


# ---- 정상 턴 ----


async def test_turn_ends_with_single_done_and_saves_first_title(
    env: GenerationEnv, runtime: AppRuntime, thread_id: str
) -> None:
    deps = make_deps(runtime)

    events = await ask(env, deps, thread_id)

    assert names(events).count("done") == 1
    assert events[-1] == ChatEvent("done", {"thread_id": thread_id})
    assert "error" not in names(events)
    assert "token" in names(events)
    assert thread_title(runtime, thread_id) == FIRST_TITLE
    assert deps.busy.is_running(thread_id) is False


async def test_second_question_keeps_title(
    env: GenerationEnv, runtime: AppRuntime, thread_id: str
) -> None:
    deps = make_deps(runtime)
    await ask(env, deps, thread_id)

    events = await ask(env, deps, thread_id, "두 번째 질문")

    assert events[-1].name == "done"
    assert thread_title(runtime, thread_id) == FIRST_TITLE
    humans = [m.text for m in await stored(deps, thread_id) if m.type == "human"]
    assert humans == [FIRST_QUESTION, "두 번째 질문"]


async def test_burst_of_tokens_does_not_overflow_fast_consumer(
    env: GenerationEnv, runtime: AppRuntime, thread_id: str
) -> None:
    count = chat.TURN_QUEUE_SIZE + 500
    deps = make_deps(runtime, BurstModel(count=count))
    channel = start_turn(deps, patient_id=PATIENT, thread_id=thread_id, question="많이")

    events = await collect(channel)

    assert channel.detached is False
    assert names(events).count("token") == count
    assert events[-1].name == "done"


# ---- 실패 분류 ----


def _raise_value_error(*args: Any, **kwargs: Any) -> Iterator[ChatEvent]:
    raise ValueError(f"변환 실패 {SECRET}")


def _fail_demo_date(*args: Any, **kwargs: Any) -> Any:
    raise LookupError(f"시연일 없음 {SECRET}")


Setup = Callable[[pytest.MonkeyPatch], dict[str, Any]]


def _timeout_case(patch: pytest.MonkeyPatch) -> dict[str, Any]:
    return {"model": HangingModel(), "turn_timeout_s": SHORT_TIMEOUT_S}


def _model_error_case(patch: pytest.MonkeyPatch) -> dict[str, Any]:
    return {"model": RaisingModel(error=RuntimeError(f"api down {SECRET}"))}


def _model_value_error_case(patch: pytest.MonkeyPatch) -> dict[str, Any]:
    return {"model": RaisingModel(error=ValueError(f"bad value {SECRET}"))}


def _tool_limit_case(patch: pytest.MonkeyPatch) -> dict[str, Any]:
    return {"model": EndlessToolModel()}


def _demo_date_case(patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(queries, "get_demo_date", _fail_demo_date)
    return {}


def _checkpointer_case(patch: pytest.MonkeyPatch) -> dict[str, Any]:
    saver = FailingSaver()

    def arm() -> None:
        saver.armed = True

    return {"model": HookedAnswerModel(hook=arm), "saver": saver}


def _conversion_case(patch: pytest.MonkeyPatch) -> dict[str, Any]:
    patch.setattr(stream_module, "_token", _raise_value_error)
    return {}


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        (_timeout_case, ErrorCode.TIMEOUT),
        (_model_error_case, ErrorCode.MODEL_ERROR),
        (_model_value_error_case, ErrorCode.MODEL_ERROR),
        (_tool_limit_case, ErrorCode.TOOL_LIMIT),
        (_demo_date_case, ErrorCode.INTERNAL_ERROR),
        (_checkpointer_case, ErrorCode.INTERNAL_ERROR),
        (_conversion_case, ErrorCode.INTERNAL_ERROR),
    ],
    ids=[
        "timeout",
        "model_error",
        "model_value_error",
        "tool_limit",
        "demo_date",
        "checkpointer_write",
        "event_conversion",
    ],
)
async def test_failure_sends_single_fixed_error(
    env: GenerationEnv,
    runtime: AppRuntime,
    thread_id: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    setup: Setup,
    code: ErrorCode,
) -> None:
    caplog.set_level(logging.INFO)
    deps = make_deps(runtime, **setup(monkeypatch))

    events = await ask(env, deps, thread_id)

    errors = [event for event in events if event.name == "error"]
    assert errors == [ChatEvent("error", error_payload(code))]
    assert events[-1] == errors[0]
    assert "done" not in names(events)
    assert all(SECRET not in event.to_json() for event in events)
    assert SECRET not in caplog.text
    assert thread_id in caplog.text  # 원인은 스레드 ID와 함께 남는다
    assert deps.busy.is_running(thread_id) is False


# ---- 복구 ----


async def test_timeout_during_tool_repairs_calls_and_next_question_completes(
    env: GenerationEnv, runtime: AppRuntime, thread_id: str
) -> None:
    db = runtime.writer.db_path
    hanging = HangingPatientData(SqlitePatientData(db, runtime, FakeNutritionEngine()))
    deps = make_deps(runtime, patient_data=hanging, turn_timeout_s=SHORT_TIMEOUT_S)

    events = await ask(env, deps, thread_id)

    assert hanging.entered.is_set()
    assert events[-1].data["code"] == ErrorCode.TIMEOUT.value
    messages = await stored(deps, thread_id)
    assert any(isinstance(m, AIMessage) and m.tool_calls for m in messages)
    assert dangling_call_ids(messages) == []

    hanging.hang = False
    next_deps = dataclasses.replace(deps, turn_timeout_s=TIMEOUT)
    assert (await ask(env, next_deps, thread_id, "다시 질문"))[-1].name == "done"


async def test_repair_failure_still_releases_and_finishes(
    env: GenerationEnv,
    runtime: AppRuntime,
    thread_id: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    real_repair = chat.repair_dangling_calls
    calls: list[int] = []

    async def flaky_repair(agent: Any, config: RunnableConfig) -> int:
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError(f"복구 실패 {SECRET}")
        return await real_repair(agent, config)

    monkeypatch.setattr(chat, "repair_dangling_calls", flaky_repair)
    deps = make_deps(runtime, RaisingModel(error=RuntimeError("down")))

    events = await ask(env, deps, thread_id)

    assert len(calls) == 2
    assert names(events) == ["error"]
    assert deps.busy.is_running(thread_id) is False
    repair_logs = [r.getMessage() for r in caplog.records if "복구 실패" in r.getMessage()]
    assert len(repair_logs) == 1
    assert "RuntimeError" in repair_logs[0]
    assert thread_id in repair_logs[0]
    assert SECRET not in caplog.text


# ---- 취소·분리 ----


async def test_cancelled_turn_ends_channel_without_terminal_event(
    env: GenerationEnv, runtime: AppRuntime, thread_id: str
) -> None:
    model = HangingModel()
    deps = make_deps(runtime, model)
    channel = start_turn(deps, patient_id=PATIENT, thread_id=thread_id, question="질문")
    await asyncio.wait_for(model.entered.wait(), TIMEOUT)

    (task,) = runtime.tasks.tasks
    task.cancel()
    events = await collect(channel)
    await env.drain()

    assert task.cancelled()
    assert "done" not in names(events)
    assert "error" not in names(events)
    assert deps.busy.is_running(thread_id) is False


async def test_cancel_before_first_step_releases_and_ends_channel(
    env: GenerationEnv, runtime: AppRuntime, thread_id: str
) -> None:
    deps = make_deps(runtime)
    channel = start_turn(deps, patient_id=PATIENT, thread_id=thread_id, question="질문")
    (task,) = runtime.tasks.tasks
    task.cancel()  # await 없이 바로 취소해 run_turn 본문이 시작되지 않게 한다

    events = await collect(channel)
    await env.drain()

    assert task.cancelled()
    assert events == []
    assert deps.busy.is_running(thread_id) is False
    assert thread_title(runtime, thread_id) is None


async def test_detached_channel_turn_still_records_answer(
    env: GenerationEnv, runtime: AppRuntime, thread_id: str
) -> None:
    deps = make_deps(runtime)
    channel = start_turn(deps, patient_id=PATIENT, thread_id=thread_id, question="질문")
    channel.detach()

    await env.drain()

    answers = [m.text for m in await stored(deps, thread_id) if isinstance(m, AIMessage)]
    assert any(text.startswith("[모의 응답]") for text in answers)
    assert channel.pending == 1  # 종료 표식만 남는다
    assert deps.busy.is_running(thread_id) is False


# ---- 추적 ----


async def test_tracing_is_off_at_model_call_even_if_env_enables_it(
    env: GenerationEnv, runtime: AppRuntime, thread_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in TRACING_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    # 회귀해 추적이 켜져도 외부로 나가지 않게, 닫힌 로컬 포트를 가리킨다.
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "http://127.0.0.1:9")
    monkeypatch.setenv("LANGSMITH_API_KEY", "test-key")
    get_env_var.cache_clear()
    assert tracing_is_enabled() is True
    seen: list[object] = []
    deps = make_deps(runtime, HookedAnswerModel(hook=lambda: seen.append(tracing_is_enabled())))

    events = await ask(env, deps, thread_id)

    assert events[-1].name == "done"
    assert seen == [False]


# ---- 예약 ----


async def test_start_turn_on_closed_runtime_raises_and_releases(
    env: GenerationEnv, runtime: AppRuntime, thread_id: str
) -> None:
    deps = make_deps(runtime)
    runtime.tasks.close()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(RuntimeClosedError):
            start_turn(deps, patient_id=PATIENT, thread_id=thread_id, question="질문")
        gc.collect()

    assert deps.busy.is_running(thread_id) is False
    assert not [w for w in caught if "never awaited" in str(w.message)]


async def test_start_turn_on_busy_thread_raises_without_spawning(
    env: GenerationEnv, runtime: AppRuntime, thread_id: str
) -> None:
    deps = make_deps(runtime)
    deps.busy.reserve(thread_id)

    with pytest.raises(chat.ThreadBusyError):
        start_turn(deps, patient_id=PATIENT, thread_id=thread_id, question="질문")

    assert runtime.tasks.tasks == frozenset()
    assert deps.busy.is_running(thread_id) is True
