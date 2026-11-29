"""실제 모델 기술 위험 확인 스크립트(`scripts.check_agent_risks`) 테스트 (스펙 3.9, Story 15).

네트워크를 쓰지 않는다. 스크립트 `main`에 Story 9의 모의 Messages API(`MockAnthropic`) 전송을
넣어 R1(카드 구조화 출력)과 R2(같은 스레드 3턴의 thinking 왕복)를 돌린다. 응답은 요청 순서대로
R1 → R2 → (미검증이면) R2 재실행 순서로 소비된다.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage

from app.config import Settings
from app.recommender.agent.tools import SUMMARY_TOOL
from scripts import agent_risk_judge as judge
from scripts import check_agent_risks as cli
from tests.agent.conftest import disable_tracing
from tests.agent.payloads import (
    MockAnthropic,
    Reply,
    error_reply,
    request_thinking,
    text,
    text_reply,
    thinking,
    tool_reply,
    tool_use,
)

FAKE_KEY = "sk-test-KEYMARK-not-real"
SIG = "SIGMARK"  # 모든 모의 서명에 넣는 표식. 출력에 나오면 안 된다
MODEL_ID = "claude-mock-check"
CARD_ITEM: dict[str, Any] = {
    "item_id": "rx1",
    "type": "food_fortification",
    "title": "식사 강화 7일",
    "detail": "단백질 반찬 강화",
    "duration_days": 7,
    "review_date": "2026-12-03",
    "evidence": [{"doc_id": "kdris-2020", "section": "3.2"}],
}
VALID_CARD = json.dumps({"items": [CARD_ITEM], "cautions": []}, ensure_ascii=False)
EMPTY_CARD = json.dumps({"items": [], "cautions": []}, ensure_ascii=False)


def sig(name: str) -> str:
    return f"{SIG}-{name}"


def read_summary(name: str) -> Reply:
    return tool_reply(sig(name), (f"toolu_{name}", SUMMARY_TOOL, {"days": 7}))


R1_PASS = (read_summary("r1a"), text_reply(sig("r1b"), VALID_CARD))
R1_NO_TOOL = (text_reply(sig("r1a"), VALID_CARD),)
R1_EMPTY_ITEMS = (read_summary("r1a"), text_reply(sig("r1b"), EMPTY_CARD))
# 요약 질문(조회 → 답) → 카드 수정 요청(조회 → 답) → 후속 질문(답). 서명 5개, 앞 4개가 다시 실린다.
R2_PASS = (
    read_summary("t1a"),
    text_reply(sig("t1b"), "최근 7일 섭취는 기준 미달입니다"),
    read_summary("t2a"),
    text_reply(sig("t2b"), "카드를 확인했습니다"),
    text_reply(sig("t3a"), "의료진 확인이 필요합니다"),
)
# thinking이 한 번도 오지 않는 R2 (adaptive thinking 생략).
R2_NO_THINKING = (
    Reply((tool_use("toolu_n1", SUMMARY_TOOL, {"days": 7}),), stop_reason="tool_use"),
    Reply((text("요약"),)),
    Reply((text("수정"),)),
    Reply((text("후속"),)),
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """추적을 끄고, 키를 가짜 값으로, `VAR_DIR`를 아직 없는 `tmp_path/var`로 둔다."""
    disable_tracing(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    var_dir = tmp_path / "var"
    monkeypatch.setenv("VAR_DIR", str(var_dir))
    return var_dir


def run_cli(
    replies: Sequence[Reply], argv: Sequence[str] = ("--model", MODEL_ID)
) -> tuple[int, MockAnthropic]:
    mock = MockAnthropic(replies)
    code = cli.main(list(argv), transport=httpx2.MockTransport(mock.handle))
    return code, mock


def table_rows(out: str) -> dict[str, list[str]]:
    """마크다운 표의 데이터 행을 첫 칸(확인 이름) → 칸 목록으로 돌려준다."""
    rows: dict[str, list[str]] = {}
    for line in out.splitlines():
        if not line.startswith("|") or set(line) <= {"|", "-", " "}:
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        rows[cells[0]] = cells
    return rows


def verdicts(out: str) -> dict[str, str]:
    return {name: cells[1] for name, cells in table_rows(out).items() if name != "확인"}


# ---------------------------------------------------------------- 키 없음


def test_missing_key_exits_2_with_guidance(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    mock = MockAnthropic([])

    code = cli.main([], transport=httpx2.MockTransport(mock.handle))

    assert code == judge.EXIT_NO_KEY == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert mock.raw == []


# ---------------------------------------------------------------- 종료 코드


def test_all_pass_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    code, mock = run_cli(R1_PASS + R2_PASS)

    assert code == judge.EXIT_OK == 0
    assert verdicts(capsys.readouterr().out) == {
        "R1 구조화 출력": "통과",
        "R2 thinking 왕복": "통과",
    }
    assert len(mock.raw) == len(R1_PASS) + len(R2_PASS)
    assert {body["model"] for body in mock.bodies} == {MODEL_ID}


@pytest.mark.parametrize(
    ("r1", "note"),
    [(R1_NO_TOOL, "도구 호출 없음"), (R1_EMPTY_ITEMS, "카드 검증 실패")],
    ids=["no-tool-call", "empty-items"],
)
def test_r1_failure_exits_1(
    r1: tuple[Reply, ...], note: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _ = run_cli(r1 + R2_PASS)

    assert code == judge.EXIT_FAILED == 1
    row = table_rows(capsys.readouterr().out)["R1 구조화 출력"]
    assert row[1] == "실패"
    assert row[7] == note  # 예외가 아니라 그 판정 조건 하나로 실패했다


def test_api_error_400_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    code, mock = run_cli(R1_PASS + (error_reply(400),))

    assert code == judge.EXIT_FAILED
    out = capsys.readouterr().out
    assert verdicts(out)["R2 thinking 왕복"] == "실패"
    assert "ModelCallError" in out
    assert "HTTP 400" in out
    assert len(mock.raw) == len(R1_PASS) + 1  # 400 뒤 턴을 잇지 않는다


def _drop_signature(block: dict[str, Any]) -> dict[str, Any] | None:
    return None


def _change_signature(block: dict[str, Any]) -> dict[str, Any] | None:
    return {**block, "signature": "changed"}


@pytest.mark.parametrize("tamper", [_drop_signature, _change_signature], ids=["dropped", "changed"])
def test_signature_missing_or_changed_in_later_request_exits_1(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tamper: Callable[[dict[str, Any]], dict[str, Any] | None],
) -> None:
    # 라이브러리가 앞 응답의 서명 하나(`t1b`)를 뒤 요청에서 빠뜨리거나 바꾼 상황을 흉내 낸다.
    original = ChatAnthropic._get_request_payload

    def tampered(self: ChatAnthropic, *args: Any, **kwargs: Any) -> dict[str, Any]:
        payload = original(self, *args, **kwargs)
        messages = []
        for message in payload["messages"]:
            content = message["content"]
            if isinstance(content, list):
                content = [
                    changed
                    for block in content
                    for changed in (
                        [tamper(block)] if block.get("signature") == sig("t1b") else [block]
                    )
                    if changed is not None
                ]
            messages.append({**message, "content": content})
        return {**payload, "messages": messages}

    monkeypatch.setattr(ChatAnthropic, "_get_request_payload", tampered)

    code, _ = run_cli(R1_PASS + R2_PASS)

    assert code == judge.EXIT_FAILED
    row = table_rows(capsys.readouterr().out)["R2 thinking 왕복"]
    assert row[1] == "실패"
    # `t1b`(assistant 위치 1)가 실려야 할 뒤 요청 3개(2턴 2개·3턴 1개) 모두에서 어긋났다.
    assert row[7] == "서명 빠짐·달라짐 3건"


def test_turn_without_answer_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    silent_last = Reply((thinking("생각", sig("t3a")),))

    code, _ = run_cli(R1_PASS + R2_PASS[:-1] + (silent_last,))

    assert code == judge.EXIT_FAILED
    row = table_rows(capsys.readouterr().out)["R2 thinking 왕복"]
    assert row[1] == "실패"
    assert row[7] == "답변 있는 턴 2/3"


def test_no_thinking_reruns_once_with_high_effort_then_exits_3(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, mock = run_cli(R1_PASS + R2_NO_THINKING + R2_NO_THINKING)

    assert code == judge.EXIT_UNVERIFIED == 3
    assert len(mock.raw) == len(R1_PASS) + 2 * len(R2_NO_THINKING)
    efforts = [body["output_config"]["effort"] for body in mock.bodies]
    first_r2 = len(R1_PASS)
    rerun = first_r2 + len(R2_NO_THINKING)
    assert set(efforts[:rerun]) == {"medium"}
    assert set(efforts[rerun:]) == {"high"}
    rows = table_rows(capsys.readouterr().out)
    assert rows["R2 thinking 왕복"][1] == "미검증"
    assert rows["R2 thinking 왕복 (재실행)"][1] == "미검증"
    assert rows["R2 thinking 왕복 (재실행)"][3] == "high"


def test_thinking_only_in_last_response_is_unverified_then_reruns_and_exits_3(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 서명은 받았지만 마지막 응답이라 다시 실릴 뒤 요청이 없다 → 미검증(스펙 해석).
    last_only = R2_NO_THINKING[:-1] + (text_reply(sig("last"), "후속"),)

    code, mock = run_cli(R1_PASS + last_only + last_only)

    assert code == judge.EXIT_UNVERIFIED
    assert len(mock.raw) == len(R1_PASS) + 2 * len(last_only)
    assert mock.bodies[-1]["output_config"]["effort"] == "high"
    rows = table_rows(capsys.readouterr().out)
    for name in ("R2 thinking 왕복", "R2 thinking 왕복 (재실행)"):
        assert rows[name][1] == "미검증"
        assert rows[name][6:8] == ["1/0", "다시 실린 thinking 없음"]


def test_rerun_that_passes_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    code, _ = run_cli(R1_PASS + R2_NO_THINKING + R2_PASS)

    assert code == judge.EXIT_OK
    assert verdicts(capsys.readouterr().out)["R2 thinking 왕복 (재실행)"] == "통과"


def test_failure_with_unverified_exits_1() -> None:
    code, _ = run_cli(R1_NO_TOOL + R2_NO_THINKING + R2_NO_THINKING)

    assert code == judge.EXIT_FAILED


# ---------------------------------------------------------------- 출력 표


def test_output_reports_run_facts_without_secrets(capsys: pytest.CaptureFixture[str]) -> None:
    code, mock = run_cli(R1_PASS + R2_PASS)

    captured = capsys.readouterr()
    out = captured.out
    assert code == judge.EXIT_OK
    rows = table_rows(out)
    assert rows["확인"] == [
        "확인",
        "결과",
        "모델",
        "effort",
        "입력 토큰",
        "출력 토큰",
        "thinking 받음/다시 실림",
        "비고",
    ]
    # 모의 응답 usage는 응답마다 입력 10·출력 5다.
    assert rows["R1 구조화 출력"][2:7] == [MODEL_ID, "medium", "20", "10", "2/1"]
    assert rows["R2 thinking 왕복"][2:7] == [MODEL_ID, "medium", "50", "25", "5/4"]
    for package in ("langchain", "langchain-anthropic", "langgraph", "anthropic"):
        assert f"{package} {version(package)}" in out
    for secret in (FAKE_KEY, SIG, "toolu_"):
        assert secret not in captured.out + captured.err
    # 요청 본문(질문·도구 결과)은 출력하지 않는다.
    for body in mock.bodies:
        first = body["messages"][0]["content"]
        question = first if isinstance(first, str) else first[0]["text"]
        assert question not in out
    assert request_thinking(mock.bodies[-1])  # 서명은 실제로 실려 갔다


def test_run_does_not_create_var_dir(isolated: Path) -> None:
    run_cli(R1_PASS + R2_PASS)

    assert not isolated.exists()


class _NoStructuredResponseAgent:
    """도구는 불렀지만 `structured_response`가 없는 상태를 내는 카드 그래프 대역."""

    async def ainvoke(self, state: dict[str, Any]) -> dict[str, Any]:
        call = {"type": "tool_call", "id": "call-1", "name": SUMMARY_TOOL, "args": {"days": 7}}
        return {"messages": [AIMessage("", tool_calls=[call])]}


def test_missing_structured_response_is_named_in_note(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "build_card_agent", lambda model, scope: _NoStructuredResponseAgent())

    code, _ = run_cli(R2_PASS)

    assert code == judge.EXIT_FAILED
    row = table_rows(capsys.readouterr().out)["R1 구조화 출력"]
    assert row[1] == "실패"
    assert row[7] == "구조화 출력 없음"


# ---------------------------------------------------------------- 실행 전 차단·오류 안내


def test_sync_client_path_is_blocked() -> None:
    # 동기 경로로 부르면 요청이 모의 API에도 닿지 않고 실패한다(기록되지 않은 요청 차단).
    mock = MockAnthropic([text_reply(sig("s"), "답")])
    settings = Settings(_env_file=None, anthropic_api_key=FAKE_KEY)

    async def invoke_sync() -> BaseException:
        transport = httpx2.MockTransport(mock.handle)
        async with cli._recorded_model(settings, "medium", transport, cli.RequestLog()) as model:
            with pytest.raises(anthropic.APIConnectionError) as caught:
                model.invoke("안녕")
        return caught.value

    error: BaseException | None = asyncio.run(invoke_sync())
    causes: list[BaseException] = []
    while error is not None:
        causes.append(error)
        error = error.__cause__ or error.__context__
    assert any(isinstance(cause, RuntimeError) for cause in causes)
    assert mock.raw == []


def test_transport_conflict_exits_1_before_any_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ANTHROPIC_PROXY", "http://proxy.invalid:1")

    code, mock = run_cli([])

    assert code == judge.EXIT_FAILED
    err = capsys.readouterr().err
    assert "anthropic_proxy" in err
    assert "proxy.invalid" not in err
    assert mock.raw == []


def test_invalid_setting_names_only_the_field(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENT_EFFORT", "extreme-VALUEMARK")

    code, mock = run_cli([])

    assert code == judge.EXIT_FAILED
    err = capsys.readouterr().err
    assert "agent_effort" in err
    assert "VALUEMARK" not in err
    assert "Traceback" not in err
    assert mock.raw == []


def test_unexpected_error_reports_only_its_kind(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def missing(name: str) -> str:
        raise PackageNotFoundError(f"{name}-DETAILMARK")

    monkeypatch.setattr(cli, "version", missing)

    code, _ = run_cli(R1_PASS + R2_PASS)

    assert code == judge.EXIT_FAILED
    err = capsys.readouterr().err
    assert "PackageNotFoundError" in err
    assert "DETAILMARK" not in err
    assert "Traceback" not in err
