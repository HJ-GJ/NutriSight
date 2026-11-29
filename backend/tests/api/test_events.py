"""`GET /api/events` SSE 테스트 (스펙 3.8, G8).

이벤트 생성기(`event_stream`)는 테스트 루프에 묶은 버스로 직접 돌려 직렬화·넘침·끊김을 본다.
라우트는 lifespan을 돌린 앱에 ASGI 메시지를 직접 보내(`tests/api/asgi_call.py`) 응답 머리·본문
조각·끊김을 본다(`httpx.ASGITransport`는 응답 본문을 끝까지 모으므로 끝나지 않는 스트림에 쓸 수
없다).
기다림은 모두 `TIMEOUT` 상한을 둔다.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sse_starlette.event import ensure_bytes

from app.api.events import PING_INTERVAL_S, event_source_response, event_stream
from app.events.bus import SUBSCRIBER_QUEUE_SIZE, Event, EventBus
from app.services.meals import PHOTO_STATUS_CHANGED_EVENT
from tests.api.asgi_call import AsgiCall
from tests.api.pipeline_support import running_app
from tests.jobs.support import TIMEOUT

SEP = "\r\n"

PHOTO_EVENT_DATA: dict[str, object] = {
    "photo_id": "P-1",
    "kind": "post",
    "patient_id": "NS01",
    "meal_plan_id": "2026-12-05_breakfast",
    "meal_order_id": "NS01_2026-12-05_breakfast",
    "status": "queued",
    "stage": None,
    "outcome": None,
    "at": "2026-12-05T08:00:00+09:00",
}


@pytest.fixture
async def bus() -> EventBus:
    event_bus = EventBus()
    event_bus.bind_loop(asyncio.get_running_loop())
    return event_bus


async def _wait_subscribers(bus: EventBus, expected: int) -> None:
    async with asyncio.timeout(TIMEOUT):
        while bus.subscriber_count != expected:
            await asyncio.sleep(0)


def _lines(chunk: bytes) -> list[str]:
    return chunk.decode("utf-8").split(SEP)


# 생성기 ---------------------------------------------------------------------


async def test_stream_serializes_photo_event_without_id(bus: EventBus) -> None:
    stream = event_stream(bus)
    first = asyncio.ensure_future(anext(stream))
    await _wait_subscribers(bus, 1)

    bus.publish(Event(PHOTO_STATUS_CHANGED_EVENT, {**PHOTO_EVENT_DATA, "note": "대기"}))
    item = await asyncio.wait_for(first, TIMEOUT)
    lines = _lines(ensure_bytes(item, SEP))

    assert lines[0] == f"event: {PHOTO_STATUS_CHANGED_EVENT}"
    assert lines[1].startswith("data: ")
    assert json.loads(lines[1].removeprefix("data: ")) == {**PHOTO_EVENT_DATA, "note": "대기"}
    assert "대기" in lines[1]  # ensure_ascii=False
    assert not any(line.startswith("id:") for line in lines)
    await stream.aclose()
    assert bus.subscriber_count == 0


async def test_stream_ends_on_subscriber_overflow(bus: EventBus) -> None:
    stream = event_stream(bus)
    first = asyncio.ensure_future(anext(stream))
    await _wait_subscribers(bus, 1)

    for index in range(SUBSCRIBER_QUEUE_SIZE + 1):
        bus.publish(Event(PHOTO_STATUS_CHANGED_EVENT, {**PHOTO_EVENT_DATA, "photo_id": index}))
    received = [await asyncio.wait_for(first, TIMEOUT)]
    async with asyncio.timeout(TIMEOUT):
        received.extend([item async for item in stream])

    # 발행 101건이 워커 깨우기보다 먼저 전달되므로 큐에 찬 100건만 나오고 101번째가 넘친다.
    assert len(received) == SUBSCRIBER_QUEUE_SIZE
    assert bus.subscriber_count == 0


async def test_stream_unsubscribes_when_consumer_is_cancelled(bus: EventBus) -> None:
    async def consume(stream: AsyncIterator[dict[str, str]]) -> None:
        async for _ in stream:
            pass

    task = asyncio.ensure_future(consume(event_stream(bus)))
    await _wait_subscribers(bus, 1)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, TIMEOUT)
    assert bus.subscriber_count == 0


# 응답 설정 -------------------------------------------------------------------


def test_response_pings_every_15_seconds_with_comment() -> None:
    response = event_source_response(EventBus())

    assert PING_INTERVAL_S == 15
    assert response.ping_interval == 15
    assert response.ping_message_factory is not None
    assert ensure_bytes(response.ping_message_factory(), response.sep) == b": ping\r\n\r\n"


# 라우트 ---------------------------------------------------------------------


async def test_route_streams_bus_events_and_unsubscribes_on_disconnect(pipeline_db: Path) -> None:
    async with running_app() as api:
        bus = api.runtime.bus
        call = AsgiCall("/api/events")
        task = call.start(api.app)
        try:
            start = await call.next_message()
            assert start["type"] == "http.response.start"
            assert start["status"] == 200
            headers = dict(start["headers"])
            assert headers[b"content-type"].startswith(b"text/event-stream")

            await _wait_subscribers(bus, 1)
            bus.publish(Event(PHOTO_STATUS_CHANGED_EVENT, PHOTO_EVENT_DATA))
            body = await call.read_until(b"\r\n\r\n")
            lines = _lines(body)
            assert lines[0] == f"event: {PHOTO_STATUS_CHANGED_EVENT}"
            assert json.loads(lines[1].removeprefix("data: ")) == PHOTO_EVENT_DATA
            assert not any(line.startswith("id:") for line in lines)
        finally:
            # 단언이 실패해도 스트림 태스크가 lifespan 종료 뒤까지 남지 않도록 끊는다.
            call.disconnect()
            await asyncio.wait_for(task, TIMEOUT)
        assert bus.subscriber_count == 0
