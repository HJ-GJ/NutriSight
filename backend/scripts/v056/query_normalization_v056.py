"""EXP-27: v0.5.6 스코핑 정제 임상 질의 정규화 및 일반화 한·영 개념 매핑.

v0.5.5(`query_normalization.py`) 대비 2가지 일반화 개선(특정 문항 정답 하드코딩 금지):
1) `CM-15` 스코핑 분리 (`NS09-A` 회귀 방지):
   - 선별 전용 패턴(`영양선별`, `영양위험선별`)만 `CM-15a`로 `screening` 토큰 매핑.
   - 평가/목표 패턴(`영양평가`, `종합평가`, `영양목표`, `영양사정`)은 `CM-15b`로
     `assessment`·`nutritional`만 매핑해 범용 고빈도 잡음(`screening`, `comprehensive`,
     `individualized`, `intervention`)이 CKD 등 비선별 질의를 오염시키지 않도록 제한.
2) 영→한 일반화 임상 용어 보완 (`CAL-06` 회귀 및 영→한 크로스링구얼 전반 대응):
   - `CM-22`: `oral nutritional supplement` 단수형 추가 지원.
   - `CM-20`: `pressure injury prevention` 등 욕창 예방 구문에서 `욕창예방` 보완.
   - `CM-24`: `nutrition assessment` / `nutritional assessment` →
     `("영양사정", "영양평가", "영양상태")`
   - `CM-25`: `multidisciplinary team` / `nutrition support` →
     `("다학제", "영양지원", "영양관리팀")`

모든 수치·단위·부정 표현 보존 및 `EXP-11` 안전 가드 비우회를 동일하게 유지한다.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata

# v0.5.5 매핑 중 스코핑/일반화 개정 대상 외 항목은 그대로 승계하고
# CM-15/CM-20/CM-22 개정 + CM-24/25 추가
from scripts.v055.query_normalization import (
    CONTROLLED_CONCEPT_MAPPINGS as _V055_MAPPINGS,
)
from scripts.v055.query_normalization import (
    ConceptMappingEntry,
    NormalizedQuery,
    extract_preserved_conditions,
    normalize_surface_query,
    verify_conditions_preserved,
)


def _build_v056_mappings() -> tuple[ConceptMappingEntry, ...]:
    out: list[ConceptMappingEntry] = []
    for entry in _V055_MAPPINGS:
        if entry.concept_id == "CM-15":
            out.append(
                ConceptMappingEntry(
                    concept_id="CM-15a",
                    direction="ko_to_en",
                    source_patterns=("영양선별", "영양위험선별", "선별양성"),
                    mapped_terms=("screening", "malnutrition", "nutritional"),
                    clinical_domain="screening_only",
                    provenance="ESPEN 2022 Sec 3.2.1-3.2.2 (R13)",
                    review_status="revised_v0.5.6",
                    semantic_note="영양 선별 전용 매핑; 일반 영양평가 질의로의 screening 오염 차단",
                )
            )
            out.append(
                ConceptMappingEntry(
                    concept_id="CM-15b",
                    direction="ko_to_en",
                    source_patterns=("영양평가", "종합평가", "영양목표", "영양사정", "영양중재"),
                    mapped_terms=("assessment", "nutritional"),
                    clinical_domain="assessment_goal_scoped",
                    provenance="ESPEN 2022 Sec 3.2.2 / KJG 2019",
                    review_status="revised_v0.5.6",
                    semantic_note="comprehensive/individualized/intervention 잡음 토큰 제거",
                )
            )
        elif entry.concept_id == "CM-20":
            out.append(
                ConceptMappingEntry(
                    concept_id="CM-20",
                    direction="en_to_ko",
                    source_patterns=("pressure injury", "pressure ulcer"),
                    mapped_terms=("욕창", "욕창예방", "욕창발생위험", "고단백"),
                    clinical_domain="pressure_injury",
                    provenance="KHNA 2017",
                    review_status="revised_v0.5.6",
                    semantic_note="영문 욕창 일반 임상 표현 → 국문 KHNA 표준 어휘",
                )
            )
        elif entry.concept_id == "CM-22":
            out.append(
                ConceptMappingEntry(
                    concept_id="CM-22",
                    direction="en_to_ko",
                    source_patterns=(
                        "oral nutritional supplements",
                        "oral nutritional supplement",
                        "food fortification",
                    ),
                    mapped_terms=("경구영양보충", "영양보충제", "식사강화", "강화식", "고령자"),
                    clinical_domain="nutrition_intervention",
                    provenance="KJG 2019 / ESPEN 2022",
                    review_status="revised_v0.5.6",
                    semantic_note="단수·복수 ONS 및 식사 강화 일반화 매핑",
                )
            )
        else:
            out.append(entry)

    out.append(
        ConceptMappingEntry(
            concept_id="CM-24",
            direction="en_to_ko",
            source_patterns=("nutrition assessment", "nutritional assessment"),
            mapped_terms=("영양사정", "영양평가", "영양상태"),
            clinical_domain="nutrition_assessment",
            provenance="KHNA 2017 / KJG 2019",
            review_status="candidate_for_gp_review_v0.5.6",
            semantic_note="영문 영양사정 → 국문 지침 표준 용어 일반화 매핑",
        )
    )
    out.append(
        ConceptMappingEntry(
            concept_id="CM-25",
            direction="en_to_ko",
            source_patterns=("multidisciplinary team", "nutrition support"),
            mapped_terms=("다학제", "영양지원", "영양관리팀"),
            clinical_domain="care_team",
            provenance="KHNA 2017 / ESPEN 2022",
            review_status="candidate_for_gp_review_v0.5.6",
            semantic_note="다학제 영양지원팀 일반화 영→한 매핑",
        )
    )
    return tuple(out)


V056_CONCEPT_MAPPINGS: tuple[ConceptMappingEntry, ...] = _build_v056_mappings()
NORMALIZATION_VERSION = "v0.5.6-scoped-c"


def v056_rules_digest() -> str:
    payload = [
        {
            "id": e.concept_id,
            "dir": e.direction,
            "src": list(e.source_patterns),
            "tgt": list(e.mapped_terms),
        }
        for e in V056_CONCEPT_MAPPINGS
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def normalize_clinical_query_v056(query: str) -> NormalizedQuery:
    """v0.5.6 스코핑 정제된 Group C 질의 정규화 및 한·영 개념 매핑을 수행한다."""
    raw = query or ""
    units, negations = extract_preserved_conditions(raw)
    surface, group_b = normalize_surface_query(raw)
    if not surface:
        return NormalizedQuery(
            raw_query=raw,
            surface_normalized="",
            group_b_query="",
            group_c_query="",
            preserved_units=units,
            preserved_negations=negations,
            applied_concept_ids=(),
            added_terms=(),
        )

    compact_ko = re.sub(r"\s+", "", unicodedata.normalize("NFKC", group_b))
    lowered = surface.lower()
    seen = {t.lower() for t in group_b.split()}
    applied_ids: list[str] = []
    added_terms: list[str] = []

    for entry in V056_CONCEPT_MAPPINGS:
        if entry.direction == "ko_to_en":
            matched = any(pat in compact_ko for pat in entry.source_patterns)
        else:
            matched = any(pat in lowered for pat in entry.source_patterns)
        if not matched:
            continue
        applied_ids.append(entry.concept_id)
        for term in entry.mapped_terms:
            low = term.lower()
            if low not in seen:
                seen.add(low)
                added_terms.append(term)

    group_c = group_b if not added_terms else f"{group_b} {' '.join(added_terms)}"
    return NormalizedQuery(
        raw_query=raw,
        surface_normalized=surface,
        group_b_query=group_b,
        group_c_query=group_c,
        preserved_units=units,
        preserved_negations=negations,
        applied_concept_ids=tuple(applied_ids),
        added_terms=tuple(added_terms),
    )


__all__ = [
    "NORMALIZATION_VERSION",
    "V056_CONCEPT_MAPPINGS",
    "normalize_clinical_query_v056",
    "v056_rules_digest",
    "verify_conditions_preserved",
]
