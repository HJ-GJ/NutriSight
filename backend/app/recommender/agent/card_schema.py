"""모델이 보내는 추천 항목 스키마 `DraftItem`·카드 `CardOutput`과 도메인 변환 (대화 스펙 3.4·3.5).

대화 도구 인자와 구조화 출력이 같은 모델을 쓴다. 그래서 길이·범위 제약을 필드에 넣지 않고 타입만
거른다. 값 규칙은 저장 전 `validate_items`가 검사한다.
docstring과 필드 설명은 JSON 스키마에 실려 모델로 나간다. 바꾸면 도구 정의가 달라져 기존 스레드의
요청 접두부가 맞지 않는다(스펙 3.5).
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, Field

from app.recommender.generator_types import GeneratedCard
from app.services.item_rules import DETAIL_MAX, DURATION_MAX_DAYS, TITLE_MAX
from app.services.ports import AddedBy, EvidenceRef, PrescriptionType, RecommendationItem

# 도구 인자 `items` 상한. `api/schemas.py`의 `REQUEST_LIST_MAX`와 같다(테스트로 고정, 계획 D4).
DRAFT_ITEMS_MAX = 100

_ISO_DATE_TEXT = re.compile(r"\d{4}-\d{2}-\d{2}")


def _iso_date_text(value: object) -> object:
    """날짜 입력을 `YYYY-MM-DD` 문자열과 null로 한정한다. 실제 변환은 Pydantic이 한다."""
    if value is None or (isinstance(value, str) and _ISO_DATE_TEXT.fullmatch(value)):
        return value
    raise ValueError("review_date는 YYYY-MM-DD 문자열이어야 한다")


class EvidenceIn(BaseModel):
    """근거 문서 ID와 절. 가이드라인 검색 결과의 값을 그대로 쓴다."""

    doc_id: str
    section: str


class DraftItem(BaseModel):
    """추천 항목 한 개."""

    item_id: str = Field(
        description="영문·숫자·_·- 1~32자. 기존 항목은 ID를 그대로 쓰고 새 항목은 새 ID를 쓴다"
    )
    type: PrescriptionType = Field(description="처방 유형. 기존 항목의 유형은 바뀌지 않는다")
    title: str = Field(description=f"1~{TITLE_MAX}자")
    detail: str = Field(description=f"{DETAIL_MAX}자 이하. 없으면 빈 문자열")
    duration_days: int | None = Field(
        strict=True, description=f"1~{DURATION_MAX_DAYS}. 없으면 null"
    )
    review_date: Annotated[dt.date | None, BeforeValidator(_iso_date_text)] = Field(
        description="재평가일 YYYY-MM-DD. 없으면 null"
    )
    evidence: list[EvidenceIn]

    def to_item(self) -> RecommendationItem:
        """`added_by = agent`인 도메인 항목으로 바꾼다."""
        return RecommendationItem(
            item_id=self.item_id,
            type=self.type,
            title=self.title,
            detail=self.detail,
            duration_days=self.duration_days,
            review_date=self.review_date,
            added_by=AddedBy.AGENT,
            evidence=tuple(
                EvidenceRef(doc_id=ref.doc_id, section=ref.section) for ref in self.evidence
            ),
        )


def item_payload(item: RecommendationItem) -> dict[str, Any]:
    """`DraftItem` 전 필드와 `added_by`. 모델이 그대로 되돌려 보낼 수 있는 모양이다."""
    return {
        "item_id": item.item_id,
        "type": item.type.value,
        "title": item.title,
        "detail": item.detail,
        "duration_days": item.duration_days,
        "review_date": item.review_date.isoformat() if item.review_date else None,
        "evidence": [{"doc_id": ref.doc_id, "section": ref.section} for ref in item.evidence],
        "added_by": item.added_by.value,
    }


class CardOutput(BaseModel):
    """추천 카드 한 장. 환자 상태에 맞는 처방 항목과 의료진 확인이 필요한 주의 사항."""

    items: list[DraftItem]
    cautions: list[str]

    def to_generated_card(self) -> GeneratedCard:
        """항목 순서를 지킨 `added_by = agent`인 생성 결과로 바꾼다. 값 규칙은 검사하지 않는다."""
        return GeneratedCard(
            items=tuple(item.to_item() for item in self.items),
            cautions=tuple(self.cautions),
        )
