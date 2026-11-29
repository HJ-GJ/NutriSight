"""`FakeChatModel`의 질문 분기와 조각 출력 (대화 스펙 3.7).

질문 분기는 실제 그래프·도구로 확인한다. 도구가 내지 않는 결과 모양은 메시지를 직접 만들어 넣는다.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any

import pytest
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from app.recommender.agent import fake_model
from app.recommender.agent.fake_model import FOLLOWUP_ITEM_ID, FakeChatModel
from app.recommender.agent.tools import QUERY_MAX, PatientScope
from app.recommender.guideline_types import GuidelineHit
from app.services.fake_patient_data import (
    PATIENT_WITH_FAILED_ONLY,
    PATIENT_WITHOUT_CARD,
)
from app.services.ports import (
    AddedBy,
    DoctorItemRemovedError,
    PrescriptionType,
    RecommendationItem,
    StaleRecommendationError,
)
from tests.agent.support import (
    DRAFT_TOOL,
    SEARCH_TOOL,
    SUMMARY_TOOL,
    active_card,
    draft_args,
    make_scope,
    memory_cards,
    numbered_items,
    run_turn,
)
from tests.contracts.chat_cards import KEEP_ALL
from tests.storage.items import AGENT_ITEM

PREFIX = "[모의 응답]"
EDIT_QUESTION = "재평가 항목을 추가해 주세요"
FOLLOWUP = RecommendationItem(
    item_id="chat_followup",
    type=PrescriptionType.MONITORING_REVIEW,
    title="대화에서 추가한 재평가",
    detail="앞선 설명",
    duration_days=3,
    review_date=None,
    added_by=AddedBy.AGENT,
    evidence=(),
)


def _calls(messages: list[BaseMessage]) -> list[tuple[str, dict[str, Any]]]:
    return [
        (call["name"], call["args"])
        for message in messages
        if isinstance(message, AIMessage)
        for call in message.tool_calls
    ]


def _names(messages: list[BaseMessage]) -> list[str]:
    return [name for name, _ in _calls(messages)]


async def _ask(question: str, scope: PatientScope | None = None) -> list[BaseMessage]:
    return await run_turn(FakeChatModel(), scope or make_scope(), question)


def _reply(*messages: BaseMessage) -> AIMessage:
    message = FakeChatModel()._generate(list(messages)).generations[0].message
    assert isinstance(message, AIMessage)
    return message


def _tool_result(name: str, content: Any, status: Any = "success") -> ToolMessage:
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    return ToolMessage(text, tool_call_id="c1", name=name, status=status)


# ---- 질문 표 ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("카드를 수정해 주세요", [SUMMARY_TOOL, DRAFT_TOOL]),
        ("재평가를 추가해 주세요", [SUMMARY_TOOL, DRAFT_TOOL]),
        ("근거가 무엇인가요", [SEARCH_TOOL]),
        ("가이드라인을 찾아 주세요", [SEARCH_TOOL]),
        ("최근 섭취는 어떤가요", [SUMMARY_TOOL]),
        ("가이드라인 근거로 카드를 수정해 주세요", [SUMMARY_TOOL, DRAFT_TOOL]),
    ],
)
async def test_question_decides_tool_order_and_answer_prefix(
    question: str, expected: list[str]
) -> None:
    messages = await _ask(question)

    assert _names(messages) == expected
    assert isinstance(messages[-1], AIMessage)
    assert messages[-1].text.startswith(f"{PREFIX} ")


async def test_each_response_calls_at_most_one_tool() -> None:
    """요약과 초안을 한 응답에서 부르면 도구가 `card_not_read`로 거절한다."""
    messages = await _ask(EDIT_QUESTION)

    counts = [len(m.tool_calls) for m in messages if isinstance(m, AIMessage)]
    assert counts == [1, 1, 0]


async def test_summary_question_asks_seven_days_and_reports_alert_and_recorded_days() -> None:
    messages = await _ask("최근 섭취는 어떤가요")

    assert _calls(messages) == [(SUMMARY_TOOL, {"days": 7})]
    assert "caution" in messages[-1].text
    assert "4일" in messages[-1].text  # 11-20·24·25·26


async def test_summary_question_without_alert_says_so() -> None:
    messages = await _ask("최근 섭취는 어떤가요", make_scope(patient_id=PATIENT_WITHOUT_CARD))

    assert "판정 없음" in messages[-1].text
    assert "0일" in messages[-1].text


async def test_evidence_question_lists_doc_ids_and_sections() -> None:
    question = "단백질 근거를 알려 주세요"

    messages = await _ask(question)

    assert _calls(messages) == [(SEARCH_TOOL, {"query": question})]
    for expected in ("espen_geriatrics R20", "espen_geriatrics R23", "kjg_elderly_nutrition_2019"):
        assert expected in messages[-1].text
    assert "200자" not in messages[-1].text


class _NoHits:
    async def search(self, query: str, limit: int = 5) -> tuple[GuidelineHit, ...]:
        return ()


async def test_evidence_question_without_hits_is_held() -> None:
    messages = await _ask("근거를 알려 주세요", make_scope(guideline_search=_NoHits()))

    assert "보류" in messages[-1].text
    assert "espen" not in messages[-1].text


@pytest.mark.parametrize(
    ("length", "is_cut"), [(QUERY_MAX, False), (QUERY_MAX + 1, True), (2000, True)]
)
async def test_evidence_query_is_first_200_chars(length: int, is_cut: bool) -> None:
    question = "근거 " + "가" * (length - 3)

    messages = await _ask(question)

    assert _calls(messages) == [(SEARCH_TOOL, {"query": question[:QUERY_MAX]})]
    assert isinstance(messages[-2], ToolMessage) and messages[-2].status == "success"
    assert ("질문 앞 200자로 검색했습니다" in messages[-1].text) is is_cut


async def test_cut_notice_is_kept_when_search_is_held() -> None:
    messages = await _ask("근거 " + "가" * 300, make_scope(guideline_search=_NoHits()))

    assert "보류" in messages[-1].text
    assert "질문 앞 200자로 검색했습니다" in messages[-1].text


# ---- 수정 요청 --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("count", "has_followup", "sent"),
    [
        (0, False, 1),
        (99, False, 100),
        (1, True, 1),
        (100, True, 100),
        (100, False, None),
        (101, False, None),
        (101, True, None),
    ],
)
async def test_edit_request_item_count(count: int, has_followup: bool, sent: int | None) -> None:
    plain = numbered_items(AGENT_ITEM, count - has_followup)
    items = (FOLLOWUP, *plain) if has_followup else plain
    cards = memory_cards((active_card(items),))

    messages = await _ask(EDIT_QUESTION, make_scope(cards=cards))

    drafts = [args["items"] for name, args in _calls(messages) if name == DRAFT_TOOL]
    if sent is None:
        assert drafts == []
        assert cards.saves == []
        assert "100개" in messages[-1].text
    else:
        assert [len(draft) for draft in drafts] == [sent]
        stored = await cards.current()
        assert stored is not None and len(stored.items) == sent
        assert "수정했습니다" in messages[-1].text


async def test_edit_request_appends_followup_after_existing_items() -> None:
    cards = memory_cards((active_card(KEEP_ALL),))

    messages = await _ask(EDIT_QUESTION, make_scope(cards=cards))

    (draft,) = [args["items"] for name, args in _calls(messages) if name == DRAFT_TOOL]
    assert draft[:-1] == [draft_args(item) for item in KEEP_ALL]
    assert FOLLOWUP_ITEM_ID == "chat_followup"
    added = draft[-1]
    assert (added["item_id"], added["type"], added["title"]) == (
        "chat_followup",
        "monitoring_review",
        "대화에서 추가한 재평가",
    )
    stored = await cards.current()
    assert stored is not None
    assert stored.items[:-1] == KEEP_ALL
    assert stored.items[-1].added_by is AddedBy.AGENT


async def test_edit_request_updates_only_detail_of_existing_followup() -> None:
    before = (AGENT_ITEM, FOLLOWUP, replace(AGENT_ITEM, item_id="rx9"))
    cards = memory_cards((active_card(before),))

    await _ask(EDIT_QUESTION, make_scope(cards=cards))

    stored = await cards.current()
    assert stored is not None
    assert stored.items[1].detail != FOLLOWUP.detail
    assert (stored.items[0], replace(stored.items[1], detail=FOLLOWUP.detail), stored.items[2]) == (
        before
    )


@pytest.mark.parametrize(
    ("patient_id", "expected"),
    [(PATIENT_WITHOUT_CARD, "추천 카드가 없"), (PATIENT_WITH_FAILED_ONLY, "failed")],
)
async def test_edit_request_without_active_card_answers_without_draft(
    patient_id: str, expected: str
) -> None:
    messages = await _ask(EDIT_QUESTION, make_scope(patient_id=patient_id))

    assert _names(messages) == [SUMMARY_TOOL]
    assert messages[-1].text.startswith(PREFIX)
    assert expected in messages[-1].text


@pytest.mark.parametrize(
    ("save_error", "expected"),
    [
        (StaleRecommendationError("x"), "카드가 그사이 바뀌어"),
        (DoctorItemRemovedError(("rx2",)), "의사가 추가한 항목"),
        (ValueError("x"), "항목 값"),
        (RuntimeError("x"), "오류"),
    ],
)
async def test_save_failure_reason_decides_fixed_sentence(
    save_error: Exception, expected: str
) -> None:
    cards = memory_cards(save_error=save_error)

    messages = await _ask(EDIT_QUESTION, make_scope(cards=cards))

    assert _names(messages) == [SUMMARY_TOOL, DRAFT_TOOL]
    assert messages[-1].text.startswith(PREFIX)
    assert expected in messages[-1].text
    assert "수정했습니다" not in messages[-1].text


def test_each_draft_failure_reason_has_its_own_sentence() -> None:
    reasons = (
        "card_not_read",
        "no_editable_card",
        "too_many_items",
        "card_changed",
        "doctor_item_removed",
        "invalid_items",
        "internal_error",
    )

    answers = {
        _reply(
            HumanMessage(EDIT_QUESTION), _tool_result(DRAFT_TOOL, {"ok": False, "reason": reason})
        ).text
        for reason in reasons
    }

    assert len(answers) == len(reasons)


# ---- 예상 밖의 도구 결과 ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "tool"),
    [
        (EDIT_QUESTION, SUMMARY_TOOL),
        (EDIT_QUESTION, DRAFT_TOOL),
        ("근거", SEARCH_TOOL),
        ("?", SUMMARY_TOOL),
    ],
)
@pytest.mark.parametrize(
    ("content", "status"),
    [
        ({"ok": False, "reason": "internal_error"}, "success"),
        ({"ok": False, "reason": "처음 보는 사유"}, "success"),
        ("Error: 인자 검증 실패", "error"),
        ("[]", "success"),
        ("JSON이 아님", "success"),
        # 본문만 보면 성공 같아도 오류 상태면 성공으로 답하지 않는다.
        ({"ok": True, "items": [], "status": "found", "hits": [], "daily": []}, "error"),
    ],
)
def test_failed_or_unreadable_tool_result_ends_with_answer(
    question: str, tool: str, content: Any, status: str
) -> None:
    """같은 도구를 되풀이해 부르거나 예외를 내지 않는다."""
    reply = _reply(HumanMessage(question), _tool_result(tool, content, status))

    assert reply.tool_calls == []
    assert reply.text.startswith(PREFIX)
    assert "못했습니다" in reply.text or "않았습니다" in reply.text or "보류" in reply.text


# ---- 상태 없음·조각 ---------------------------------------------------------------------


def test_only_messages_after_last_question_are_used() -> None:
    earlier = (
        HumanMessage("최근 섭취는 어떤가요"),
        _tool_result(SUMMARY_TOOL, {"daily": [], "alert": None, "card": None}),
        AIMessage("[모의 응답] 앞 답변"),
    )

    reply = _reply(*earlier, HumanMessage("최근 섭취는 어떤가요"))

    assert [call["name"] for call in reply.tool_calls] == [SUMMARY_TOOL]


def test_same_messages_give_same_reply() -> None:
    model = FakeChatModel()
    inputs: list[list[BaseMessage]] = [
        [HumanMessage(EDIT_QUESTION)],
        [HumanMessage("근거"), _tool_result(SEARCH_TOOL, {"status": "no_evidence", "hits": []})],
    ]

    for messages in inputs:
        first = model._generate(messages).generations[0].message
        assert isinstance(first, AIMessage) and (first.text or first.tool_calls)
        model._generate([HumanMessage("사이에 낀 다른 질문")])
        assert model._generate(messages).generations[0].message == first


def test_tool_call_id_differs_by_position_and_ignores_system_message() -> None:
    question = HumanMessage("최근 섭취는 어떤가요")
    first = _reply(question).tool_calls[0]["id"]

    assert _reply(SystemMessage("지시"), question).tool_calls[0]["id"] == first
    assert _reply(question, AIMessage("답"), question).tool_calls[0]["id"] != first


async def test_tool_call_ids_are_unique_in_thread() -> None:
    messages = await _ask(EDIT_QUESTION)

    ids = [call["id"] for m in messages if isinstance(m, AIMessage) for call in m.tool_calls]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert ids == [m.tool_call_id for m in messages if isinstance(m, ToolMessage)]


def test_question_in_content_blocks_is_read() -> None:
    reply = _reply(HumanMessage([{"type": "text", "text": "근거를 알려 주세요"}]))

    assert [call["name"] for call in reply.tool_calls] == [SEARCH_TOOL]


@pytest.mark.parametrize("messages", [[], [SystemMessage("근거를 든다")]], ids=["empty", "system"])
def test_messages_without_question_fall_back_to_summary(messages: list[BaseMessage]) -> None:
    reply = _reply(*messages)

    assert [call["name"] for call in reply.tool_calls] == [SUMMARY_TOOL]


ANSWER_INPUT: list[BaseMessage] = [
    HumanMessage("최근 섭취는 어떤가요"),
    _tool_result(SUMMARY_TOOL, {"daily": [], "alert": None, "card": None}),
]


async def _chunks(model: FakeChatModel, messages: list[BaseMessage]) -> list[AIMessageChunk]:
    chunks = [chunk.message async for chunk in model._astream(messages)]
    assert all(isinstance(chunk, AIMessageChunk) for chunk in chunks)
    return chunks  # pyright: ignore[reportReturnType]


async def test_stream_chunks_are_words_that_join_to_final_text() -> None:
    final = _reply(*ANSWER_INPUT).text

    texts = [chunk.text for chunk in await _chunks(FakeChatModel(), ANSWER_INPUT)]

    assert len(texts) >= 2
    assert "".join(texts) == final
    assert all(len(text.split()) == 1 for text in texts)
    assert len(texts) == len(final.split())


async def test_stream_tool_call_equals_generated_tool_call() -> None:
    messages: list[BaseMessage] = [HumanMessage("근거를 알려 주세요")]

    chunks = await _chunks(FakeChatModel(), messages)

    assert [chunk.text for chunk in chunks] == [""]
    assert [call["name"] for call in chunks[0].tool_calls] == [SEARCH_TOOL]
    assert chunks[0].tool_calls == _reply(*messages).tool_calls


@pytest.mark.parametrize("delay", [0.0, 0.25])
async def test_stream_waits_delay_between_chunks(
    monkeypatch: pytest.MonkeyPatch, delay: float
) -> None:
    waits: list[float] = []

    async def record(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(fake_model.asyncio, "sleep", record)

    chunks = await _chunks(FakeChatModel(token_delay_s=delay), ANSWER_INPUT)

    assert len(chunks) >= 2
    assert waits == [delay] * (len(chunks) - 1)


async def test_stream_yields_to_event_loop_when_delay_is_zero() -> None:
    """대기가 0이어도 조각 사이에 다른 태스크가 돈다(취소·시간 제한이 걸릴 자리)."""
    ticks: list[str] = []
    stream = FakeChatModel()._astream(ANSWER_INPUT)
    await anext(stream)
    asyncio.get_running_loop().call_soon(ticks.append, "tick")

    await anext(stream)

    assert ticks == ["tick"]


def test_bind_tools_returns_self() -> None:
    model = FakeChatModel()

    assert model.bind_tools([]) is model


def test_negative_delay_is_rejected() -> None:
    with pytest.raises(ValueError):
        FakeChatModel(token_delay_s=-0.1)
