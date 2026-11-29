"""대화 스트림 이벤트 `ChatEvent`와 생성자 (대화 스펙 3.6 이벤트 변환 표).

`token`·`tool_start`·`tool_end`·`card_updated`는 스트림 변환(`stream.py`)이, `done`·`error`는
턴 실행이 낸다. `error`의 `message`는 코드별 고정 문장이며 예외 문자열·요청 본문을 넣지 않는다.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

EventName = Literal["token", "tool_start", "tool_end", "card_updated", "done", "error"]


class ErrorCode(StrEnum):
    """`error` 이벤트의 `code` 값."""

    TIMEOUT = "timeout"
    TOOL_LIMIT = "tool_limit"
    MODEL_ERROR = "model_error"
    INTERNAL_ERROR = "internal_error"


ERROR_MESSAGES: Mapping[ErrorCode, str] = MappingProxyType(
    {
        ErrorCode.TIMEOUT: "응답 시간이 초과되었습니다. 다시 질문해 주세요.",
        ErrorCode.TOOL_LIMIT: "도구 호출 횟수 상한에 도달해 답변을 마치지 못했습니다.",
        ErrorCode.MODEL_ERROR: "모델 호출 중 오류가 발생했습니다. 잠시 뒤 다시 질문해 주세요.",
        ErrorCode.INTERNAL_ERROR: "서버 내부 오류로 답변을 마치지 못했습니다.",
    }
)


@dataclass(frozen=True)
class ChatEvent:
    """대화 SSE 이벤트 하나. `data`는 JSON으로 바꿀 수 있는 값만 담고 `to_json()`으로 바꾼다."""

    name: EventName
    data: Mapping[str, object]

    def __post_init__(self) -> None:
        # 만든 뒤 원본 dict를 바꿔도 이벤트 값이 바뀌지 않도록 읽기 전용 복사본으로 둔다.
        object.__setattr__(self, "data", MappingProxyType(dict(self.data)))

    def to_json(self) -> str:
        """SSE `data` 줄에 넣을 JSON 문자열. 한글은 이스케이프하지 않는다."""
        return json.dumps(dict(self.data), ensure_ascii=False)


def token(text: str) -> ChatEvent:
    return ChatEvent("token", {"text": text})


def tool_start(tool: str, call_id: str) -> ChatEvent:
    return ChatEvent("tool_start", {"tool": tool, "call_id": call_id})


def tool_end(tool: str, call_id: str, *, ok: bool, summary: str) -> ChatEvent:
    return ChatEvent("tool_end", {"tool": tool, "call_id": call_id, "ok": ok, "summary": summary})


def card_updated(recommendation_id: str) -> ChatEvent:
    return ChatEvent("card_updated", {"recommendation_id": recommendation_id})


def done(thread_id: str) -> ChatEvent:
    return ChatEvent("done", {"thread_id": thread_id})


def error(code: ErrorCode) -> ChatEvent:
    """코드별 고정 문장을 담은 `error` 이벤트."""
    return ChatEvent("error", {"code": code.value, "message": ERROR_MESSAGES[code]})
