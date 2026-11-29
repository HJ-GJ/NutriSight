"""대화 스레드 라우터 (대화 스펙 3.3: 스레드 목록·생성·지난 메시지).

목록·생성은 `def` 라우터다(FastAPI 스레드풀). 읽기는 요청 스레드에서 `read_db`로, 생성은
`write_db`(쓰기 실행기)로 실행하며 생성 시각은 쓰기 함수 안에서 시계를 읽어 정한다. 메시지 조회는
lifespan이 연 비동기 체크포인터를 읽으므로 `async def`이고, 스레드 존재 확인은 `read_db_async`로
스레드에 넘겨 이벤트 루프를 막지 않는다. 메시지는 체크포인트 순서대로 질문과 본문 있는 답변만
낸다(`visible_messages`). 체크포인트가 없으면 빈 대화다. 서비스 예외는 `http_errors`가 상태
코드로 바꾼다.

질문 보내기(`POST .../messages`)는 본문 검증(FastAPI) → 스레드 존재(`read_db_async`) → 실행 예약·
태스크 생성(`start_turn`) 순서로 확인하고, 셋 다 스트림을 열기 전에 HTTP 상태로 알린다(422·404·
409·503). 그 뒤 턴 이벤트를 SSE로 보낸다. 시스템 SSE와 같이 15초 주석 ping, `id` 없음, 한글을
그대로 둔 JSON이다. 생성기는 끝나거나 클라이언트가 끊겨 닫힐 때 자신의 `finally`에서 채널을
분리(`detach`)한다. 실행 태스크는 앱 소유라 연결과 무관하게 끝까지 돈다(스펙 3.6).
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Request, status
from langchain_core.runnables import RunnableConfig
from sse_starlette import EventSourceResponse

from app.api.deps import chat_deps, deps, read_db, read_db_async, write_db
from app.api.errors import SHUTTING_DOWN_DETAIL, http_errors
from app.api.events import sse_response
from app.api.schemas import MessageCreate, MessageOut, ThreadMessagesOut, ThreadOut
from app.recommender.agent.history import checkpoint_messages, visible_messages
from app.services.chat import TurnChannel, start_turn
from app.services.runtime import RuntimeClosedError
from app.services.threads import create_thread, get_thread, list_threads

router = APIRouter(prefix="/api", tags=["threads"])


@router.get("/patients/{patient_id}/threads")
def get_threads(request: Request, patient_id: str) -> list[ThreadOut]:
    """그 환자의 스레드, `created_at` 내림차순(같으면 ID 내림차순). 없는 환자 → 404."""
    rows = read_db(request, lambda conn: list_threads(conn, patient_id))
    return [ThreadOut.model_validate(row) for row in rows]


@router.post("/patients/{patient_id}/threads", status_code=status.HTTP_201_CREATED)
def post_thread(request: Request, patient_id: str) -> ThreadOut:
    """그 환자의 새 스레드를 제목 없이 만든다(본문 없음). 없는 환자 → 404."""
    clock = deps(request).runtime.clock
    row = write_db(request, lambda conn: create_thread(conn, patient_id, clock.now()))
    return ThreadOut.model_validate(row)


@router.get("/threads/{thread_id}/messages")
async def get_thread_messages(request: Request, thread_id: str) -> ThreadMessagesOut:
    """스레드의 지난 질문·답변과 실행 중 여부. 없는 스레드 → 404.

    `running`은 체크포인트를 읽기 전에 본다. 턴은 체크포인트를 쓴 뒤 예약을 풀므로
    `running=false`면 끝난 턴의 메시지가 모두 응답에 있다. 체크포인터가 열려 있지 않으면
    (lifespan 밖) `RuntimeError`로 500이다.
    """
    chat = chat_deps(request)
    thread = await read_db_async(request, lambda conn: get_thread(conn, thread_id))
    running = chat.busy.is_running(thread_id)
    config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    saved = await chat.checkpointer.get().aget_tuple(config)
    messages = visible_messages(checkpoint_messages(saved)) if saved is not None else []
    return ThreadMessagesOut(
        thread_id=thread.thread_id,
        patient_id=thread.patient_id,
        running=running,
        messages=[MessageOut.model_validate(message) for message in messages],
    )


async def _turn_stream(channel: TurnChannel) -> AsyncIterator[dict[str, str]]:
    """채널 이벤트를 `{"event": name, "data": JSON 문자열}`로 낸다. 닫힐 때 채널을 분리한다.

    분리는 생성기가 시작된 뒤에만 일어난다. 생성기가 한 번도 시작되지 않고 끊기면 `detach`되지
    않는다 — 예약은 태스크가 끝날 때 풀고 큐는 1,000 상한이라 메모리는 묶이지만, 넘침 WARNING이
    찍힐 수 있다.
    """
    try:
        async for event in channel.events():
            yield {"event": event.name, "data": event.to_json()}
    finally:
        channel.detach()


@router.post(
    "/threads/{thread_id}/messages",
    response_class=EventSourceResponse,
    responses={
        status.HTTP_200_OK: {
            "description": "턴 이벤트 스트림(token·tool_start·tool_end·card_updated·done·error)",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        }
    },
)
async def post_thread_message(
    request: Request, thread_id: str, body: MessageCreate
) -> EventSourceResponse:
    """질문을 보내 턴을 시작하고 이벤트를 SSE로 보낸다.

    없는 스레드 → 404, 실행 중 → 409(`thread_busy`), 종료 중 → 503, 본문 위반 → 422.
    """
    chat = chat_deps(request)
    thread = await read_db_async(request, lambda conn: get_thread(conn, thread_id))
    try:
        with http_errors():
            channel = start_turn(
                chat, patient_id=thread.patient_id, thread_id=thread_id, question=body.text
            )
    except RuntimeClosedError as err:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, SHUTTING_DOWN_DETAIL) from err
    return sse_response(_turn_stream(channel))
