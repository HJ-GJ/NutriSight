"""대화 카드 스키마 `DraftItem` 테스트 (대화 스펙 3.4, 계획 D4)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from app.api.schemas import REQUEST_LIST_MAX
from app.recommender.agent.card_schema import DRAFT_ITEMS_MAX, DraftItem, item_payload
from app.services.item_rules import validate_items
from app.services.ports import AddedBy, RecommendationItem
from tests.agent.support import draft_args
from tests.storage.items import AGENT_ITEM, DOCTOR_ITEM

# 구조화 출력 스키마와 공유하므로 넣지 않는 JSON Schema 제약 키워드
CONSTRAINT_KEYWORDS = (
    "minLength",
    "maxLength",
    "pattern",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minItems",
    "maxItems",
)


def _args(**changes: Any) -> dict[str, Any]:
    return {**draft_args(AGENT_ITEM), **changes}


def test_draft_items_max_equals_request_list_max() -> None:
    assert DRAFT_ITEMS_MAX == REQUEST_LIST_MAX


def test_draft_item_fields_are_item_fields_without_added_by() -> None:
    assert list(DraftItem.model_fields) == [
        "item_id",
        "type",
        "title",
        "detail",
        "duration_days",
        "review_date",
        "evidence",
    ]


def test_draft_item_requires_every_field() -> None:
    assert DraftItem.model_json_schema()["required"] == list(DraftItem.model_fields)


def test_draft_item_schema_has_no_length_or_range_keywords() -> None:
    schema = json.dumps(DraftItem.model_json_schema())

    assert [keyword for keyword in CONSTRAINT_KEYWORDS if f'"{keyword}"' in schema] == []


def test_to_item_converts_every_field() -> None:
    assert DraftItem.model_validate(draft_args(AGENT_ITEM)).to_item() == AGENT_ITEM


def test_to_item_converts_review_date_and_empty_evidence() -> None:
    item = DraftItem.model_validate(draft_args(DOCTOR_ITEM)).to_item()

    assert item == replace(DOCTOR_ITEM, added_by=AddedBy.AGENT)
    assert item.review_date == date(2026, 12, 4)


def test_to_item_ignores_requested_added_by() -> None:
    assert DraftItem.model_validate(_args(added_by="doctor")).to_item().added_by is AddedBy.AGENT


@pytest.mark.parametrize("item", [AGENT_ITEM, DOCTOR_ITEM], ids=["agent", "doctor"])
def test_item_payload_keys_are_draft_fields_and_added_by(item: RecommendationItem) -> None:
    assert set(item_payload(item)) == set(DraftItem.model_fields) | {"added_by"}


@pytest.mark.parametrize(
    "changes",
    [
        {"item_id": "공백 있는 ID"},
        {"title": ""},
        {"title": "가" * 101},
        {"detail": "가" * 1001},
        {"duration_days": 0},
        {"duration_days": 366},
        {"evidence": [{"doc_id": "", "section": "R20"}]},
    ],
    ids=lambda changes: next(iter(changes)),
)
def test_value_rules_are_left_to_validate_items(changes: dict[str, Any]) -> None:
    item = DraftItem.model_validate(_args(**changes)).to_item()

    with pytest.raises(ValueError):
        validate_items((item,))


@pytest.mark.parametrize(
    "changes",
    [
        {"type": "unknown"},
        {"title": 7},
        {"duration_days": True},
        {"duration_days": "7"},
        {"duration_days": 7.5},
        {"review_date": 0},
        {"review_date": "2026-12-03T00:00:00"},
        {"review_date": "20261203"},
        {"review_date": "2026-13-01"},
        {"evidence": None},
        {"evidence": [{"doc_id": "espen_geriatrics"}]},
    ],
    ids=str,
)
def test_wrong_types_are_rejected_by_schema(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        DraftItem.model_validate(_args(**changes))
