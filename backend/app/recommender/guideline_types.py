"""가이드라인 검색 계약 (`GuidelineHit`, `GuidelineSearch`, `EvidenceResolver`)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


class GuidelineSearchError(RuntimeError):
    """가이드라인 색인 누락·손상, 모델/차원 불일치, 추론 또는 외부 API 실패 시 던진다.

    `wiring` 단계의 설정/초기화 오류는 `ConfigError`로 변환해 앱 기동을 멈추고,
    검색 실행 단계의 런타임 장애는 `GuidelineSearchError`로 보고해 `safe_search_guidelines`가
    `RetrievalStatus.SEARCH_ERROR`로 보수적 보류 처리할 수 있게 한다(#21).
    """


@dataclass(frozen=True)
class GuidelineHit:
    """검색된 가이드라인 구절 하나. `doc_id`·`section`은 추천 항목 `evidence`와 같다."""

    doc_id: str
    section: str
    text: str
    source_url: str


class GuidelineSearch(Protocol):
    """가이드라인 검색 어댑터가 따르는 인터페이스."""

    async def search(self, query: str, limit: int = 5) -> tuple[GuidelineHit, ...]:
        """결과 수는 `limit` 이하다.

        - `limit < 1`: `ValueError`
        - 빈 질의 또는 임계값 이상 관련 근거 없음: 빈 튜플 `()`
        - 색인 누락·손상, 모델 불일치, 추론/외부 API 장애: `GuidelineSearchError`
        """
        ...


@runtime_checkable
class EvidenceResolver(Protocol):
    """`EvidenceRef(doc_id, section)`으로 승인 원문 청크를 1:1 역추적하는 선택 계약(#21).

    `FakeGuidelineSearch`는 모의 ID(`R20`, `R23`)만 사용하므로 이 계약을 구현하지 않는다.
    """

    async def resolve_evidence(self, doc_id: str, section: str) -> GuidelineHit | None:
        """`(doc_id, section)`에 정확히 일치하는 승인 원문 청크를 돌려준다. 없으면 `None`."""
        ...
