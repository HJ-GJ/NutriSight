"""환자를 묶은 대화 도구 테스트 (대화 스펙 3.4, G4·G6).

도구는 그래프 없이 부른다. 실패 경우는 검증 대상보다 앞선 검사를 모두 통과하는 입력을 쓴다.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import ValidationError

from app.recommender import agent as agent_package
from app.recommender.agent.card_schema import DRAFT_ITEMS_MAX
from app.recommender.agent.tools import PatientScope, build_patient_tools, build_read_tools
from app.recommender.guideline_types import GuidelineHit
from app.services.fake_patient_data import (
    ACTIVE_ID,
    ALT_SUMMARY_ON,
    PATIENT_WITH_ACTIVE,
    PATIENT_WITH_FAILED_ONLY,
    PATIENT_WITH_TIE,
    PATIENT_WITHOUT_CARD,
    SUMMARY_ON,
    TIE_ACTIVE_ID,
    FakePatientData,
)
from app.services.ports import (
    ModifiedBy,
    PrescriptionType,
    RecommendationCard,
    RecommendationItem,
    RecommendationNotEditableError,
    RecommendationNotFoundError,
    RecommendationStatus,
)
from tests.agent.support import (
    DRAFT_TOOL,
    SEARCH_TOOL,
    SUMMARY_TOOL,
    THREAD_ID,
    RecordingChatCards,
    Tools,
    active_card,
    body,
    draft_args,
    items_args,
    make_scope,
    memory_cards,
    numbered_items,
)
from tests.contracts.chat_cards import KEEP_ALL, NEW_ITEM
from tests.storage.items import AGENT_ITEM, DOCTOR_ITEM

SECRET = "SECRET-MARK"
LOGGER = "app.recommender.agent.tools"
LAYER_PATTERN = re.compile(
    r"sqlite3|app\.storage|fastapi|app\.api|app\.services\.(recommendations|runtime|unit_of_work)"
)


def _definitions(scope: PatientScope) -> str:
    """모델에 보내는 도구 정의(이름·설명·스키마·순서)의 JSON."""
    return json.dumps(
        [convert_to_openai_tool(tool) for tool in build_patient_tools(scope)], ensure_ascii=False
    )


def _doctor_cards(save_error: BaseException | None = None) -> RecordingChatCards:
    """에이전트 항목과 의사 항목이 하나씩 있는 NS01 active 카드."""
    return memory_cards((active_card(KEEP_ALL),), save_error=save_error)


def _failure(message: Any) -> str:
    """실패 결과의 공통 모양을 확인하고 사유를 돌려준다."""
    result = body(message)
    assert result["ok"] is False
    assert result["message"]
    assert message.status == "success"  # 예상한 실패는 예외가 아니라 결과다
    assert set(message.artifact) == {"summary", "ok"}
    assert message.artifact["ok"] is False
    return result["reason"]


async def _after_reading(cards: RecordingChatCards, **scope: Any) -> Tools:
    """요약 도구로 카드를 읽은 뒤의 도구 묶음."""
    tools = Tools(make_scope(cards=cards, **scope))
    await tools.read_card()
    return tools


def _assert_one_log(
    caplog: pytest.LogCaptureFixture,
    tool: str,
    *,
    level: int = logging.ERROR,
    error: str = "RuntimeError",
) -> None:
    """로그가 도구 이름·스레드 ID·오류 종류만 담은 한 건인지 확인한다."""
    (record,) = caplog.records
    assert (record.name, record.levelno) == (LOGGER, level)
    assert all(part in caplog.text for part in (tool, THREAD_ID, error))
    assert SECRET not in caplog.text


async def _stored(cards: RecordingChatCards) -> RecommendationCard:
    card = await cards.current()
    assert card is not None
    return card


# ---- 정의: 환자 분리(G4)·접두부 고정(G6) ----------------------------------------------


def test_tools_come_in_fixed_order() -> None:
    names = [tool.name for tool in build_patient_tools(make_scope())]

    assert names == [SUMMARY_TOOL, SEARCH_TOOL, DRAFT_TOOL]


def test_read_tools_drop_write_tools_and_keep_definitions() -> None:
    scope = make_scope()
    read = build_read_tools(scope)
    full = {tool.name: tool for tool in build_patient_tools(scope)}

    assert [tool.name for tool in read] == [SUMMARY_TOOL, SEARCH_TOOL]
    for tool in read:
        assert convert_to_openai_tool(tool) == convert_to_openai_tool(full[tool.name])


def test_tool_arguments_are_only_the_spec_ones() -> None:
    args = {tool.name: list(tool.args) for tool in build_patient_tools(make_scope())}

    assert args == {SUMMARY_TOOL: ["days"], SEARCH_TOOL: ["query"], DRAFT_TOOL: ["items"]}


@pytest.mark.parametrize(
    "name", ["patient_id", "thread_id", "updated_at", "config", "langgraph_step"]
)
def test_tool_definitions_have_no_bound_names(name: str) -> None:
    assert name not in _definitions(make_scope())


def test_tool_definitions_are_same_for_different_scopes() -> None:
    other = make_scope(
        patient_id=PATIENT_WITHOUT_CARD,
        thread_id="thr_other",
        on=ALT_SUMMARY_ON,
        cards=memory_cards((), patient_id=PATIENT_WITHOUT_CARD),
    )

    assert _definitions(make_scope()) == _definitions(other)


async def test_tool_definitions_do_not_change_after_calls() -> None:
    scope = make_scope()
    before = _definitions(scope)
    tools = Tools(scope)
    await tools.read_card()
    await tools.draft(active_card().items)

    assert _definitions(scope) == before


def test_scope_is_frozen() -> None:
    with pytest.raises(FrozenInstanceError):
        make_scope().patient_id = "NS02"  # type: ignore[misc]


def test_each_scope_has_its_own_seen_card() -> None:
    assert make_scope().seen is not make_scope().seen


async def test_patient_id_argument_is_ignored_by_summary() -> None:
    port = FakePatientData()
    spy = AsyncMock(wraps=port.get_intake_summary)
    port.get_intake_summary = spy  # type: ignore[method-assign]

    await Tools(make_scope(patient_data=port)).call(SUMMARY_TOOL, days=7, patient_id="NS02")

    spy.assert_awaited_once_with(PATIENT_WITH_ACTIVE, 7, SUMMARY_ON)


async def test_patient_id_argument_is_ignored_by_draft() -> None:
    cards = memory_cards()
    tools = await _after_reading(cards)

    message = await tools.call(
        DRAFT_TOOL,
        items=items_args((NEW_ITEM,)),
        patient_id=PATIENT_WITH_TIE,
        recommendation_id=TIE_ACTIVE_ID,
        thread_id="thr_other",
    )

    assert message.artifact["recommendation_id"] == ACTIVE_ID
    assert [saved[0] for saved in cards.saves] == [ACTIVE_ID]
    assert (await _stored(cards)).thread_id == THREAD_ID


# ---- get_intake_summary --------------------------------------------------------------


async def test_summary_gives_period_days_alert_and_left_menus() -> None:
    result = body(await Tools(make_scope()).call(SUMMARY_TOOL, days=3))

    assert {key: value for key, value in result.items() if key != "card"} == {
        "period_start": "2026-11-24",
        "period_end": "2026-11-26",
        "daily": [
            {"date": "2026-11-24", "energy_pct": 60.0, "protein_pct": 60.0, "recorded_meals": 2},
            {"date": "2026-11-25", "energy_pct": 60.0, "protein_pct": 60.0, "recorded_meals": 3},
            {"date": "2026-11-26", "energy_pct": 50.0, "protein_pct": 30.0, "recorded_meals": 1},
        ],
        "alert": {"level": "caution", "nutrients": ["energy", "protein"]},
        "frequently_left_menus": [
            {
                "menu_name": "시금치나물",
                "dish_type": "side",
                "avg_intake_fraction": 0.2,
                "meal_count": 4,
            },
            {
                "menu_name": "생선구이",
                "dish_type": "main",
                "avg_intake_fraction": 0.45,
                "meal_count": 3,
            },
        ],
    }


async def test_summary_card_has_draft_fields_added_by_status_and_cautions() -> None:
    card = active_card(KEEP_ALL)
    result = await Tools(make_scope(cards=memory_cards((card,)))).read_card()

    assert result["card"] == {
        "status": "active",
        "items": [
            {**draft_args(AGENT_ITEM), "added_by": "agent"},
            {**draft_args(DOCTOR_ITEM), "added_by": "doctor"},
        ],
        "cautions": list(card.cautions),
    }


async def test_summary_without_alert_and_card_gives_null() -> None:
    result = await Tools(make_scope(patient_id=PATIENT_WITHOUT_CARD)).read_card()

    assert result["alert"] is None
    assert result["card"] is None
    assert result["daily"] == []


async def test_summary_body_keeps_korean_text_unescaped() -> None:
    message = await Tools(make_scope()).call(SUMMARY_TOOL, days=7)

    assert "시금치나물" in message.content


async def test_summary_artifact_has_summary_and_ok() -> None:
    message = await Tools(make_scope()).call(SUMMARY_TOOL, days=7)

    assert set(message.artifact) == {"summary", "ok"}
    assert message.artifact["summary"]
    assert message.artifact["ok"] is True


@pytest.mark.parametrize("days", [1, 14])
async def test_summary_accepts_boundary_days(days: int) -> None:
    result = body(await Tools(make_scope()).call(SUMMARY_TOOL, days=days))

    assert result["period_end"] == SUMMARY_ON.isoformat()


@pytest.mark.parametrize("days", [0, 15])
async def test_summary_rejects_days_out_of_range(days: int) -> None:
    with pytest.raises(ValidationError):
        await Tools(make_scope()).call(SUMMARY_TOOL, days=days)


# ---- search_guidelines ---------------------------------------------------------------


def _search(*hits: GuidelineHit, error: BaseException | None = None) -> Any:
    search = AsyncMock()
    search.search.return_value = hits
    search.search.side_effect = error
    return search


async def test_search_gives_status_hits_and_review_flag() -> None:
    hit = GuidelineHit("espen_geriatrics", "R20", "식사 강화를 권한다.", "https://example.org/a")

    message = await Tools(make_scope(guideline_search=_search(hit))).call(
        SEARCH_TOOL, query="식사 강화"
    )

    assert body(message) == {
        "status": "found",
        "hits": [
            {
                "doc_id": "espen_geriatrics",
                "section": "R20",
                "text": "식사 강화를 권한다.",
                "source_url": "https://example.org/a",
            }
        ],
        "requires_clinical_review": False,
        "abstain_reason": None,
    }
    assert message.artifact == {"summary": message.artifact["summary"], "ok": True}


async def test_search_asks_for_three_hits() -> None:
    search = _search()

    await Tools(make_scope(guideline_search=search)).call(SEARCH_TOOL, query="식사 강화")

    search.search.assert_awaited_once_with("식사 강화", limit=3)


@pytest.mark.parametrize(("length", "expected"), [(799, 799), (800, 800), (801, 800)])
async def test_search_cuts_hit_text_at_800_chars(length: int, expected: int) -> None:
    hit = GuidelineHit("doc", "R1", "가" * length, "https://example.org/a")

    message = await Tools(make_scope(guideline_search=_search(hit))).call(SEARCH_TOOL, query="질의")

    assert body(message)["hits"][0]["text"] == "가" * expected


async def test_search_without_hits_gives_abstain_reason() -> None:
    result = body(await Tools(make_scope(guideline_search=_search())).call(SEARCH_TOOL, query="q"))

    assert result["status"] == "no_evidence"
    assert result["hits"] == []
    assert result["requires_clinical_review"] is True
    assert result["abstain_reason"]


async def test_search_error_detail_is_not_given_to_model() -> None:
    search = _search(error=RuntimeError(SECRET))

    message = await Tools(make_scope(guideline_search=search)).call(SEARCH_TOOL, query="질의")

    assert body(message)["status"] == "search_error"
    assert "error_detail" not in body(message)
    assert SECRET not in message.content + json.dumps(message.artifact)


async def test_search_error_leaves_one_error_log_and_distinct_summary(
    caplog: pytest.LogCaptureFixture,
) -> None:
    failed = _search(error=RuntimeError(SECRET))

    message = await Tools(make_scope(guideline_search=failed)).call(SEARCH_TOOL, query="질의본문")
    empty = await Tools(make_scope(guideline_search=_search())).call(SEARCH_TOOL, query="질의본문")

    _assert_one_log(caplog, SEARCH_TOOL, error="search_error")  # 근거 0건은 오류가 아니다
    assert "질의본문" not in caplog.text
    assert message.artifact["summary"] != empty.artifact["summary"]
    assert list(body(message)) == list(body(empty))  # 모델에 주는 모양은 같다


async def test_search_accepts_200_char_query_without_cutting() -> None:
    search = _search()

    await Tools(make_scope(guideline_search=search)).call(SEARCH_TOOL, query="가" * 200)

    search.search.assert_awaited_once_with("가" * 200, limit=3)


@pytest.mark.parametrize("query", ["", "가" * 201], ids=["empty", "201"])
async def test_search_rejects_query_length_out_of_range(query: str) -> None:
    search = _search()

    with pytest.raises(ValidationError):
        await Tools(make_scope(guideline_search=search)).call(SEARCH_TOOL, query=query)

    search.search.assert_not_awaited()


# ---- draft_prescription: 성공 ----------------------------------------------------------


async def test_draft_saves_items_as_whole_new_list() -> None:
    cards = _doctor_cards()
    tools = await _after_reading(cards)

    message = await tools.draft((DOCTOR_ITEM, NEW_ITEM))

    stored = await _stored(cards)
    assert stored.items == (DOCTOR_ITEM, NEW_ITEM)
    assert stored.last_modified_by is ModifiedBy.CHAT
    assert body(message) == {
        "ok": True,
        "items": [
            {**draft_args(DOCTOR_ITEM), "added_by": "doctor"},
            {**draft_args(NEW_ITEM), "added_by": "agent"},
        ],
    }


async def test_draft_passes_seen_card_id_and_updated_at() -> None:
    cards = _doctor_cards()
    tools = await _after_reading(cards)

    await tools.draft(KEEP_ALL)

    ((recommendation_id, _, expected_updated_at),) = cards.saves
    assert (recommendation_id, expected_updated_at) == (ACTIVE_ID, active_card().updated_at)


async def test_draft_success_artifact_has_plain_recommendation_id() -> None:
    tools = await _after_reading(_doctor_cards())

    artifact = (await tools.draft(KEEP_ALL)).artifact

    assert set(artifact) == {"summary", "ok", "recommendation_id"}
    assert artifact["recommendation_id"] == ACTIVE_ID
    assert artifact["ok"] is True
    assert type(artifact) is dict
    assert {key: type(value) for key, value in artifact.items()} == {
        "summary": str,
        "ok": bool,
        "recommendation_id": str,
    }


async def test_draft_can_edit_again_in_same_turn_after_success() -> None:
    cards = _doctor_cards()
    tools = await _after_reading(cards)
    await tools.draft((*KEEP_ALL, NEW_ITEM))

    second = await tools.draft(KEEP_ALL)

    assert body(second)["ok"] is True
    assert (await _stored(cards)).items == KEEP_ALL


async def test_draft_accepts_100_items_on_100_item_card() -> None:
    items = numbered_items(AGENT_ITEM, DRAFT_ITEMS_MAX)
    tools = await _after_reading(memory_cards((active_card(items),)))

    assert body(await tools.draft(items))["ok"] is True


# ---- draft_prescription: 실패 ----------------------------------------------------------


async def test_draft_without_reading_card_fails_card_not_read() -> None:
    cards = _doctor_cards()

    message = await Tools(make_scope(cards=cards)).draft(KEEP_ALL)

    assert _failure(message) == "card_not_read"
    assert SUMMARY_TOOL in body(message)["message"]  # 먼저 조회하라는 안내
    assert cards.saves == []


async def test_seen_card_is_not_shared_between_turns() -> None:
    cards = _doctor_cards()
    await Tools(make_scope(cards=cards)).read_card()

    message = await Tools(make_scope(cards=cards)).draft(KEEP_ALL)

    assert _failure(message) == "card_not_read"


@pytest.mark.parametrize(
    "patient_id", [PATIENT_WITHOUT_CARD, PATIENT_WITH_FAILED_ONLY], ids=["no_card", "failed_card"]
)
async def test_draft_without_active_card_fails_no_editable_card(patient_id: str) -> None:
    cards = memory_cards(patient_id=patient_id)
    tools = await _after_reading(cards, patient_id=patient_id)

    assert _failure(await tools.draft((NEW_ITEM,))) == "no_editable_card"
    assert cards.saves == []


async def test_draft_on_101_item_card_fails_too_many_items_without_save() -> None:
    card = active_card(numbered_items(AGENT_ITEM, DRAFT_ITEMS_MAX + 1))
    cards = memory_cards((card,))
    tools = await _after_reading(cards)

    assert _failure(await tools.draft((NEW_ITEM,))) == "too_many_items"
    assert cards.saves == []


@pytest.mark.parametrize("count", [0, DRAFT_ITEMS_MAX + 1])
async def test_draft_rejects_item_count_out_of_range(count: int) -> None:
    cards = _doctor_cards()
    tools = await _after_reading(cards)

    with pytest.raises(ValidationError):
        await tools.draft(numbered_items(AGENT_ITEM, count))

    assert cards.saves == []


async def _change_card(cards: RecordingChatCards, items: tuple[RecommendationItem, ...]) -> None:
    """도구 밖에서 카드를 먼저 고친다(다른 대화·의사 수정 자리)."""
    await cards.save(ACTIVE_ID, items, (await _stored(cards)).updated_at)
    cards.saves.clear()


async def test_draft_after_card_changed_fails_card_changed() -> None:
    cards = _doctor_cards()
    tools = await _after_reading(cards)
    await _change_card(cards, (*KEEP_ALL, NEW_ITEM))

    assert _failure(await tools.draft(KEEP_ALL)) == "card_changed"
    assert (await _stored(cards)).items == (*KEEP_ALL, NEW_ITEM)


async def test_draft_after_card_changed_needs_reading_again() -> None:
    cards = _doctor_cards()
    tools = await _after_reading(cards)
    await _change_card(cards, (*KEEP_ALL, NEW_ITEM))
    await tools.draft(KEEP_ALL)

    assert _failure(await tools.draft(KEEP_ALL)) == "card_not_read"
    assert len(cards.saves) == 1

    await tools.read_card()
    assert body(await tools.draft(KEEP_ALL))["ok"] is True


async def test_draft_without_doctor_item_fails_with_removed_ids() -> None:
    cards = _doctor_cards()
    tools = await _after_reading(cards)

    message = await tools.draft((AGENT_ITEM, NEW_ITEM))

    assert _failure(message) == "doctor_item_removed"
    assert body(message)["removed_item_ids"] == [DOCTOR_ITEM.item_id]
    assert (await _stored(cards)).items == KEEP_ALL


async def test_draft_can_retry_after_doctor_item_removed_without_reading() -> None:
    tools = await _after_reading(_doctor_cards())
    await tools.draft((AGENT_ITEM,))

    assert body(await tools.draft(KEEP_ALL))["ok"] is True


@pytest.mark.parametrize(
    "extra",
    [(replace(NEW_ITEM, title=""),), (NEW_ITEM, NEW_ITEM)],
    ids=["empty_title", "duplicate_id"],
)
async def test_draft_breaking_item_rules_fails_invalid_items(
    extra: tuple[RecommendationItem, ...],
) -> None:
    cards = _doctor_cards()
    tools = await _after_reading(cards)

    assert _failure(await tools.draft((*KEEP_ALL, *extra))) == "invalid_items"
    assert (await _stored(cards)).items == KEEP_ALL


async def test_draft_invalid_items_logs_warning_without_exception_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tools = await _after_reading(_doctor_cards(ValueError(SECRET)))

    message = await tools.draft((*KEEP_ALL, NEW_ITEM))

    assert _failure(message) == "invalid_items"
    assert SECRET not in message.content
    _assert_one_log(caplog, DRAFT_TOOL, level=logging.WARNING, error="ValueError")
    assert NEW_ITEM.title not in caplog.text


@pytest.mark.parametrize(
    "error_type", [RecommendationNotEditableError, RecommendationNotFoundError]
)
async def test_draft_on_card_gone_after_reading_fails_no_editable_card(
    error_type: type[Exception],
) -> None:
    tools = await _after_reading(_doctor_cards(error_type("x")))

    assert _failure(await tools.draft(KEEP_ALL)) == "no_editable_card"


async def test_draft_on_superseded_card_after_reading_fails_no_editable_card() -> None:
    seen = active_card(KEEP_ALL)
    stored = active_card(KEEP_ALL, status=RecommendationStatus.SUPERSEDED)
    cards = memory_cards((stored,))
    cards.current = AsyncMock(return_value=seen)  # type: ignore[method-assign]
    tools = await _after_reading(cards)

    assert _failure(await tools.draft(KEEP_ALL)) == "no_editable_card"
    assert len(cards.saves) == 1


# ---- 도구 경계 -----------------------------------------------------------------------


async def test_summary_port_error_gives_internal_error_and_one_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    port = AsyncMock()
    port.get_intake_summary.side_effect = RuntimeError(SECRET)

    message = await Tools(make_scope(patient_data=port)).call(SUMMARY_TOOL, days=7)

    assert _failure(message) == "internal_error"
    assert SECRET not in message.content + json.dumps(message.artifact)
    _assert_one_log(caplog, SUMMARY_TOOL)


async def test_summary_card_error_gives_internal_error_and_card_stays_unread(
    caplog: pytest.LogCaptureFixture,
) -> None:
    cards = _doctor_cards()
    cards.current = AsyncMock(side_effect=RuntimeError(SECRET))  # type: ignore[method-assign]
    tools = Tools(make_scope(cards=cards))

    assert _failure(await tools.call(SUMMARY_TOOL, days=7)) == "internal_error"
    _assert_one_log(caplog, SUMMARY_TOOL)
    assert _failure(await tools.draft(KEEP_ALL)) == "card_not_read"


async def test_summary_that_cannot_be_serialized_does_not_remember_card() -> None:
    cards = _doctor_cards()
    broken = active_card(KEEP_ALL, cautions=(object(),))
    cards.current = AsyncMock(return_value=broken)  # type: ignore[method-assign]
    tools = Tools(make_scope(cards=cards))

    assert _failure(await tools.call(SUMMARY_TOOL, days=7)) == "internal_error"
    assert _failure(await tools.draft(KEEP_ALL)) == "card_not_read"
    assert cards.saves == []


async def test_draft_without_graph_step_fails_internal_error_without_save(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """단계를 모르면 모델이 카드를 봤는지 알 수 없으므로 저장하지 않는다."""
    cards = _doctor_cards()
    tools = Tools(make_scope(cards=cards))
    await tools.call_at(None, SUMMARY_TOOL, days=7)

    message = await tools.call_at(None, DRAFT_TOOL, items=items_args(KEEP_ALL))

    assert _failure(message) == "internal_error"
    assert cards.saves == []
    _assert_one_log(caplog, DRAFT_TOOL)


async def test_config_argument_from_model_does_not_replace_graph_step() -> None:
    cards = _doctor_cards()
    tools = Tools(make_scope(cards=cards))
    await tools.call_at(1, SUMMARY_TOOL, days=7)

    message = await tools.call_at(
        1,
        DRAFT_TOOL,
        items=items_args(KEEP_ALL),
        config={"metadata": {"langgraph_step": 2}},
    )

    assert _failure(message) == "card_not_read"
    assert cards.saves == []


async def test_draft_save_error_gives_internal_error_without_item_text_in_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tools = await _after_reading(_doctor_cards(RuntimeError("저장 실패")))

    message = await tools.draft((*KEEP_ALL, replace(NEW_ITEM, title=SECRET, detail=SECRET)))

    assert _failure(message) == "internal_error"
    _assert_one_log(caplog, DRAFT_TOOL)
    assert "저장 실패" not in caplog.text


async def test_search_boundary_error_does_not_log_query(
    caplog: pytest.LogCaptureFixture,
) -> None:
    search = _search(GuidelineHit("doc", "R1", None, "url"))  # type: ignore[arg-type]

    message = await Tools(make_scope(guideline_search=search)).call(SEARCH_TOOL, query=SECRET)

    assert _failure(message) == "internal_error"
    _assert_one_log(caplog, SEARCH_TOOL, error="TypeError")


@pytest.mark.parametrize("tool", [SUMMARY_TOOL, SEARCH_TOOL, DRAFT_TOOL])
async def test_cancelled_error_passes_through(tool: str, caplog: pytest.LogCaptureFixture) -> None:
    cancelled = asyncio.CancelledError()
    scope = make_scope(cards=_doctor_cards(cancelled), guideline_search=_search(error=cancelled))
    tools = Tools(scope)
    await tools.read_card()
    scope.patient_data.get_intake_summary = AsyncMock(side_effect=cancelled)  # type: ignore[method-assign]
    args: dict[str, dict[str, Any]] = {
        SUMMARY_TOOL: {"days": 7},
        SEARCH_TOOL: {"query": "질의"},
        DRAFT_TOOL: {"items": items_args(KEEP_ALL)},
    }

    with pytest.raises(asyncio.CancelledError):
        await tools.call(tool, **args[tool])

    assert caplog.records == []


# ---- 계층 ---------------------------------------------------------------------------


def test_agent_package_does_not_name_storage_or_web_modules() -> None:
    (package_dir,) = agent_package.__path__
    offending = [
        f"{path.name}: {line.strip()}"
        for path in sorted(Path(package_dir).rglob("*.py"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if LAYER_PATTERN.search(line)
    ]

    assert offending == []


def test_item_type_description_does_not_come_from_domain_docstring() -> None:
    """도메인 enum의 docstring을 고쳐도 모델에 보내는 도구 정의가 바뀌지 않는다(G6)."""
    (*_, draft) = build_patient_tools(make_scope())
    parameters = convert_to_openai_tool(draft)["function"]["parameters"]

    description = parameters["properties"]["items"]["items"]["properties"]["type"]["description"]

    assert description != inspect.getdoc(PrescriptionType)
