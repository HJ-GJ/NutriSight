"""LLM 없이 도구를 부르는 `FakeChatModel` (대화 스펙 3.7).

상태가 없다. 마지막 `HumanMessage`의 문구와 그 뒤 도구 결과만으로 다음 응답을 정한다.
모델은 같은 응답에 함께 부른 도구의 결과를 보지 못하므로 한 응답에서 도구를 하나만 부른다.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable, Sequence
from functools import partial
from typing import Any

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.messages.tool import tool_call_chunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import BaseTool
from pydantic import Field

from app.recommender.agent.card_schema import DRAFT_ITEMS_MAX, DraftItem
from app.recommender.agent.tools import DRAFT_TOOL, QUERY_MAX, SEARCH_TOOL, SUMMARY_TOOL
from app.recommender.retrieval_guard import RetrievalStatus
from app.services.ports import PrescriptionType, RecommendationStatus

ANSWER_PREFIX = "[모의 응답] "
SUMMARY_DAYS = 7
FOLLOWUP_ITEM_ID = "chat_followup"

_EDIT_WORDS = ("수정", "추가")
_EVIDENCE_WORDS = ("근거", "가이드라인")
_WORD = re.compile(r"\S+\s*")  # 어절과 뒤따르는 공백. 이으면 원문이다

_NEW_FOLLOWUP: dict[str, Any] = {
    "item_id": FOLLOWUP_ITEM_ID,
    "type": PrescriptionType.MONITORING_REVIEW.value,
    "title": "대화에서 추가한 재평가",
    "detail": "대화 요청으로 추가한 모의 항목입니다.",
    "duration_days": None,
    "review_date": None,
    "evidence": [],
}
_UPDATED_DETAIL = "대화 요청으로 설명을 갱신한 모의 항목입니다."

_SUMMARY_FAILED = "섭취 요약과 카드를 조회하지 못했습니다."
_TOO_MANY = (
    f"카드 항목이 {DRAFT_ITEMS_MAX}개를 넘게 되어 대화로 고치지 않았습니다. 화면에서 고쳐 주세요."
)
_NO_CARD = "현재 추천 카드가 없어 수정하지 않았습니다. 새 카드는 대화로 만들 수 없습니다."
_DRAFT_FAILED = "추천 카드를 수정하지 못했습니다."
_DRAFT_FAILURES: dict[str, str] = {
    "card_not_read": "현재 카드를 먼저 조회하지 않아 수정하지 않았습니다.",
    "no_editable_card": "고칠 수 있는 추천 카드가 없어 수정하지 않았습니다.",
    "too_many_items": _TOO_MANY,
    "card_changed": "카드가 그사이 바뀌어 수정하지 않았습니다. 확인한 뒤 다시 요청해 주세요.",
    "doctor_item_removed": "의사가 추가한 항목은 대화로 지울 수 없어 수정하지 않았습니다.",
    "invalid_items": "항목 값이 규칙에 맞지 않아 수정하지 않았습니다.",
    "internal_error": "도구 실행 중 오류가 나서 카드를 수정하지 못했습니다.",
}
_HELD = "확인된 가이드라인 근거가 없어 답변을 보류합니다. 의료진 확인이 필요합니다."
_QUERY_CUT = f" 질문 앞 {QUERY_MAX}자로 검색했습니다."

Payload = dict[str, Any]  # 도구가 모델에 준 JSON 본문
Results = dict[str, Payload | None]  # 이번 질문 뒤 도구별 마지막 결과. `None`은 읽을 수 없는 결과
Call = tuple[str, dict[str, Any]]  # (도구 이름, 인자)
Reply = str | Call  # 답변 본문 또는 도구 호출 하나


def _payload(message: ToolMessage) -> Payload | None:
    """성공한 도구 결과의 JSON 본문. 인자 검증 실패나 JSON 객체가 아닌 결과는 `None`이다."""
    if message.status != "success":
        return None
    try:
        parsed = json.loads(message.text)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _current_turn(messages: Sequence[BaseMessage]) -> tuple[str, Results]:
    """마지막 질문 문구와 그 뒤의 도구 결과."""
    last = next(
        (
            index
            for index in range(len(messages) - 1, -1, -1)
            if isinstance(messages[index], HumanMessage)
        ),
        -1,
    )
    question = messages[last].text if last >= 0 else ""
    results = {
        message.name or "": _payload(message)
        for message in messages[last + 1 :]
        if isinstance(message, ToolMessage)
    }
    return question, results


def _edited_items(items: list[Payload]) -> list[Payload]:
    """`chat_followup`이 있으면 그 설명만 바꾸고, 없으면 끝에 더한 `DraftItem` 인자 전체."""
    kept = [{name: item[name] for name in DraftItem.model_fields} for item in items]
    if all(item["item_id"] != FOLLOWUP_ITEM_ID for item in kept):
        return [*kept, _NEW_FOLLOWUP]
    return [
        {**item, "detail": _UPDATED_DETAIL} if item["item_id"] == FOLLOWUP_ITEM_ID else item
        for item in kept
    ]


def _draft_reply(summary: Payload) -> Reply:
    """요약에서 본 카드로 수정 도구를 부르거나, 부를 수 없는 까닭을 답한다."""
    card = summary.get("card")
    if card is None:
        return _NO_CARD
    if card["status"] != RecommendationStatus.ACTIVE.value:
        return f"현재 추천 카드가 {card['status']} 상태라 수정하지 않았습니다."
    edited = _edited_items(card["items"])
    if len(edited) > DRAFT_ITEMS_MAX:
        return _TOO_MANY
    return DRAFT_TOOL, {"items": edited}


def _with_summary(results: Results, then: Callable[[Payload], Reply]) -> Reply:
    """요약을 안 봤으면 요약 도구를 부르고, 실패면 그렇게 답하고, 봤으면 `then`에 넘긴다."""
    if SUMMARY_TOOL not in results:
        return SUMMARY_TOOL, {"days": SUMMARY_DAYS}
    summary = results[SUMMARY_TOOL]
    if summary is None or summary.get("ok") is False:
        return _SUMMARY_FAILED
    return then(summary)


def _edit_reply(results: Results) -> Reply:
    if DRAFT_TOOL in results:
        draft = results[DRAFT_TOOL]
        if draft is None or draft.get("ok") is not True:
            return _DRAFT_FAILURES.get((draft or {}).get("reason", ""), _DRAFT_FAILED)
        count = len(draft["items"])
        return f"추천 카드 초안을 수정했습니다(항목 {count}개). 확정은 화면에서 해 주세요."
    return _with_summary(results, _draft_reply)


def _evidence_reply(question: str, results: Results) -> Reply:
    if SEARCH_TOOL not in results:
        return SEARCH_TOOL, {"query": question[:QUERY_MAX]}
    found = results[SEARCH_TOOL] or {}
    cut = _QUERY_CUT if len(question) > QUERY_MAX else ""
    if found.get("status") != RetrievalStatus.FOUND.value:
        return _HELD + cut
    sources = ", ".join(f"{hit['doc_id']} {hit['section']}" for hit in found["hits"])
    return f"관련 가이드라인 근거: {sources}." + cut


def _intake_answer(summary: Payload) -> Reply:
    """요약의 경고 수준과 기록 일수를 넣은 고정 문장."""
    alert = summary.get("alert")
    level = alert["level"] if alert else "판정 없음"
    recorded = sum(day["recorded_meals"] > 0 for day in summary.get("daily", []))
    return f"최근 {SUMMARY_DAYS}일 경고 수준은 {level}이고 섭취가 기록된 날은 {recorded}일입니다."


def _summary_reply(results: Results) -> Reply:
    return _with_summary(results, _intake_answer)


def _branch(question: str) -> Callable[[Results], Reply]:
    """질문 문구로 분기를 고른다. 수정·추가가 근거·가이드라인보다 먼저다."""
    if any(word in question for word in _EDIT_WORDS):
        return _edit_reply
    if any(word in question for word in _EVIDENCE_WORDS):
        return partial(_evidence_reply, question)
    return _summary_reply


def _respond(messages: Sequence[BaseMessage]) -> AIMessage:
    question, results = _current_turn(messages)
    reply = _branch(question)(results)
    if isinstance(reply, str):
        return AIMessage(ANSWER_PREFIX + reply)
    name, args = reply
    # 대화는 뒤에 덧붙기만 하므로 system을 뺀 메시지 수가 스레드 안에서 겹치지 않는다.
    position = sum(not isinstance(message, SystemMessage) for message in messages)
    call = {"type": "tool_call", "id": f"fake_call_{position}", "name": name, "args": args}
    return AIMessage("", tool_calls=[call])


def _chunks(message: AIMessage) -> list[AIMessageChunk]:
    """답변은 어절 단위, 도구 호출은 한 조각."""
    if message.tool_calls:
        calls = [
            tool_call_chunk(
                name=call["name"],
                args=json.dumps(call["args"], ensure_ascii=False),
                id=call["id"],
                index=index,
            )
            for index, call in enumerate(message.tool_calls)
        ]
        return [AIMessageChunk(content="", tool_call_chunks=calls)]
    return [AIMessageChunk(content=word) for word in _WORD.findall(message.text)]


class FakeChatModel(BaseChatModel):
    """입력 메시지만으로 도구 호출과 고정 문장을 정하는 채팅 모델."""

    token_delay_s: float = Field(default=0.0, ge=0)  # 답변 조각 사이 대기

    @property
    def _llm_type(self) -> str:
        return "nutrisight-fake"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> FakeChatModel:
        """도구 정의를 쓰지 않으므로 자신을 돌려준다."""
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=_respond(messages))])

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        for index, chunk in enumerate(_chunks(_respond(messages))):
            if index:
                await asyncio.sleep(self.token_delay_s)
            yield ChatGenerationChunk(message=chunk)
