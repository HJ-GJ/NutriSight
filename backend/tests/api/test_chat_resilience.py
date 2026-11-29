"""대화 중단 내성 통합 테스트 (대화 스펙 2절 G5, 3.6 예약과 실행·앱 종료·복구).

실제 앱(lifespan·체크포인터·쓰기 실행기)을 테스트 루프에서 돌린다(`running_app`). 끊김과 읽지
않는 소비자는 ASGI 메시지를 직접 다루는 `AsgiCall`(`SendGate`로 `send`를 멈춘다)로, 끝나는
스트림은 `httpx.AsyncClient`로 보낸다. 모델과 환자 데이터는 `wiring` 등록부에 테스트 구현을
넣어 앱 생성 경로로 들어가게 한다. 멈춤은 `asyncio.Event`로 표시하고 기다림은 `TIMEOUT` 상한을
둔다. 시간 초과는 서비스 테스트와 같이 짧은 턴 상한(`SHORT_TIMEOUT_S`) 안에서 끝나지 않는 도구로
만든다.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from app import wiring
from app.config import Settings
from app.recommender.agent.events import ErrorCode
from app.recommender.agent.history import INTERRUPTED_RESULT
from app.services.chat import TURN_QUEUE_SIZE
from app.services.runtime import AppRuntime
from tests.agent.support import SUMMARY_TOOL, error_payload
from tests.api.asgi_call import AsgiCall, SendGate
from tests.api.chat_support import (
    PausingModel,
    RecordingModel,
    Sse,
    ask,
    create_thread,
    get_messages,
    install_model,
    messages_url,
    parse_sse,
    post_message,
)
from tests.api.pipeline_support import running_app
from tests.jobs.support import TIMEOUT
from tests.services.chat_turn_support import BurstModel, HangingPatientData, dangling_call_ids

PATIENT = "NS01"
FIRST = "최근 섭취는 어떤가요?"
NEXT = "다시 최근 섭취를 알려 주세요"
# 시간 초과 테스트의 턴 상한(초). 턴 안의 마감은 앱 밖에서 당길 수 없어(`run_turn`의 지역
# `asyncio.timeout`) 실제 경과로 만료시킨다. 도구에 들어가기 전(제목 저장·시연일 읽기·그래프 생성·
# 첫 모델 호출)에 상한이 지나면 도구가 멈추지 않은 채 끝나 테스트가 깨지므로, 부하가 있어도 그
# 준비 구간보다 넉넉히 길게 둔다. 도구 안에서는 끝없이 멈추므로 값이 길어도 결과는 같다.
SHORT_TIMEOUT_S = 1.0


@pytest.fixture
def hanging_ports(monkeypatch: pytest.MonkeyPatch) -> list[HangingPatientData]:
    """앱마다 SQLite 환자 데이터를 감싼 `HangingPatientData`를 만들어 쓰게 한다(처음엔 멈추지 않음).

    만든 순서대로 목록에 쌓인다. 재시작한 앱은 새 포트를 받는다.
    """
    built: list[HangingPatientData] = []
    real = wiring.PATIENT_DATA_PORTS["sqlite"]

    def build(settings: Settings, runtime: AppRuntime) -> HangingPatientData:
        port = HangingPatientData(real(settings, runtime))
        port.hang = False
        built.append(port)
        return port

    monkeypatch.setitem(wiring.PATIENT_DATA_PORTS, "hanging", build)
    monkeypatch.setenv("PATIENT_DATA", "hanging")
    return built


def question_call(thread_id: str, text: str, gate: SendGate | None = None) -> AsgiCall:
    payload = json.dumps({"text": text}, ensure_ascii=False).encode()
    return AsgiCall.post_json(messages_url(thread_id), payload, gate=gate)


async def expect_started(call: AsgiCall) -> None:
    start = await call.next_message()
    assert start["type"] == "http.response.start"
    assert start["status"] == 200


def terminal_events(events: list[Sse]) -> list[str]:
    return [e.event for e in events if e.event in {"done", "error"}]


def error_event(code: ErrorCode) -> Sse:
    return Sse("error", error_payload(code))


def assert_answered_history(model: RecordingModel, question: str) -> list[BaseMessage]:
    """`question` 턴의 모든 모델 입력에서 도구 호출마다 결과가 있다. 첫 입력을 돌려준다."""
    inputs = model.inputs_with(question)
    assert inputs
    for messages in inputs:
        assert dangling_call_ids(messages) == []
    return inputs[0]


def earlier_tool_calls(messages: list[BaseMessage]) -> list[str]:
    """앞 턴 모델 응답의 도구 호출 이름들."""
    return [call["name"] for m in messages if isinstance(m, AIMessage) for call in m.tool_calls]


def tool_results(messages: list[BaseMessage]) -> list[str]:
    return [str(m.content) for m in messages if isinstance(m, ToolMessage)]


# ---- 클라이언트 끊김 ----


async def test_disconnect_mid_stream_keeps_turn_running_and_records_answer(
    pipeline_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = PausingModel(words=["첫 ", "조각 ", "나머지 ", "답변"], before=1)
    install_model(monkeypatch, model)
    async with running_app() as api:
        thread_id = await create_thread(api, PATIENT)
        call = question_call(thread_id, FIRST)
        async with call.running(api.app) as task:
            await expect_started(call)
            body = await call.read_until(b"\r\n\r\n")
            await asyncio.wait_for(model.entered.wait(), TIMEOUT)

            call.disconnect()
            await asyncio.wait_for(task, TIMEOUT)
        during = await get_messages(api, thread_id)
        model.release.set()
        await api.drain()
        after = await get_messages(api, thread_id)

    assert [e.event for e in parse_sse(body.decode())] == ["token"]
    assert during["running"] is True
    assert after["running"] is False
    assert after["messages"] == [
        {"role": "user", "text": FIRST},
        {"role": "assistant", "text": model.answer},
    ]


# ---- 느린 소비자 ----


async def test_slow_consumer_overflow_ends_body_and_turn_still_records_answer(
    pipeline_db: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    model = BurstModel(count=TURN_QUEUE_SIZE + 500)
    full_answer = "".join(f"{index} " for index in range(model.count))
    install_model(monkeypatch, model)
    caplog.set_level(logging.WARNING, logger="app.services.chat")
    async with running_app() as api:
        thread_id = await create_thread(api, PATIENT)
        # 응답 시작과 첫 이벤트만 보내고, 그 뒤 `send`는 풀어 줄 때까지 멈춘다.
        gate = SendGate(allow=2)
        call = question_call(thread_id, FIRST, gate)
        async with call.running(api.app) as task:
            await asyncio.wait_for(gate.blocked.wait(), TIMEOUT)
            await api.drain()  # 소비자가 멈춘 채 턴이 끝까지 돈다
            overflowed = "대화 이벤트 큐가 가득 차" in caplog.text

            gate.release.set()
            await asyncio.wait_for(task, TIMEOUT)
        events = parse_sse(call.drain_body().decode())
        recorded = await get_messages(api, thread_id)
        next_events = await ask(api, thread_id, NEXT)

    assert overflowed
    # 보낸 첫 이벤트와, 멈춰 있던 `send`가 들고 있던 둘째 이벤트만 나간다. 넘침이 남은 이벤트를
    # 버리고 종료 표식을 넣었으므로 그 뒤로는 아무것도 없이 본문이 끝난다.
    assert events == [Sse("token", {"text": "0 "}), Sse("token", {"text": "1 "})]
    assert recorded["running"] is False
    assert recorded["messages"] == [
        {"role": "user", "text": FIRST},
        {"role": "assistant", "text": full_answer},
    ]
    assert terminal_events(next_events) == ["done"]


# ---- 시간 초과·모델 예외 뒤 다음 질문 ----


async def test_timeout_during_tool_leaves_every_call_answered_for_next_question(
    pipeline_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    hanging_ports: list[HangingPatientData],
) -> None:
    monkeypatch.setenv("AGENT_TURN_TIMEOUT_S", str(SHORT_TIMEOUT_S))
    model = RecordingModel()
    install_model(monkeypatch, model)
    async with running_app() as api:
        thread_id = await create_thread(api, PATIENT)
        (port,) = hanging_ports
        port.hang = True

        response = await post_message(api, thread_id, {"text": FIRST})
        assert port.entered.is_set()
        port.hang = False
        api.app.state.chat_deps = dataclasses.replace(api.chat_deps, turn_timeout_s=TIMEOUT)
        await ask(api, thread_id, NEXT)

    assert terminal_events(parse_sse(response.text)) == ["error"]
    assert parse_sse(response.text)[-1] == error_event(ErrorCode.TIMEOUT)
    first_input = assert_answered_history(model, NEXT)
    assert earlier_tool_calls(first_input) == [SUMMARY_TOOL]
    assert INTERRUPTED_RESULT in tool_results(first_input)


async def test_model_error_leaves_every_call_answered_for_next_question(
    pipeline_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 첫 호출은 요약 도구를 부르고, 도구 결과를 받은 두 번째 호출이 실패한다.
    model = RecordingModel(fail_on_call=2)
    install_model(monkeypatch, model)
    async with running_app() as api:
        thread_id = await create_thread(api, PATIENT)

        response = await post_message(api, thread_id, {"text": FIRST})
        await ask(api, thread_id, NEXT)

    assert terminal_events(parse_sse(response.text)) == ["error"]
    assert parse_sse(response.text)[-1] == error_event(ErrorCode.MODEL_ERROR)
    first_input = assert_answered_history(model, NEXT)
    assert earlier_tool_calls(first_input) == [SUMMARY_TOOL]


# ---- 앱 종료 뒤 재시작 ----


async def test_shutdown_during_tool_then_restart_recovers_next_question(
    pipeline_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    hanging_ports: list[HangingPatientData],
) -> None:
    model = RecordingModel()
    install_model(monkeypatch, model)
    task: asyncio.Future[None] | None = None
    try:
        async with running_app() as api:
            thread_id = await create_thread(api, PATIENT)
            hanging_ports[0].hang = True
            call = question_call(thread_id, FIRST)
            task = call.start(api.app)
            await expect_started(call)
            await asyncio.wait_for(hanging_ports[0].entered.wait(), TIMEOUT)
        # 앱 종료가 턴을 취소하면 채널이 끝나 응답도 끝난다(턴은 종료 이벤트를 내지 않는다).
        await asyncio.wait_for(task, TIMEOUT)
        first_events = parse_sse(call.drain_body().decode())
    finally:
        if task is not None:
            await call.stop(task)

    async with running_app() as restarted:
        events = await ask(restarted, thread_id, NEXT)
        recorded = await get_messages(restarted, thread_id)

    assert terminal_events(first_events) == []
    assert len(hanging_ports) == 2
    assert events[-1].event == "done"
    first_input = assert_answered_history(model, NEXT)
    assert earlier_tool_calls(first_input) == [SUMMARY_TOOL]
    assert INTERRUPTED_RESULT in tool_results(first_input)
    assert recorded["running"] is False
    assert [m["text"] for m in recorded["messages"] if m["role"] == "user"] == [FIRST, NEXT]


# ---- 같은 스레드 동시 질문 ----


async def test_concurrent_questions_on_same_thread_one_runs_other_is_409(
    pipeline_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = PausingModel(words=["하나의 ", "답변"])
    install_model(monkeypatch, model)
    async with running_app() as api:
        thread_id = await create_thread(api, PATIENT)
        sends = [
            asyncio.ensure_future(post_message(api, thread_id, {"text": text}))
            for text in (FIRST, NEXT)
        ]
        try:
            # 턴은 모델에서 멈춰 있으므로 먼저 끝나는 쪽은 거절된 요청이다.
            finished, _ = await asyncio.wait(
                sends, timeout=TIMEOUT, return_when=asyncio.FIRST_COMPLETED
            )
            assert len(finished) == 1
            rejected = finished.pop().result()
            await asyncio.wait_for(model.entered.wait(), TIMEOUT)
            model.release.set()
            responses = await asyncio.wait_for(asyncio.gather(*sends), TIMEOUT)
        finally:
            # 시간 초과·단언 실패로 나가도 남은 요청을 앱 종료 전에 거둔다.
            for send in sends:
                send.cancel()
            await asyncio.gather(*sends, return_exceptions=True)
        recorded = await get_messages(api, thread_id)

    assert rejected.status_code == 409
    assert rejected.json() == {"detail": "thread_busy"}
    assert sorted(r.status_code for r in responses) == [200, 409]
    (accepted,) = [r for r in responses if r.status_code == 200]
    assert terminal_events(parse_sse(accepted.text)) == ["done"]
    assert [m["role"] for m in recorded["messages"]] == ["user", "assistant"]
