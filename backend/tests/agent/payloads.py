"""실제 채팅 모델의 HTTP 전송을 모의 전송으로 바꿔 요청 본문을 모으는 도우미 (계획 Story 9).

`wiring.AGENT_MODELS["real"]`로 만든 `ChatAnthropic`의 비동기 클라이언트만 `httpx2.MockTransport`를
쓰는 `AsyncAnthropic`으로 바꾼다. 클라이언트 설정(키·`base_url`·재시도·헤더)은 모델이 만든 값을
그대로 쓰므로 실제 요청과 같은 경로로 본문이 만들어진다. 네트워크는 쓰지 않는다.

응답은 정해 둔 `Reply`를 요청 순서대로 낸다. 요청 본문의 `stream`이 참이면 SSE 스트림, 아니면 JSON
`Message`로 흉내 낸다. 응답이 모자라면 핸들러가 `AssertionError`를 내는데, SDK는 이를 연결 오류로
보고 `max_retries`(1)만큼 다시 보낸 뒤 `APIConnectionError`로 올린다. 그래서 `raw`에 요청이 하나 더
쌓인다. 동기 클라이언트도 같은 모의 전송으로 바꿔 어떤 경로로도 네트워크에 나가지 않게 한다.
전송 주입과 `base_url` 고정은 `test_payloads.py`가 확인한다.

`httpx2`는 직접 의존성이 아니라 `anthropic`(2.14.0)의 HTTP 백엔드로 들어온다. SDK를 올려 백엔드가
바뀌면 이 모듈의 import부터 깨지므로 그때 전송 주입 방식을 함께 고친다.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx2
from langchain_anthropic import ChatAnthropic

from app import wiring
from tests.support.settings import real_agent_settings

MOCK_MODEL_ID = "claude-mock"
Block = dict[str, Any]


@dataclass(frozen=True)
class Reply:
    """모의 응답 하나. `blocks`는 Anthropic 응답의 content 블록 전체 모양이다.

    `status`가 200이 아니면 블록 대신 API 오류 본문을 그 상태 코드로 낸다(`error_reply`).
    """

    blocks: tuple[Block, ...]
    stop_reason: str = "end_turn"
    status: int = 200


def error_reply(status: int) -> Reply:
    """API 오류 응답. 400은 SDK가 재시도하지 않고, 429·5xx는 `max_retries`만큼 다시 보낸다."""
    return Reply((), status=status)


def thinking(text: str, signature: str) -> Block:
    """서명 있는 thinking 블록."""
    return {"type": "thinking", "thinking": text, "signature": signature}


def text(value: str) -> Block:
    return {"type": "text", "text": value}


def tool_use(call_id: str, name: str, args: dict[str, Any]) -> Block:
    return {"type": "tool_use", "id": call_id, "name": name, "input": args}


def tool_reply(signature: str, *calls: tuple[str, str, dict[str, Any]]) -> Reply:
    """thinking 뒤에 도구 호출 `calls`(호출 ID, 도구 이름, 인자)를 내는 응답."""
    blocks = (thinking(f"생각 {signature}", signature),) + tuple(
        tool_use(call_id, name, args) for call_id, name, args in calls
    )
    return Reply(blocks, stop_reason="tool_use")


def text_reply(signature: str, answer: str) -> Reply:
    """thinking 뒤에 답변 본문을 내는 응답."""
    return Reply((thinking(f"생각 {signature}", signature), text(answer)))


USAGE: dict[str, int] = {"input_tokens": 10, "output_tokens": 5}


def _message(reply: Reply) -> dict[str, Any]:
    return {
        "id": "msg_mock",
        "type": "message",
        "role": "assistant",
        "model": MOCK_MODEL_ID,
        "content": list(reply.blocks),
        "stop_reason": reply.stop_reason,
        "stop_sequence": None,
        "usage": dict(USAGE),
    }


def _block_events(index: int, block: Block) -> Iterator[dict[str, Any]]:
    """블록 하나의 start·delta·stop 이벤트. 실제 API처럼 빈 블록으로 시작해 조각으로 채운다."""
    kind = block["type"]
    if kind == "thinking":
        start = {"type": "thinking", "thinking": "", "signature": ""}
        deltas = [
            {"type": "thinking_delta", "thinking": block["thinking"]},
            {"type": "signature_delta", "signature": block["signature"]},
        ]
    elif kind == "text":
        start = {"type": "text", "text": ""}
        deltas = [{"type": "text_delta", "text": block["text"]}]
    elif kind == "tool_use":
        start = {"type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}
        raw = json.dumps(block["input"], ensure_ascii=False)
        deltas = [{"type": "input_json_delta", "partial_json": raw}]
    else:
        raise ValueError(f"모의 응답이 지원하지 않는 블록: {kind}")
    yield {"type": "content_block_start", "index": index, "content_block": start}
    for delta in deltas:
        yield {"type": "content_block_delta", "index": index, "delta": delta}
    yield {"type": "content_block_stop", "index": index}


def _stream_events(reply: Reply) -> Iterator[dict[str, Any]]:
    yield {"type": "message_start", "message": {**_message(reply), "content": []}}
    for index, block in enumerate(reply.blocks):
        yield from _block_events(index, block)
    yield {
        "type": "message_delta",
        "delta": {"stop_reason": reply.stop_reason, "stop_sequence": None},
        "usage": {"output_tokens": USAGE["output_tokens"]},
    }
    yield {"type": "message_stop"}


def _sse(reply: Reply) -> bytes:
    lines = (
        f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
        for event in _stream_events(reply)
    )
    return "".join(lines).encode()


class MockAnthropic:
    """요청 본문을 모으고 `replies`를 차례로 돌려주는 모의 Messages API."""

    def __init__(self, replies: Iterable[Reply]) -> None:
        self._replies = list(replies)
        self.raw: list[bytes] = []  # 보낸 그대로의 요청 본문(바이트 검사용)
        self.urls: list[str] = []  # 요청 URL

    @property
    def bodies(self) -> list[dict[str, Any]]:
        """요청 본문 JSON. `raw`를 파싱한 값이다."""
        return [json.loads(raw) for raw in self.raw]

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        raw = request.read()
        body = json.loads(raw)
        self.raw.append(raw)
        self.urls.append(str(request.url))
        index = len(self.raw) - 1
        if index >= len(self._replies):
            raise AssertionError(f"모의 응답이 모자란다: {index + 1}번째 요청")
        reply = self._replies[index]
        if reply.status != 200:
            error = {"type": "invalid_request_error", "message": "모의 오류"}
            return httpx2.Response(reply.status, json={"type": "error", "error": error})
        if body.get("stream"):
            headers = {"content-type": "text/event-stream"}
            return httpx2.Response(200, headers=headers, content=_sse(reply))
        return httpx2.Response(200, json=_message(reply))


def attach(model: ChatAnthropic, mock: MockAnthropic) -> ChatAnthropic:
    """`model`을 복사해 비동기·동기 HTTP 클라이언트만 `mock`으로 보내는 클라이언트로 바꾼다.

    langchain-anthropic 1.7.13의 공개 필드 `http_client`·`http_async_client`(전송 주입 용도)를 쓴다.
    SDK 클라이언트는 이 HTTP 클라이언트 위에 모델의 `base_url`·키·재시도·헤더를 그대로 얹는다.
    `model_copy`는 검증기를 다시 돌리지 않으므로, 두 필드와 충돌하는 `client`·`async_client`·
    `anthropic_proxy`가 비어 있음을 먼저 확인한다(라이브러리 검증기와 같은 조건).
    """
    conflicts = {"client", "async_client", "anthropic_proxy"}
    assert all(getattr(model, name) is None for name in conflicts), "전송을 넣을 수 없는 모델"
    # SDK 클라이언트는 `cached_property`라 얕은 복사로 따라온다. 이미 만들어졌으면 실제 전송을 쓴다.
    cached = {"_client", "_async_client"}.intersection(vars(model))
    assert not cached, f"SDK 클라이언트가 이미 만들어진 모델: {sorted(cached)}"
    transport = httpx2.MockTransport(mock.handle)
    return model.model_copy(
        update={
            "http_client": httpx2.Client(transport=transport),
            "http_async_client": httpx2.AsyncClient(transport=transport),
        }
    )


def mocked_real_model(
    replies: Iterable[Reply], **settings: object
) -> tuple[ChatAnthropic, MockAnthropic]:
    """`AGENT_MODELS["real"]`로 만든 모델과, 그 요청을 받는 모의 API."""
    model = wiring.AGENT_MODELS["real"](real_agent_settings(**settings))
    assert isinstance(model, ChatAnthropic)
    mock = MockAnthropic(replies)
    return attach(model, mock), mock


# ---------------------------------------------------------------- 요청 본문 판정


def json_bytes(value: object) -> bytes:
    """JSON 값을 키 정렬 없이 구분자 고정으로 직렬화한 UTF-8 바이트.

    `json.loads`는 키 순서를 보존하므로 보낸 본문의 순서가 그대로 남는다. dict 비교와 달리 키
    순서가 바뀌어도 다르다고 본다.
    """
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def section_bytes(body: dict[str, Any], key: str) -> bytes:
    """요청 본문의 한 절(`system`·`tools` 등)의 `json_bytes`."""
    return json_bytes(body[key])


def body_text(body: dict[str, Any]) -> str:
    """본문 전체를 한글 그대로 직렬화한 문자열.

    설치된 SDK는 본문을 이스케이프 없는 UTF-8로 보낸다(`test_payloads.py`로 확인). 그래도 다시
    직렬화해 비교하면 원본의 이스케이프 여부와 무관하게 문자열 포함 여부를 볼 수 있다.
    """
    return json.dumps(body, ensure_ascii=False)


def reply_thinking(replies: Iterable[Reply]) -> list[Block]:
    """응답들에서 받은 thinking 블록(응답 순서)."""
    return [block for reply in replies for block in reply.blocks if block["type"] == "thinking"]


def request_thinking(body: dict[str, Any]) -> list[Block]:
    """요청 `messages`에 실린 thinking 블록."""
    return [
        block
        for message in body["messages"]
        if isinstance(message["content"], list)
        for block in message["content"]
        if block.get("type") == "thinking"
    ]


def unanswered_tool_uses(body: dict[str, Any]) -> list[str]:
    """바로 다음 user 메시지에 `tool_result`가 없는 `tool_use` ID."""
    messages = body["messages"]
    missing: list[str] = []
    for index, message in enumerate(messages):
        content = message["content"]
        if message["role"] != "assistant" or not isinstance(content, list):
            continue
        following = messages[index + 1]["content"] if index + 1 < len(messages) else []
        answered = {
            block.get("tool_use_id")
            for block in (following if isinstance(following, list) else [])
            if block.get("type") == "tool_result"
        }
        missing += [
            block["id"]
            for block in content
            if block.get("type") == "tool_use" and block["id"] not in answered
        ]
    return missing
