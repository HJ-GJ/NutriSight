"""실제 모델 기술 위험 확인 (대화 스펙 3.9).

실행: `uv run python -m scripts.check_agent_risks [--model ID]`.

실제 Anthropic API를 부르는 수동 확인 스크립트다. 두 위험을 확인하고 마크다운 표를 표준 출력에 낸다.

- R1 구조화 출력: `build_card_agent`로 `R1_PATIENT_ID` 카드 1회 생성. 예외 없음·도구 호출 1회
  이상·`validate_generated_card` 통과면 통과.
- R2 thinking 왕복: `build_chat_agent`로 같은 스레드 3턴. 보낸 요청 본문을 메모리에 모아, 응답에서
  받은 서명 있는 thinking 블록이 뒤 요청에 같은 서명으로 다시 실리는지 본다. 미검증이면
  `effort=high`로 한 번 다시 실행한다. 서명은 받았지만 뒤 요청이 없어 다시 실릴 기회가 없으면
  (다시 실림 0) 미검증으로 본다.

모의 환자 데이터(`FakePatientData`·`FakeGuidelineSearch`·`InMemoryChatCards`)와 메모리 체크포인터만
쓰고 `var/`를 만들지 않는다. LangSmith 추적은 끈다. 키·서명·요청 본문은 출력하지 않는다.
종료 코드: 모두 통과 0, 실패 있음 1, 키 없음 2, 실패 없이 미검증 있음 3. 설정 오류, 모델에
전송을 넣을 수 없는 설정(`ANTHROPIC_PROXY` 등), 예상하지 못한 오류도 안내 후 1이다.
판정 순수 함수는 `scripts.agent_risk_judge`에 있다.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any

import anthropic
import httpx2
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langsmith import tracing_context
from pydantic import ValidationError

from app import wiring
from app.config import ConfigError, Settings
from app.recommender.agent.card_schema import CardOutput
from app.recommender.agent.graph import build_card_agent, build_chat_agent
from app.recommender.agent.history import checkpoint_messages
from app.recommender.agent.memory_cards import InMemoryChatCards
from app.recommender.agent.tools import PatientScope, build_patient_tools
from app.recommender.fake_guideline import FakeGuidelineSearch
from app.services.fake_patient_data import SUMMARY_ON, FakePatientData, default_cards
from app.services.item_rules import validate_generated_card
from scripts.agent_risk_judge import (
    EXIT_FAILED,
    EXIT_NO_KEY,
    CardRun,
    ThinkingRun,
    Verdict,
    count_thinking,
    exit_code,
    judge_card,
    judge_thinking,
)

# 섭취 기록과 active 카드가 있는 모의 환자(계획 D7: 스펙의 NS03 대신 NS01).
R1_PATIENT_ID = "NS01"
R2_PATIENT_ID = "NS01"
THREAD_ID = "thr_check_agent_risks"
RERUN_EFFORT = "high"
CARD_QUESTION = "이 환자의 추천 카드를 만들어 줘"
R2_QUESTIONS = (
    "이 환자의 최근 7일 섭취 요약을 알려 줘",
    "추천 카드에 단백질 보충 항목을 하나 추가해 줘",
    "방금 고친 카드에서 의료진이 확인할 점을 알려 줘",
)
PACKAGES = ("langchain", "langchain-anthropic", "langgraph", "anthropic")
NO_KEY_MESSAGE = (
    "ANTHROPIC_API_KEY가 없다. 환경 변수나 backend/.env에 키를 넣고 다시 실행하라. "
    "이 스크립트는 실제 API를 부른다"
)
# 모델 복사(`model_copy`)는 검증기를 다시 돌리지 않는다. 이 필드가 차 있으면 넣은 전송과 충돌하거나
# (프록시는) 조용히 무시되므로 실행하지 않는다(`tests/agent/payloads.py`의 `attach`와 같은 조건).
TRANSPORT_CONFLICTS = ("client", "async_client", "anthropic_proxy")
CACHED_CLIENTS = ("_client", "_async_client")
R1_NAME = "R1 구조화 출력"
R2_NAME = "R2 thinking 왕복"
HEADER = (
    "확인",
    "결과",
    "모델",
    "effort",
    "입력 토큰",
    "출력 토큰",
    "thinking 받음/다시 실림",
    "비고",
)


# ---------------------------------------------------------------- 실행


class RequestLog:
    """보낸 요청 본문을 메모리에 모은다(출력하지 않는다)."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    async def record(self, request: httpx2.Request) -> None:
        self.bodies.append(json.loads(await request.aread()))


class _AsyncOnlyTransport(httpx2.BaseTransport):
    """동기 경로로는 요청을 보내지 않는다(기록되지 않은 요청을 막는다)."""

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("확인 스크립트는 비동기 클라이언트만 쓴다")


@dataclass(frozen=True)
class Row:
    name: str
    verdict: Verdict
    effort: str
    input_tokens: int
    output_tokens: int
    received: int
    resent: int
    note: str


class TransportConflictError(Exception):
    """모델에 요청 기록 전송을 넣을 수 없다. 메시지는 충돌한 필드 이름뿐이다."""


def _real_model(settings: Settings, effort: str) -> ChatAnthropic:
    """`AGENT_MODELS["real"]` 모델. 키가 없으면 `ConfigError`, 전송 충돌이면
    `TransportConflictError`."""
    model = wiring.AGENT_MODELS["real"](
        settings.model_copy(update={"agent": "real", "agent_effort": effort})
    )
    assert isinstance(model, ChatAnthropic)
    conflicts = [name for name in TRANSPORT_CONFLICTS if getattr(model, name) is not None]
    conflicts += sorted(set(CACHED_CLIENTS).intersection(vars(model)))
    if conflicts:
        raise TransportConflictError(", ".join(conflicts))
    return model


@asynccontextmanager
async def _recorded_model(
    settings: Settings, effort: str, transport: httpx2.AsyncBaseTransport | None, log: RequestLog
) -> AsyncIterator[ChatAnthropic]:
    """요청 기록 훅을 단 비동기 클라이언트와 막힌 동기 클라이언트를 넣은 모델. 끝나면 둘 다 닫는다.

    `transport`는 테스트가 모의 전송을 넣는 자리다. 없으면 SDK 기본 전송(실제 네트워크)을 쓴다.
    """
    model = _real_model(settings, effort)
    options: dict[str, Any] = {"event_hooks": {"request": [log.record]}}
    if transport is not None:
        options["transport"] = transport
    async_client = anthropic.DefaultAsyncHttpxClient(**options)
    sync_client = httpx2.Client(transport=_AsyncOnlyTransport())
    try:
        yield model.model_copy(
            update={"http_async_client": async_client, "http_client": sync_client}
        )
    finally:
        sync_client.close()
        await async_client.aclose()


def _scope(
    patient_id: str, patient_data: FakePatientData, cards: InMemoryChatCards
) -> PatientScope:
    return PatientScope(
        patient_id=patient_id,
        thread_id=THREAD_ID,
        on=SUMMARY_ON,
        patient_data=patient_data,
        guideline_search=FakeGuidelineSearch(),
        cards=cards,
    )


def _error_kind(err: Exception) -> str:
    """예외 종류(와 원인 체인의 HTTP 상태 코드)만. 예외 문자열에는 요청 본문이 섞일 수 있다."""
    cause = err.__cause__
    kind = f"{type(err).__name__}({type(cause).__name__})" if cause else type(err).__name__
    current: BaseException | None = err
    while current is not None:
        status = getattr(current, "status_code", None)
        if isinstance(status, int):
            return f"{kind} HTTP {status}"
        current = current.__cause__
    return kind


def _ai(messages: Iterable[BaseMessage]) -> list[AIMessage]:
    return [message for message in messages if isinstance(message, AIMessage)]


def _received_thinking(messages: Sequence[BaseMessage]) -> tuple[tuple[int, str], ...]:
    return tuple(
        (position, block["signature"])
        for position, message in enumerate(_ai(messages))
        if isinstance(message.content, list)
        for block in message.content
        if isinstance(block, dict) and block.get("type") == "thinking" and block.get("signature")
    )


def _usage(messages: Sequence[BaseMessage]) -> tuple[int, int]:
    usages = [message.usage_metadata for message in _ai(messages) if message.usage_metadata]
    return sum(u["input_tokens"] for u in usages), sum(u["output_tokens"] for u in usages)


def _card_problem(output: object) -> str | None:
    if output is None:
        return "구조화 출력 없음"
    try:
        card = output.to_generated_card() if isinstance(output, CardOutput) else output
        validate_generated_card(card)
    except ValueError:
        return "카드 검증 실패"
    return None


def _row(
    name: str,
    verdict: Verdict,
    effort: str,
    messages: Sequence[BaseMessage],
    log: RequestLog,
    notes: Sequence[str],
) -> Row:
    received, resent, _ = count_thinking(_received_thinking(messages), log.bodies)
    tokens_in, tokens_out = _usage(messages)
    return Row(name, verdict, effort, tokens_in, tokens_out, received, resent, ", ".join(notes))


async def run_card(settings: Settings, transport: httpx2.AsyncBaseTransport | None) -> Row:
    """R1을 한 번 돌려 판정한다."""
    log = RequestLog()
    scope = _scope(
        R1_PATIENT_ID,
        FakePatientData(),
        InMemoryChatCards(R1_PATIENT_ID, THREAD_ID, default_cards()),
    )
    messages: list[BaseMessage] = []
    error = invalid = None
    try:
        async with (
            _recorded_model(settings, settings.agent_effort, transport, log) as model,
            asyncio.timeout(settings.agent_turn_timeout_s),
        ):
            state = await build_card_agent(model, scope).ainvoke(
                {"messages": [HumanMessage(CARD_QUESTION)]}
            )
        messages = list(state["messages"])
        invalid = _card_problem(state.get("structured_response"))
    except TransportConflictError:
        raise
    except Exception as err:  # 판정용: 예외 종류를 R1 실패로 기록한다
        error = _error_kind(err)
    run = CardRun(error, sum(len(m.tool_calls) for m in _ai(messages)), invalid)
    notes = [run.error or "", "도구 호출 없음" if run.tool_calls == 0 else "", run.invalid or ""]
    return _row(
        R1_NAME, judge_card(run), settings.agent_effort, messages, log, [n for n in notes if n]
    )


async def run_thinking(
    settings: Settings, effort: str, transport: httpx2.AsyncBaseTransport | None, name: str
) -> Row:
    """R2를 한 번 돌려 판정한다. 턴마다 도구·그래프를 새로 만들고 체크포인터는 같이 쓴다."""
    log = RequestLog()
    saver = InMemorySaver()
    patient_data = FakePatientData()
    cards = InMemoryChatCards(R2_PATIENT_ID, THREAD_ID, default_cards())
    config: RunnableConfig = {"configurable": {"thread_id": THREAD_ID}}
    answered: list[bool] = []
    error: str | None = None
    try:
        async with _recorded_model(settings, effort, transport, log) as model:
            for question in R2_QUESTIONS:
                tools = build_patient_tools(_scope(R2_PATIENT_ID, patient_data, cards))
                agent = build_chat_agent(model, tools, saver)
                earlier = len(await _committed(saver, config))
                async with asyncio.timeout(settings.agent_turn_timeout_s):
                    await agent.ainvoke({"messages": [HumanMessage(question)]}, config)
                turn = _ai((await _committed(saver, config))[earlier:])
                answered.append(bool(turn) and bool(turn[-1].text.strip()))
    except TransportConflictError:
        raise
    except Exception as err:  # 판정용: 예외 종류를 R2 실패로 기록한다
        error = _error_kind(err)
    messages = await _committed(saver, config)
    received, resent, missing = count_thinking(_received_thinking(messages), log.bodies)
    run = ThinkingRun(error, len(R2_QUESTIONS), tuple(answered), received, resent, missing)
    return _row(name, judge_thinking(run), effort, messages, log, _thinking_notes(run))


async def _committed(saver: InMemorySaver, config: RunnableConfig) -> list[BaseMessage]:
    saved = await saver.aget_tuple(config)
    return checkpoint_messages(saved) if saved else []


def _thinking_notes(run: ThinkingRun) -> list[str]:
    notes = [run.error] if run.error else []
    if not all(run.answered) or len(run.answered) < len(R2_QUESTIONS):
        notes.append(f"답변 있는 턴 {sum(run.answered)}/{len(R2_QUESTIONS)}")
    if run.missing:
        notes.append(f"서명 빠짐·달라짐 {run.missing}건")
    if run.received == 0:
        notes.append("thinking 없음")
    elif run.resent == 0:
        notes.append("다시 실린 thinking 없음")
    return notes


async def run_all(
    settings: Settings, transport: httpx2.AsyncBaseTransport | None
) -> tuple[list[Row], list[Verdict]]:
    """R1 → R2(미검증이면 `effort=high` 재실행 1회). 표 행과 최종 판정(R1, 마지막 R2)."""
    card = await run_card(settings, transport)
    rows = [card, await run_thinking(settings, settings.agent_effort, transport, R2_NAME)]
    if rows[-1].verdict is Verdict.UNVERIFIED:
        rows.append(await run_thinking(settings, RERUN_EFFORT, transport, f"{R2_NAME} (재실행)"))
    return rows, [card.verdict, rows[-1].verdict]


# ---------------------------------------------------------------- 출력


def render_report(model_id: str, rows: Sequence[Row]) -> str:
    """#6에 붙일 수 있는 마크다운. 키·서명·요청 본문은 넣지 않는다."""
    packages = ", ".join(f"{name} {version(name)}" for name in PACKAGES)
    lines = [
        "## 대화 에이전트 기술 위험 확인",
        "",
        f"- 패키지: {packages}",
        "",
        "| " + " | ".join(HEADER) + " |",
        "|" + "|".join(" --- " for _ in HEADER) + "|",
    ]
    for row in rows:
        cells = (
            row.name,
            row.verdict.value,
            model_id,
            row.effort,
            str(row.input_tokens),
            str(row.output_tokens),
            f"{row.received}/{row.resent}",
            row.note,
        )
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.check_agent_risks",
        description="실제 모델로 구조화 출력(R1)과 thinking 왕복(R2)을 확인한다. 실제 API를 쓴다.",
    )
    parser.add_argument(
        "--model", metavar="ID", default=None, help="모델 ID. 기본은 설정 AGENT_MODEL"
    )
    return parser


def _check(args: argparse.Namespace, transport: httpx2.AsyncBaseTransport | None) -> int:
    settings = Settings()
    if args.model:
        settings = settings.model_copy(update={"agent_model": args.model})
    try:
        _real_model(settings, settings.agent_effort)
    except ConfigError:
        print(NO_KEY_MESSAGE, file=sys.stderr)
        return EXIT_NO_KEY
    with tracing_context(enabled=False):
        rows, final = asyncio.run(run_all(settings, transport))
    print(render_report(settings.agent_model, rows))
    return exit_code(final)


def main(
    argv: list[str] | None = None, *, transport: httpx2.AsyncBaseTransport | None = None
) -> int:
    """두 확인을 돌려 표를 출력하고 종료 코드를 돌려준다. `transport`는 테스트용 주입 지점이다.

    예외 문자열에는 키·요청 본문이 섞일 수 있어 traceback 대신 필드 이름·예외 종류만 알린다.
    """
    args = _build_parser().parse_args(argv)
    try:
        return _check(args, transport)
    except ValidationError as err:
        fields = ", ".join(".".join(str(part) for part in error["loc"]) for error in err.errors())
        print(f"설정 값이 잘못됐다: {fields}", file=sys.stderr)
    except TransportConflictError as err:
        print(
            f"모델에 요청 기록 전송을 넣을 수 없는 설정이다({err}). "
            "ANTHROPIC_PROXY 등을 지우고 다시 실행하라",
            file=sys.stderr,
        )
    except Exception as err:  # 예상하지 못한 오류: 문자열 대신 종류만 알리고 실패로 끝낸다
        print(f"확인을 마치지 못했다: {type(err).__name__}", file=sys.stderr)
    return EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
