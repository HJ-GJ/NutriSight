"""v0.5.6 서비스용 임상 질의 정규화 및 제한적 한·영 개념 매핑 (`v0.5.6-scoped-c`).

설계 원칙:
- 원본 질의(`raw_query`) 및 수치·단위·부정·예외 표현을 절대 훼손하지 않는다.
- `CM-15a`(영양선별)와 `CM-15b`(영양평가/목표) 스코핑 분리로 비선별 질의(`NS09-A` 등)의
  잡음 토큰 오염을 방지한다.
- 연구 스크립트(`scripts/`)에 의존하지 않는 순수 서비스 모듈이다.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass

NORMALIZATION_VERSION = "v0.5.6-scoped-c"

_CLINICAL_UNIT_RE = re.compile(
    r"\d+(?:,\d{3})*(?:\.\d+)?(?:\s*[-~～]\s*\d+(?:,\d{3})*(?:\.\d+)?)?\s*"
    r"(?:kcal/kg(?:/day)?|g/kg(?:/day)?|mL/kg|ml/day|mOsm/kg|mg/dL|mg/day|"
    r"kcal|mL|ml|mg|kg|g|%|주|개월|일|회)"
    r"|(?<![a-z])(?:kcal/kg|g/kg|mL/day|mOsm/kg)(?![a-z])",
    re.IGNORECASE,
)

_NEGATION_EXCEPTION_RE = re.compile(
    r"(?:지양|피해(?:야)?|금지|제한|이하|이상|초과|미만|불명확|아닌|않는|없을|없이|"
    r"비의도적|갑작스런|과도한|지나치게|"
    r"(?<![a-z])(?:avoid(?:ing)?|restrictive|nonvolitional|unintended|without|"
    r"not|no|excessive|overly|less\s+than|more\s+than|above|below|exceeding)(?![a-z]))",
    re.IGNORECASE,
)

_PUNCT_SPACE_RE = re.compile(r"(?:(?<!\d),(?!\d)|[·•‧∙・()\[\]{};:\"'“”‘’])+")
_MULTI_SPACE_RE = re.compile(r"\s+")
_HANGUL_WORD_RE = re.compile(r"^[가-힣]+$")
_PAREN_CONTENT_RE = re.compile(r"\(([^()]{1,64})\)")

_SURFACE_KO_SUFFIXES: tuple[str, ...] = (
    "에서부터",
    "에서는",
    "에서도",
    "으로는",
    "으로도",
    "에게서",
    "에서의",
    "이라는",
    "이라고",
    "같은",
    "이나",
    "부터",
    "까지",
    "에서",
    "으로",
    "에게",
    "에는",
    "에도",
    "과의",
    "와의",
    "보다",
    "처럼",
    "하고",
    "이며",
    "이다",
    "한다",
    "하는",
    "되는",
    "은",
    "는",
    "이",
    "가",
    "을",
    "를",
    "의",
    "에",
    "로",
    "와",
    "과",
    "도",
    "만",
)

_KO_SURFACE_COMPOUND_SYNONYMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("저염식", ("저염", "제한식")),
    ("당뇨식", ("당뇨", "제한식")),
    ("식이제한", ("식이", "제한", "제한식")),
    ("음식강화", ("음식", "강화", "식사강화")),
    ("식사강화", ("식사", "강화", "강화식")),
    ("강화식", ("강화", "식사", "식사강화")),
    ("경구영양보충제", ("경구", "영양", "보충", "경구영양보충")),
    ("경구영양보충", ("경구", "영양", "보충")),
    ("욕창예방", ("욕창", "예방")),
    ("상처치유", ("상처", "치유")),
    ("영양사정", ("영양", "사정")),
    ("영양평가", ("영양", "평가")),
    ("영양선별", ("영양", "선별")),
    ("영양위험", ("영양", "위험")),
    ("영양중재", ("영양", "중재")),
    ("영양목표", ("영양", "목표")),
    ("영양불량", ("영양", "불량")),
    ("영양부족", ("영양", "부족", "영양불량")),
    ("영양결핍", ("영양", "결핍", "영양불량")),
    ("식욕부진", ("식욕", "부진", "식욕저하")),
    ("식욕저하", ("식욕", "저하")),
    ("섭취감소", ("섭취", "감소")),
    ("섭취부족", ("섭취", "부족")),
    ("체중감소", ("체중", "감소")),
    ("연하곤란", ("연하", "곤란")),
    ("인지저하", ("인지", "저하")),
    ("저수분", ("저수분", "수분", "부족")),
    ("수분섭취량", ("수분", "섭취")),
    ("질감조정", ("질감", "조정", "조절")),
    ("질감조절", ("질감", "조절", "조정")),
    ("식이질감", ("식이", "질감")),
    ("치료식", ("치료", "제한식")),
)


@dataclass(frozen=True)
class ConceptMappingEntry:
    """의학 개념 매핑 단일 항목 (출처·검토 상태·의미 경계 추적)."""

    concept_id: str
    direction: str  # "ko_to_en" | "en_to_ko"
    source_patterns: tuple[str, ...]
    mapped_terms: tuple[str, ...]
    clinical_domain: str
    provenance: str
    review_status: str
    semantic_note: str


V056_CONCEPT_MAPPINGS: tuple[ConceptMappingEntry, ...] = (
    ConceptMappingEntry(
        concept_id="CM-01",
        direction="ko_to_en",
        source_patterns=("경구영양보충", "경구영양보충제"),
        mapped_terms=("oral", "nutritional", "supplements", "ONS"),
        clinical_domain="nutrition_intervention",
        provenance="ESPEN 2022 Sec 3.2 / KJG 2019",
        review_status="approved_v0.2_revised",
        semantic_note="경구영양보충제(ONS)와 1:1 동치 영문 용어",
    ),
    ConceptMappingEntry(
        concept_id="CM-02",
        direction="ko_to_en",
        source_patterns=("식사강화", "강화식", "음식강화"),
        mapped_terms=("food", "fortification", "fortified", "snacks"),
        clinical_domain="nutrition_intervention",
        provenance="ESPEN 2022 R18-R19 / KJG 2019",
        review_status="candidate_for_gp_review",
        semantic_note="식품/간식 강화에 한정",
    ),
    ConceptMappingEntry(
        concept_id="CM-03",
        direction="ko_to_en",
        source_patterns=("에너지필요량", "체중기준"),
        mapped_terms=("energy", "requirements", "body", "weight"),
        clinical_domain="energy_protein_baseline",
        provenance="ESPEN 2022 R1-R2",
        review_status="approved_v0.2_revised",
        semantic_note="일반 수치 미주입; 질의 원문 수치 보존",
    ),
    ConceptMappingEntry(
        concept_id="CM-04",
        direction="ko_to_en",
        source_patterns=("단백질",),
        mapped_terms=("protein",),
        clinical_domain="macronutrient",
        provenance="ESPEN 2022 / KHNA",
        review_status="approved_v0.2_revised",
        semantic_note="단일 명사 매핑",
    ),
    ConceptMappingEntry(
        concept_id="CM-05",
        direction="ko_to_en",
        source_patterns=("영양불량", "영양결핍"),
        mapped_terms=("malnutrition", "undernutrition"),
        clinical_domain="diagnosis",
        provenance="ESPEN 2022 / GLIM 2025",
        review_status="approved_v0.2_revised",
        semantic_note="영양불량·영양결핍",
    ),
    ConceptMappingEntry(
        concept_id="CM-06",
        direction="ko_to_en",
        source_patterns=("연하곤란", "사레", "질감조정", "질감조절"),
        mapped_terms=("dysphagia", "swallowing", "texture-modified"),
        clinical_domain="swallowing_care",
        provenance="ESPEN 2022 R16-R17",
        review_status="candidate_for_gp_review",
        semantic_note="연하장애 및 식이 질감 조정",
    ),
    ConceptMappingEntry(
        concept_id="CM-07",
        direction="ko_to_en",
        source_patterns=("씹기", "틀니", "저작"),
        mapped_terms=("chewing", "mastication", "denture", "dental"),
        clinical_domain="oral_health",
        provenance="ESPEN 2022 R15 / GLIM 2025",
        review_status="approved_v0.2_revised",
        semantic_note="구강·저작 곤란",
    ),
    ConceptMappingEntry(
        concept_id="CM-08",
        direction="ko_to_en",
        source_patterns=("식사보조", "식사시간", "식사환경"),
        mapped_terms=("mealtime", "assistance", "feeding", "environment"),
        clinical_domain="mealtime_support",
        provenance="ESPEN 2022 R14 / Dementia Sec",
        review_status="candidate_for_gp_review",
        semantic_note="식사 보조·시간·환경 지원",
    ),
    ConceptMappingEntry(
        concept_id="CM-09",
        direction="ko_to_en",
        source_patterns=("치료식", "제한식", "식이제한", "저염식", "당뇨식"),
        mapped_terms=("restrictive", "diet", "diets", "avoiding"),
        clinical_domain="diet_restriction",
        provenance="ESPEN 2022 R11 / KJG 2019",
        review_status="candidate_for_gp_review",
        semantic_note="제한식/치료식 주의 문맥",
    ),
    ConceptMappingEntry(
        concept_id="CM-10",
        direction="ko_to_en",
        source_patterns=("치매", "인지저하"),
        mapped_terms=("dementia", "cognitive", "impairment"),
        clinical_domain="geriatric_cognition",
        provenance="ESPEN 2022 Dementia Sec",
        review_status="approved_v0.2_revised",
        semantic_note="치매·인지장애",
    ),
    ConceptMappingEntry(
        concept_id="CM-11",
        direction="ko_to_en",
        source_patterns=("식욕저하", "식욕부진"),
        mapped_terms=("appetite", "anorexia", "reduced", "intake"),
        clinical_domain="appetite_intake",
        provenance="ESPEN 2022 / GLIM 2025",
        review_status="approved_v0.2_revised",
        semantic_note="식욕 저하·부진",
    ),
    ConceptMappingEntry(
        concept_id="CM-12",
        direction="ko_to_en",
        source_patterns=("탈수", "저수분", "수분섭취"),
        mapped_terms=("dehydration", "low-intake", "fluid", "hydration"),
        clinical_domain="hydration",
        provenance="ESPEN 2022 Sec 3.3",
        review_status="approved_v0.2_revised",
        semantic_note="저섭취 탈수 및 수분 관리",
    ),
    ConceptMappingEntry(
        concept_id="CM-13",
        direction="ko_to_en",
        source_patterns=("체중감소", "비의도적체중"),
        mapped_terms=("weight", "loss", "nonvolitional", "unintended"),
        clinical_domain="phenotypic_glim",
        provenance="GLIM 2025 Table 2 / Sec",
        review_status="candidate_for_gp_review",
        semantic_note="비의도적 체중감소",
    ),
    ConceptMappingEntry(
        concept_id="CM-14",
        direction="ko_to_en",
        source_patterns=("섭취감소", "섭취부족"),
        mapped_terms=("reduced", "food", "intake", "inadequate"),
        clinical_domain="etiologic_glim",
        provenance="GLIM 2025 Table 5 / ESPEN 2022",
        review_status="approved_v0.2_revised",
        semantic_note="식사·에너지 섭취 감소",
    ),
    ConceptMappingEntry(
        concept_id="CM-15a",
        direction="ko_to_en",
        source_patterns=("영양선별", "영양위험선별", "선별양성"),
        mapped_terms=("screening", "malnutrition", "nutritional"),
        clinical_domain="screening_only",
        provenance="ESPEN 2022 Sec 3.2.1-3.2.2 (R13)",
        review_status="revised_v0.5.6",
        semantic_note="영양 선별 전용 매핑",
    ),
    ConceptMappingEntry(
        concept_id="CM-15b",
        direction="ko_to_en",
        source_patterns=("영양평가", "종합평가", "영양목표", "영양사정", "영양중재"),
        mapped_terms=("assessment", "nutritional"),
        clinical_domain="assessment_goal_scoped",
        provenance="ESPEN 2022 Sec 3.2.2 / KJG 2019",
        review_status="revised_v0.5.6",
        semantic_note="일반 평가 질의에서 screening 잡음 토큰 차단",
    ),
    ConceptMappingEntry(
        concept_id="CM-16",
        direction="ko_to_en",
        source_patterns=("단축형",),
        mapped_terms=("short", "form", "MNA-SF"),
        clinical_domain="screening_tool",
        provenance="KJG 2019 MNA-SF / ESPEN 2022",
        review_status="candidate_for_gp_review",
        semantic_note="MNA 단축형",
    ),
    ConceptMappingEntry(
        concept_id="CM-17",
        direction="ko_to_en",
        source_patterns=("1개월", "한달"),
        mapped_terms=("month", "months"),
        clinical_domain="duration_unit",
        provenance="ESPEN 2022 R24 (at least one month)",
        review_status="candidate_for_gp_review",
        semantic_note="기간 단위",
    ),
    ConceptMappingEntry(
        concept_id="CM-18",
        direction="ko_to_en",
        source_patterns=("욕창", "상처치유"),
        mapped_terms=("pressure", "injury", "ulcer", "wound"),
        clinical_domain="pressure_injury",
        provenance="KHNA 2017 / ESPEN 2022",
        review_status="approved_v0.2_revised",
        semantic_note="욕창·상처 치유",
    ),
    ConceptMappingEntry(
        concept_id="CM-19",
        direction="ko_to_en",
        source_patterns=("영양관리팀", "다학제"),
        mapped_terms=("multidisciplinary", "nutrition", "support", "team"),
        clinical_domain="care_team",
        provenance="KHNA 2017 / ESPEN 2022",
        review_status="approved_v0.2_revised",
        semantic_note="다학제 영양지원팀",
    ),
    ConceptMappingEntry(
        concept_id="CM-20",
        direction="en_to_ko",
        source_patterns=("pressure injury", "pressure ulcer"),
        mapped_terms=("욕창", "욕창예방", "욕창발생위험", "고단백"),
        clinical_domain="pressure_injury",
        provenance="KHNA 2017",
        review_status="revised_v0.5.6",
        semantic_note="영문 욕창 질의 → 국문 KHNA 표준 어휘",
    ),
    ConceptMappingEntry(
        concept_id="CM-21",
        direction="en_to_ko",
        source_patterns=(
            "restrictive diet",
            "restrictive therapeutic diet",
            "therapeutic diet",
            "low salt",
            "diabetic diet",
        ),
        mapped_terms=("치료식", "제한식", "저염식", "당뇨식", "고령자"),
        clinical_domain="diet_restriction",
        provenance="KJG 2019 p.3 / ESPEN 2022 R11",
        review_status="candidate_for_gp_review",
        semantic_note="제한적 치료식 주의",
    ),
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
        semantic_note="단수·복수 ONS 및 식사 강화",
    ),
    ConceptMappingEntry(
        concept_id="CM-23",
        direction="en_to_ko",
        source_patterns=("dysphagia", "malnutrition", "dementia", "dehydration", "hydration"),
        mapped_terms=("연하곤란", "영양불량", "치매", "탈수", "수분", "고령자"),
        clinical_domain="geriatric_syndromes",
        provenance="KJG 2019 / ESPEN 2022",
        review_status="approved_v0.2_revised",
        semantic_note="고령자 핵심 증후군",
    ),
    ConceptMappingEntry(
        concept_id="CM-24",
        direction="en_to_ko",
        source_patterns=("nutrition assessment", "nutritional assessment"),
        mapped_terms=("영양사정", "영양평가", "영양상태"),
        clinical_domain="nutrition_assessment",
        provenance="KHNA 2017 / KJG 2019",
        review_status="candidate_for_gp_review_v0.5.6",
        semantic_note="영문 영양사정 → 국문 지침 표준 용어",
    ),
    ConceptMappingEntry(
        concept_id="CM-25",
        direction="en_to_ko",
        source_patterns=("multidisciplinary team", "nutrition support"),
        mapped_terms=("다학제", "영양지원", "영양관리팀"),
        clinical_domain="care_team",
        provenance="KHNA 2017 / ESPEN 2022",
        review_status="candidate_for_gp_review_v0.5.6",
        semantic_note="다학제 영양지원팀",
    ),
)


@dataclass(frozen=True)
class NormalizedQuery:
    """임상 질의 정규화 및 한·영 개념 매핑 결과."""

    raw_query: str
    surface_normalized: str
    group_b_query: str
    group_c_query: str
    preserved_units: tuple[str, ...]
    preserved_negations: tuple[str, ...]
    applied_concept_ids: tuple[str, ...]
    added_terms: tuple[str, ...]


def normalization_rules_sha256() -> str:
    """동결 매니페스트 및 색인 메타 추적용 규칙 SHA-256."""
    payload = [
        {
            "id": entry.concept_id,
            "dir": entry.direction,
            "src": list(entry.source_patterns),
            "tgt": list(entry.mapped_terms),
        }
        for entry in V056_CONCEPT_MAPPINGS
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def extract_preserved_conditions(query: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """질의에서 임상 수치·단위와 부정·예외 조건 표현을 추출한다."""
    nfkc = unicodedata.normalize("NFKC", query)
    units = tuple(
        dict.fromkeys(
            _MULTI_SPACE_RE.sub(" ", m.group(0)).strip() for m in _CLINICAL_UNIT_RE.finditer(nfkc)
        )
    )
    negations = tuple(
        dict.fromkeys(
            _MULTI_SPACE_RE.sub(" ", m.group(0)).strip()
            for m in _NEGATION_EXCEPTION_RE.finditer(nfkc)
        )
    )
    return units, negations


def _strip_surface_suffix(word: str) -> str:
    if len(word) < 3 or not _HANGUL_WORD_RE.match(word):
        return word
    for suffix in _SURFACE_KO_SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 2:
            return word[: -len(suffix)]
    return word


def normalize_surface_query(query: str) -> tuple[str, str]:
    """NFKC, 괄호 약어 보존, 조사 제거, 한국어 복합어 표면 정규화를 수행한다."""
    nfkc = unicodedata.normalize("NFKC", query).strip()
    if not nfkc:
        return "", ""

    paren_terms = [
        _MULTI_SPACE_RE.sub(" ", m.group(1)).strip() for m in _PAREN_CONTENT_RE.finditer(nfkc)
    ]
    cleaned = _PUNCT_SPACE_RE.sub(" ", nfkc)
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned).strip()

    raw_tokens = cleaned.split()
    seen: set[str] = {t.lower() for t in raw_tokens}
    extra: list[str] = []

    for term in paren_terms:
        for part in term.split():
            if part.lower() not in seen:
                seen.add(part.lower())
                extra.append(part)

    stems: list[str] = []
    for tok in raw_tokens:
        stem = _strip_surface_suffix(tok)
        stems.append(stem)
        if stem != tok and stem.lower() not in seen:
            seen.add(stem.lower())
            extra.append(stem)
        for compound, parts in _KO_SURFACE_COMPOUND_SYNONYMS:
            if compound in (stem, tok):
                for part in parts:
                    if part.lower() not in seen:
                        seen.add(part.lower())
                        extra.append(part)

    for idx in range(len(stems) - 1):
        joined = stems[idx] + stems[idx + 1]
        for compound, parts in _KO_SURFACE_COMPOUND_SYNONYMS:
            if joined == compound:
                if joined.lower() not in seen:
                    seen.add(joined.lower())
                    extra.append(joined)
                for part in parts:
                    if part.lower() not in seen:
                        seen.add(part.lower())
                        extra.append(part)

    group_b = cleaned if not extra else f"{cleaned} {' '.join(extra)}"
    return cleaned, group_b


def normalize_clinical_query_v056(query: str) -> NormalizedQuery:
    """v0.5.6 스코핑 정제 임상 질의 정규화(`surface` + 제한적 한·영 개념 매핑)를 수행한다."""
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
    seen: set[str] = {t.lower() for t in group_b.split()}
    applied_ids: list[str] = []
    added_terms: list[str] = []

    for entry in V056_CONCEPT_MAPPINGS:
        matched = (
            any(pat in compact_ko for pat in entry.source_patterns)
            if entry.direction == "ko_to_en"
            else any(pat in lowered for pat in entry.source_patterns)
        )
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


def verify_conditions_preserved(norm: NormalizedQuery) -> bool:
    """원본의 모든 수치·단위·부정 표현이 정규화된 질의에 손실 없이 남았는지 검증한다."""
    haystack = unicodedata.normalize("NFKC", norm.group_c_query).lower()
    for token in norm.preserved_units:
        if token.lower() not in haystack:
            return False
    for token in norm.preserved_negations:
        if token.lower() not in haystack:
            return False
    return True
