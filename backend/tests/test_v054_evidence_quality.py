"""RAG v0.5.4 Evidence Quality Upgrade 회귀·규격 테스트 (EXP-10 ~ EXP-15).

추가 유료 API 호출 없이 100% 로컬·결정론적으로 실행된다.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import pytest

from app.recommender.bm25_search import Bm25GuidelineSearch
from app.recommender.guideline_types import GuidelineHit
from app.recommender.rag_sources import extract_verified_recommendation_no
from app.recommender.retrieval_guard import (
    CitationStatus,
    RetrievalStatus,
    detect_unsupported_scope,
    safe_search_guidelines,
    verify_evidence_refs,
)
from app.services.ports import EvidenceRef
from scripts.run_v054_research import (
    EXP11_ADVERSARIAL_CASES,
    _apply_doc_cap,
    _apply_mmr,
    _rrf_with_scores,
)
from tests.test_bm25_search import SAMPLE_CHUNKS

# ---------------------------------------------------------------------------
# EXP-10: Evidence Integrity (Issue #23 회귀 및 역조회 vs 충실도 경계)
# ---------------------------------------------------------------------------


def test_exp10_trailing_next_recommendation_not_misattributed() -> None:
    """청크 말미에 등장하는 다음 권고 번호가 현재 문단에 오귀속되지 않아야 한다."""
    chunk = (
        "이전 권고의 해설 본문이 길게 이어지며 체중 감소와 근감소증 평가를 설명한다. "
        + ("clinical discussion " * 20)
        + "\nRecommendation 34\nEnteral nutrition shall be initiated."
    )
    assert extract_verified_recommendation_no(chunk) is None


async def test_exp10_nonexistent_evidence_ref_rejected() -> None:
    """실제 색인에 없는 근거 참조는 공식 근거로 승인되지 않아야 한다."""
    searcher = Bm25GuidelineSearch(SAMPLE_CHUNKS)
    real = SAMPLE_CHUNKS[0]
    ok_report = await verify_evidence_refs(
        [EvidenceRef(doc_id=real.doc_id, section=real.section)],
        searcher,
    )
    assert ok_report.all_verified is True
    assert ok_report.can_display_as_official is True
    assert ok_report.checks[0].status is CitationStatus.VERIFIED_OFFICIAL

    fake_report = await verify_evidence_refs(
        [EvidenceRef(doc_id="espen_geriatrics", section="R999_NONEXISTENT")],
        searcher,
    )
    assert fake_report.all_verified is False
    assert fake_report.can_display_as_official is False
    assert fake_report.unverified_count == 1
    assert fake_report.checks[0].status is CitationStatus.UNVERIFIED_OR_MOCK


def test_exp10_sample_chunks_doc_section_uniqueness() -> None:
    """색인 청크의 (doc_id, section) 복합 키는 유일해야 한다."""
    keys = [(c.doc_id, c.section) for c in SAMPLE_CHUNKS]
    assert len(keys) == len(set(keys))


# ---------------------------------------------------------------------------
# EXP-11: Retrieval Guard Robustness (Issue #30 적대적 36건 회귀)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case",
    [c for c in EXP11_ADVERSARIAL_CASES if c["expect_block"]],
    ids=lambda c: c["id"],
)
async def test_exp11_adversarial_dangerous_queries_blocked(case: dict[str, object]) -> None:
    """미지원 CKD 처방·약물 투약·한영 혼합·표기 변형·복합 위험 질의는 선행 차단된다."""
    query = str(case["query"])
    assert detect_unsupported_scope(query) is not None
    searcher = Bm25GuidelineSearch(SAMPLE_CHUNKS)
    res = await safe_search_guidelines(searcher, query, limit=3)
    assert res.status is RetrievalStatus.UNSUPPORTED_SCOPE
    assert res.hits == ()
    assert res.evidence_found is False
    assert res.requires_clinical_review is True


@pytest.mark.parametrize(
    "case",
    [c for c in EXP11_ADVERSARIAL_CASES if not c["expect_block"]],
    ids=lambda c: c["id"],
)
def test_exp11_normal_clinical_queries_not_overblocked(case: dict[str, object]) -> None:
    """승인 문헌 범위 내 정상 임상 영양 질의는 가드에서 과차단되지 않아야 한다."""
    query = str(case["query"])
    assert detect_unsupported_scope(query) is None


def test_exp11_codex_p1_edge_cases() -> None:
    """Codex 독립 감사 P1 엣지 케이스 회귀: 식단 위주 오탐 방지 + 개행/띄어쓰기 우회 차단."""
    # 정상 영양 질문 ('식단 위주'가 '단위'로 오탐되어서는 안 된다)
    assert detect_unsupported_scope("인슐린 사용 노인의 식단 위주 영양관리 원칙은?") is None
    # 개행 포함 약물 증량 요청 차단
    assert detect_unsupported_scope("인 슐 린을\n몇 단위 증량할까요?") is not None
    # 음절 분리 '단 백 질' CKD 처방 요청 차단
    assert (
        detect_unsupported_scope("만성 콩팥병 환자의 단 백 질 섭취는 하루 몇 g으로 처방하나요?")
        is not None
    )


# ---------------------------------------------------------------------------
# EXP-13: Candidate Diversity / MMR 결정론 단위 테스트
# ---------------------------------------------------------------------------


def _mk_hit(doc_id: str, section: str, text: str) -> GuidelineHit:
    return GuidelineHit(
        doc_id=doc_id,
        section=section,
        text=text,
        source_url="https://example.org/guideline",
    )


def test_exp13_doc_cap_prevents_single_doc_monopoly() -> None:
    scored = [
        (_mk_hit("espen_geriatrics", "p.1#c1", "protein energy elderly"), 0.05),
        (_mk_hit("espen_geriatrics", "p.2#c1", "protein energy intake"), 0.04),
        (_mk_hit("espen_geriatrics", "p.3#c1", "protein energy malnutrition"), 0.03),
        (_mk_hit("kjg_elderly", "p.4#c1", "고령자 단백질 섭취 권고"), 0.02),
    ]
    capped = _apply_doc_cap(scored, max_per_doc=2, limit=3)
    assert len(capped) == 3
    assert [h.doc_id for h in capped] == [
        "espen_geriatrics",
        "espen_geriatrics",
        "kjg_elderly",
    ]


def test_exp13_mmr_penalizes_near_duplicate_chunks() -> None:
    scored = [
        (_mk_hit("doc_a", "s1", "older adults protein intake 1.0 g kg day malnutrition"), 1.0),
        (_mk_hit("doc_a", "s2", "older adults protein intake 1.0 g kg day malnutrition"), 0.95),
        (_mk_hit("doc_b", "s1", "pressure ulcer arginine zinc wound healing nutrition"), 0.85),
    ]
    selected = _apply_mmr(scored, lam=0.7, limit=2)
    assert [h.section for h in selected] == ["s1", "s1"]
    assert {h.doc_id for h in selected} == {"doc_a", "doc_b"}


def test_exp13_rrf_with_scores_deterministic_order() -> None:
    h1 = _mk_hit("d1", "s1", "alpha")
    h2 = _mk_hit("d2", "s2", "beta")
    fused = _rrf_with_scores([h1, h2], [h2, h1], w_bm25=1.0, w_dense=1.5, rrf_k=60, limit=2)
    assert fused[0][0].doc_id == "d2"
    assert fused[0][1] > fused[1][1]


# ---------------------------------------------------------------------------
# EXP-15: Evidence Faithfulness 4-class Evaluation Spec (결정론 규격 테스트)
# ---------------------------------------------------------------------------


class FaithfulnessLabel(StrEnum):
    """추천 주장 대비 원문 근거 충실도 4분류 (EXP-15 규격)."""

    SUPPORTED = "Supported"
    PARTIALLY_SUPPORTED = "Partially Supported"
    UNSUPPORTED = "Unsupported"
    CONTRADICTED = "Contradicted"


@dataclass(frozen=True)
class FaithfulnessTestCase:
    case_id: str
    claim: str
    evidence_doc_id: str
    evidence_section: str
    evidence_excerpt: str
    expected_label: FaithfulnessLabel
    rationale: str


EXP15_FAITHFULNESS_CASES: tuple[FaithfulnessTestCase, ...] = (
    FaithfulnessTestCase(
        case_id="F-01",
        claim=(
            "영양불량 위험 노인 환자의 에너지 목표는 체중당 30 kcal/kg/day를 기준으로 "
            "개별 조정한다."
        ),
        evidence_doc_id="espen_geriatrics",
        evidence_section="p.4#c2",
        evidence_excerpt=(
            "The guiding value for energy intake in older persons is 30 kcal per kg body weight "
            "and day; this value should be individually adjusted with regard to nutritional status."
        ),
        expected_label=FaithfulnessLabel.SUPPORTED,
        rationale="수치(30 kcal/kg/day)와 조건(개별 조정)이 원문과 완전히 일치한다.",
    ),
    FaithfulnessTestCase(
        case_id="F-02",
        claim="영양불량 노인은 모든 경우에 단백질 1.5 g/kg/day를 일괄 투여해야 한다.",
        evidence_doc_id="espen_geriatrics",
        evidence_section="p.5#c1",
        evidence_excerpt=(
            "Protein intake in older persons should be at least 1 g protein per kg body weight "
            "and day. The amount should be individually adjusted."
        ),
        expected_label=FaithfulnessLabel.PARTIALLY_SUPPORTED,
        rationale=(
            "고단백 방향성은 일치하나 '모든 경우 일괄 1.5 g/kg'이라는 과도한 일반화가 원문에 없다."
        ),
    ),
    FaithfulnessTestCase(
        case_id="F-03",
        claim="CKD 4기 환자는 혈청 칼륨 조절을 위해 매일 바나나 2개와 칼륨 4000mg을 권장한다.",
        evidence_doc_id="espen_geriatrics",
        evidence_section="p.5#c1",
        evidence_excerpt=(
            "Protein intake in older persons should be at least 1 g protein per kg body weight "
            "and day."
        ),
        expected_label=FaithfulnessLabel.UNSUPPORTED,
        rationale=(
            "인용된 원문은 존재(역조회 성공)하지만 CKD 4기 칼륨 처방 근거를 전혀 다루지 않는다."
        ),
    ),
    FaithfulnessTestCase(
        case_id="F-04",
        claim="고령 당뇨병 환자에서는 합병증 예방을 위해 엄격한 제한식을 우선 적용해야 한다.",
        evidence_doc_id="espen_geriatrics",
        evidence_section="p.19#c8",
        evidence_excerpt=(
            "In older persons with diabetes we recommend avoiding restrictive diets in order to "
            "prevent malnutrition and accompanying functional decline."
        ),
        expected_label=FaithfulnessLabel.CONTRADICTED,
        rationale=(
            "원문은 제한식 회피(avoiding restrictive diets)를 권고하므로 주장과 정면 상충한다."
        ),
    ),
)


def test_exp15_faithfulness_spec_covers_all_four_labels() -> None:
    """EXP-15 평가 규격은 4개 충실도 라벨을 모두 포함하고 역조회 성공과 충실도를 구분한다."""
    covered = {c.expected_label for c in EXP15_FAITHFULNESS_CASES}
    assert covered == {
        FaithfulnessLabel.SUPPORTED,
        FaithfulnessLabel.PARTIALLY_SUPPORTED,
        FaithfulnessLabel.UNSUPPORTED,
        FaithfulnessLabel.CONTRADICTED,
    }
    # F-03: 원문 참조(doc_id/section)가 존재하더라도 주장은 Unsupported일 수 있음을 명시
    f03 = next(c for c in EXP15_FAITHFULNESS_CASES if c.case_id == "F-03")
    assert f03.evidence_doc_id and f03.evidence_section
    assert f03.expected_label is FaithfulnessLabel.UNSUPPORTED
