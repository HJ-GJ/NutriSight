"""기술 위험 확인 스크립트(`scripts.check_agent_risks`)의 순수 판정 함수 (대화 스펙 3.9).

입력은 실행에서 모은 관찰 값(예외 종류·도구 호출 수·thinking 블록 수 등)뿐이며 네트워크·모델을
쓰지 않는다. 종료 코드: 모두 통과 0, 실패 있음 1, 키 없음 2, 실패 없이 미검증 있음 3.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_NO_KEY = 2
EXIT_UNVERIFIED = 3


class Verdict(StrEnum):
    PASS = "통과"
    FAIL = "실패"
    UNVERIFIED = "미검증"


@dataclass(frozen=True)
class CardRun:
    """R1 한 번의 관찰. `error`·`invalid`는 예외 종류·고정 사유뿐이다(본문 없음)."""

    error: str | None
    tool_calls: int
    invalid: str | None


@dataclass(frozen=True)
class ThinkingRun:
    """R2 한 번의 관찰. `answered`는 끝난 턴마다 답변 본문이 있었는지다."""

    error: str | None
    expected_turns: int
    answered: tuple[bool, ...]
    received: int  # 응답에서 받은 서명 있는 thinking 블록 수
    resent: int  # 그중 뒤 요청에 같은 서명으로 다시 실린 수
    missing: int  # 뒤 요청이 있는데 빠지거나 서명이 달라진 경우의 수


def judge_card(run: CardRun) -> Verdict:
    """예외 없음·도구 호출 1회 이상·카드 검증 통과를 모두 만족해야 통과다."""
    ok = run.error is None and run.tool_calls >= 1 and run.invalid is None
    return Verdict.PASS if ok else Verdict.FAIL


def judge_thinking(run: ThinkingRun) -> Verdict:
    """스펙 3.9 R2 판정.

    오류·답변 없는 턴·서명 빠짐·달라짐은 실패다. 받은 블록이 없거나, 받았지만 뒤 요청이 없어
    다시 실릴 기회가 없었으면(다시 실린 수 0) 미검증이다.
    """
    answered_all = len(run.answered) == run.expected_turns and all(run.answered)
    if run.error is not None or not answered_all or run.missing:
        return Verdict.FAIL
    if run.received == 0 or run.resent == 0:
        return Verdict.UNVERIFIED
    return Verdict.PASS


def exit_code(verdicts: Iterable[Verdict]) -> int:
    """실패가 하나라도 있으면 1, 실패 없이 미검증이 있으면 3, 모두 통과면 0."""
    found = set(verdicts)
    if Verdict.FAIL in found:
        return EXIT_FAILED
    if Verdict.UNVERIFIED in found:
        return EXIT_UNVERIFIED
    return EXIT_OK


def _assistant_messages(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [message for message in body.get("messages", []) if message.get("role") == "assistant"]


def _signatures(message: dict[str, Any]) -> set[str]:
    content = message.get("content")
    blocks = content if isinstance(content, list) else []
    return {
        block["signature"]
        for block in blocks
        if block.get("type") == "thinking" and block.get("signature")
    }


def count_thinking(
    received: Sequence[tuple[int, str]], bodies: Sequence[dict[str, Any]]
) -> tuple[int, int, int]:
    """(받음, 다시 실림, 빠짐·달라짐) 수.

    `received`는 (응답 순서의 assistant 메시지 위치, 서명)이다. 요청 본문에 그 위치의 assistant
    메시지가 있으면 그 응답보다 뒤 요청이다. 재시도로 요청 수가 늘어도 위치로 짝을 맞춘다.
    빠짐·달라짐은 뒤 요청마다 센다.
    """
    resent: set[int] = set()
    missing = 0
    for body in bodies:
        assistants = _assistant_messages(body)
        for index, (position, signature) in enumerate(received):
            if position >= len(assistants):
                continue
            if signature in _signatures(assistants[position]):
                resent.add(index)
            else:
                missing += 1
    return len(received), len(resent), missing
