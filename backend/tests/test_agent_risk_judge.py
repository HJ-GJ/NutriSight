"""기술 위험 확인 판정 순수 함수(`scripts.agent_risk_judge`) 테스트 (스펙 3.9, Story 15)."""

from __future__ import annotations

from typing import Any

import pytest

from scripts import agent_risk_judge as judge

# ---------------------------------------------------------------- 순수 판정


@pytest.mark.parametrize(
    ("error", "tool_calls", "invalid", "expected"),
    [
        (None, 1, None, judge.Verdict.PASS),
        (None, 0, None, judge.Verdict.FAIL),
        (None, 2, "카드 검증 실패", judge.Verdict.FAIL),
        ("ModelCallError", 1, None, judge.Verdict.FAIL),
    ],
)
def test_judge_card(
    error: str | None, tool_calls: int, invalid: str | None, expected: judge.Verdict
) -> None:
    run = judge.CardRun(error=error, tool_calls=tool_calls, invalid=invalid)

    assert judge.judge_card(run) is expected


def _thinking_run(**changes: Any) -> judge.ThinkingRun:
    base: dict[str, Any] = {
        "error": None,
        "expected_turns": 3,
        "answered": (True, True, True),
        "received": 3,
        "resent": 2,
        "missing": 0,
    }
    return judge.ThinkingRun(**{**base, **changes})


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, judge.Verdict.PASS),
        ({"error": "BadRequestError"}, judge.Verdict.FAIL),
        ({"answered": (True, False, True)}, judge.Verdict.FAIL),
        ({"answered": (True,)}, judge.Verdict.FAIL),
        ({"missing": 1}, judge.Verdict.FAIL),
        ({"received": 0, "resent": 0}, judge.Verdict.UNVERIFIED),
        ({"received": 1, "resent": 0}, judge.Verdict.UNVERIFIED),
        ({"error": "BadRequestError", "received": 0, "resent": 0}, judge.Verdict.FAIL),
    ],
)
def test_judge_thinking(changes: dict[str, Any], expected: judge.Verdict) -> None:
    assert judge.judge_thinking(_thinking_run(**changes)) is expected


@pytest.mark.parametrize(
    ("verdicts_", "expected"),
    [
        ((judge.Verdict.PASS, judge.Verdict.PASS), 0),
        ((judge.Verdict.PASS, judge.Verdict.FAIL), 1),
        ((judge.Verdict.PASS, judge.Verdict.UNVERIFIED), 3),
        ((judge.Verdict.FAIL, judge.Verdict.UNVERIFIED), 1),
    ],
)
def test_exit_code(verdicts_: tuple[judge.Verdict, ...], expected: int) -> None:
    assert judge.exit_code(verdicts_) == expected


def test_count_thinking_checks_each_later_request_by_assistant_position() -> None:
    received = ((0, "a"), (1, "b"))  # (assistant 메시지 위치, 서명)
    later = {"messages": [_assistant("a"), {"role": "user", "content": "q"}, _assistant("b")]}
    dropped = {"messages": [_assistant(None), {"role": "user", "content": "q"}]}

    assert judge.count_thinking(received, [later]) == (2, 2, 0)
    assert judge.count_thinking(received, [later, dropped]) == (2, 2, 1)
    assert judge.count_thinking(received, [{"messages": []}]) == (2, 0, 0)


def _assistant(signature: str | None) -> dict[str, Any]:
    blocks: list[dict[str, Any]] = [{"type": "text", "text": "x"}]
    if signature is not None:
        blocks.insert(0, {"type": "thinking", "thinking": "t", "signature": signature})
    return {"role": "assistant", "content": blocks}
