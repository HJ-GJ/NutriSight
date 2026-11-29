"""이벤트 라우터: `GET /api/events` SSE (스펙 3.8).

`sse-starlette`의 `EventSourceResponse`를 쓴다. FastAPI 내장 SSE는 연결이 열려 있으면 서버 종료가
멈추지만, `sse-starlette`는 uvicorn 종료 신호에 스트림을 끝낸다(스펙 4절).

- 연결마다 버스를 구독하고 이벤트마다 `event: <name>`·`data: <JSON>`을 보낸다. `id`는 보내지
  않는다(재전송 없음). 데이터 JSON은 한글을 그대로 둔다(`ensure_ascii=False`).
- 15초마다 주석 `: ping`을 보낸다.
- 구독자 큐가 넘치면(`SubscriptionOverflowError`) 스트림을 끝낸다. 브라우저 `EventSource`가 다시
  연결하고 화면이 `open`마다 다시 읽는다.
- 클라이언트가 끊으면 생성기가 취소되고 `async with` 블록을 나가며 구독이 풀린다.
- SSE는 OpenAPI 스키마에 넣지 않는다(화면은 이벤트 이름·타입을 손으로 둔다).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request
from sse_starlette import EventSourceResponse, ServerSentEvent

from app.events.bus import EventBus, SubscriptionOverflowError

PING_INTERVAL_S = 15
PING_COMMENT = "ping"

router = APIRouter(prefix="/api", tags=["events"])


def ping_message() -> ServerSentEvent:
    """keepalive 주석 `: ping`."""
    return ServerSentEvent(comment=PING_COMMENT)


async def event_stream(bus: EventBus) -> AsyncIterator[dict[str, str]]:
    """버스 이벤트를 `{"event": name, "data": JSON 문자열}`로 낸다. 넘치면 끝난다."""
    async with bus.subscribe() as events:
        try:
            async for event in events:
                yield {
                    "event": event.name,
                    "data": json.dumps(dict(event.data), ensure_ascii=False),
                }
        except SubscriptionOverflowError:
            return


def sse_response(stream: AsyncIterator[dict[str, str]]) -> EventSourceResponse:
    """`{"event", "data"}` dict를 내는 `stream`의 SSE 응답(15초 주석 ping, `id` 없음).

    시스템 SSE와 대화 질문 SSE가 함께 쓴다. `data`는 호출자가 JSON 문자열로 만들어 넘긴다.
    """
    return EventSourceResponse(stream, ping=PING_INTERVAL_S, ping_message_factory=ping_message)


def event_source_response(bus: EventBus) -> EventSourceResponse:
    """`bus`를 구독하는 SSE 응답(15초 주석 ping)."""
    return sse_response(event_stream(bus))


@router.get("/events", include_in_schema=False)
async def get_events(request: Request) -> EventSourceResponse:
    """사진·섭취·경고·추천 이벤트 스트림."""
    return event_source_response(request.app.state.runtime.bus)
