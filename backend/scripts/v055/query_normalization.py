"""EXP-18: 임상 질의 정규화 및 제한적 한·영 개념 매핑 계층.

설계 원칙:
- 원본 질의(`raw_query`)를 항상 보존한다.
- 수치·단위(`30 kcal/kg`, `1.0 g/kg`, `400-600 mL`, `50%`, `1주`, `300 mOsm/kg` 등)와
  부정·예외 표현(`지양`, `피해`, `피해야`, `금지`, `이하`, `이상`, `초과`, `미만`, `비의도적`,
  `avoid`, `without`, `not`)을 절대 훼손하지 않는다.
- EXP-04 실패 교훈(광범위 고빈도 토큰 `1.0 1.2 g/kg`, `high protein` 등 과확장 퇴보)을 반영해
  개념적으로 다른 용어를 동일 용어로 치환하지 않으며, 모든 매핑에 출처·검토 상태를 기록한다.
- 대조군(A: 원본, B: 표면·한국어 복합명사 정규화, C: B + 제한적 한영 개념 매핑)을 명확히 분리한다.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# 보존 대상 패턴 (수치·단위 및 부정·예외 조건)
# ---------------------------------------------------------------------------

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

# 한국어 구두점·가운뎃점 정규화 (슬래시 `/`와 숫자 내부 천단위 `,`는 보호)
_PUNCT_SPACE_RE = re.compile(r"(?:(?<!\d),(?!\d)|[·•‧∙・()\[\]{};:\"'“”‘’])+")
_MULTI_SPACE_RE = re.compile(r"\s+")
_HANGUL_WORD_RE = re.compile(r"^[가-힣]+$")

# 괄호 안 영문/약어는 추출해 보존 (예: "경구영양보충(ONS)" -> "경구영양보충 ONS")
_PAREN_CONTENT_RE = re.compile(r"\(([^()]{1,64})\)")

# 일반 한국어 조사·관형형 어미 (Group B 표면 정규화: 최소 2음절 어간 보존)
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

# 한국어 임상 복합어/표현 정규화 사전 (Group B: 동일 언어 내 표면 분리·결합만 수행, 영문 미주입)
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


# ---------------------------------------------------------------------------
# EXP-18 Group C: 출처·검토 상태가 명시된 제한적 한·영 개념 매핑
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConceptMappingEntry:
    """의학 개념 매핑 단일 항목 (출처·검토 상태·의미 경계 추적)."""

    concept_id: str
    direction: str  # "ko_to_en" | "en_to_ko"
    source_patterns: tuple[str, ...]  # compact_ko (공백 제거) 또는 lowercase 영문 구절
    mapped_terms: tuple[str, ...]
    clinical_domain: str
    provenance: str
    review_status: str
    semantic_note: str


CONTROLLED_CONCEPT_MAPPINGS: tuple[ConceptMappingEntry, ...] = (
    ConceptMappingEntry(
        concept_id="CM-01",
        direction="ko_to_en",
        source_patterns=("경구영양보충", "경구영양보충제"),
        mapped_terms=("oral", "nutritional", "supplements", "ONS"),
        clinical_domain="nutrition_intervention",
        provenance="ESPEN 2022 Sec 3.2 / KJG 2019",
        review_status="approved_v0.2_revised",
        semantic_note="경구영양보충제(ONS)와 1:1 동치 영문 용어; 경장/정맥영양과 구분",
    ),
    ConceptMappingEntry(
        concept_id="CM-02",
        direction="ko_to_en",
        source_patterns=("식사강화", "강화식", "음식강화"),
        mapped_terms=("food", "fortification", "fortified", "snacks"),
        clinical_domain="nutrition_intervention",
        provenance="ESPEN 2022 R18-R19 / KJG 2019",
        review_status="candidate_for_gp_review",
        semantic_note="식품/간식 강화에 한정(고단백 처방 수치 토큰 미추가)",
    ),
    ConceptMappingEntry(
        concept_id="CM-03",
        direction="ko_to_en",
        source_patterns=("에너지필요량", "체중기준"),
        mapped_terms=("energy", "requirements", "body", "weight"),
        clinical_domain="energy_protein_baseline",
        provenance="ESPEN 2022 R1-R2",
        review_status="approved_v0.2_revised",
        semantic_note="일반 수치(30/1.0 등) 미주입; 질의 원문의 수치 보존",
    ),
    ConceptMappingEntry(
        concept_id="CM-04",
        direction="ko_to_en",
        source_patterns=("단백질",),
        mapped_terms=("protein",),
        clinical_domain="macronutrient",
        provenance="ESPEN 2022 / KHNA",
        review_status="approved_v0.2_revised",
        semantic_note="EXP-04 과확장 교훈에 따라 g/kg 수치 미주입, 단일 명사만 매핑",
    ),
    ConceptMappingEntry(
        concept_id="CM-05",
        direction="ko_to_en",
        source_patterns=("영양불량", "영양결핍"),
        mapped_terms=("malnutrition", "undernutrition"),
        clinical_domain="diagnosis",
        provenance="ESPEN 2022 / GLIM 2025",
        review_status="approved_v0.2_revised",
        semantic_note="영양불량/영양결핍 일반 개념",
    ),
    ConceptMappingEntry(
        concept_id="CM-06",
        direction="ko_to_en",
        source_patterns=("연하곤란", "사레", "질감조정", "질감조절"),
        mapped_terms=("dysphagia", "swallowing", "texture-modified"),
        clinical_domain="swallowing_care",
        provenance="ESPEN 2022 R16-R17",
        review_status="candidate_for_gp_review",
        semantic_note="연하장애 및 식이 질감 조정 개념",
    ),
    ConceptMappingEntry(
        concept_id="CM-07",
        direction="ko_to_en",
        source_patterns=("씹기", "틀니", "저작"),
        mapped_terms=("chewing", "mastication", "denture", "dental"),
        clinical_domain="oral_health",
        provenance="ESPEN 2022 R15 / GLIM 2025",
        review_status="approved_v0.2_revised",
        semantic_note="구강·저작 곤란 개념; 연하곤란과 분리",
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
        semantic_note="지나친 제한식/치료식 주의 문맥; 개별 당뇨/CKD 약물과 분리",
    ),
    ConceptMappingEntry(
        concept_id="CM-10",
        direction="ko_to_en",
        source_patterns=("치매", "인지저하"),
        mapped_terms=("dementia", "cognitive", "impairment"),
        clinical_domain="geriatric_cognition",
        provenance="ESPEN 2022 Dementia Sec",
        review_status="approved_v0.2_revised",
        semantic_note="치매·인지장애 표기 정렬",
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
        semantic_note="비의도적 체중감소 (의도적 감량과 구분)",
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
        concept_id="CM-15",
        direction="ko_to_en",
        source_patterns=(
            "영양선별",
            "영양위험선별",
            "영양평가",
            "종합평가",
            "영양목표",
            "영양중재",
        ),
        mapped_terms=("screening", "assessment", "comprehensive", "individualized", "intervention"),
        clinical_domain="screening_assessment_flow",
        provenance="ESPEN 2022 Sec 3.2.2 (R13)",
        review_status="candidate_for_gp_review",
        semantic_note="선별 양성 → 종합평가 → 개별 영양중재 흐름 용어",
    ),
    ConceptMappingEntry(
        concept_id="CM-16",
        direction="ko_to_en",
        source_patterns=("단축형",),
        mapped_terms=("short", "form", "MNA-SF"),
        clinical_domain="screening_tool",
        provenance="KJG 2019 MNA-SF / ESPEN 2022",
        review_status="candidate_for_gp_review",
        semantic_note="MNA 단축형에 한정",
    ),
    ConceptMappingEntry(
        concept_id="CM-17",
        direction="ko_to_en",
        source_patterns=("1개월", "한달"),
        mapped_terms=("month", "months"),
        clinical_domain="duration_unit",
        provenance="ESPEN 2022 R24 (at least one month)",
        review_status="candidate_for_gp_review",
        semantic_note="기간 단위 번역(수치 1은 원문에서 보존)",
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
        mapped_terms=("욕창", "영양관리팀", "고단백"),
        clinical_domain="pressure_injury",
        provenance="KHNA 2017",
        review_status="approved_v0.2_revised",
        semantic_note="영문 욕창 질의 → 국문 KHNA 연결",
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
        semantic_note="기존 query_expander.py의 'restrictive therapeutic diet' 부분일치 누락 보완",
    ),
    ConceptMappingEntry(
        concept_id="CM-22",
        direction="en_to_ko",
        source_patterns=("oral nutritional supplements", "food fortification"),
        mapped_terms=("경구영양보충", "식사강화", "강화식", "고령자"),
        clinical_domain="nutrition_intervention",
        provenance="KJG 2019 / ESPEN 2022",
        review_status="approved_v0.2_revised",
        semantic_note="ONS 및 식사 강화",
    ),
    ConceptMappingEntry(
        concept_id="CM-23",
        direction="en_to_ko",
        source_patterns=("dysphagia", "malnutrition", "dementia", "dehydration", "hydration"),
        mapped_terms=("연하곤란", "영양불량", "치매", "탈수", "수분", "고령자"),
        clinical_domain="geriatric_syndromes",
        provenance="KJG 2019 / ESPEN 2022",
        review_status="approved_v0.2_revised",
        semantic_note="고령자 핵심 증후군 영→한 보완",
    ),
)


@dataclass(frozen=True)
class NormalizedQuery:
    """EXP-18 정규화·매핑 결과 (원본·수치·부정 보존 추적 포함)."""

    raw_query: str
    surface_normalized: str
    group_b_query: str
    group_c_query: str
    preserved_units: tuple[str, ...]
    preserved_negations: tuple[str, ...]
    applied_concept_ids: tuple[str, ...]
    added_terms: tuple[str, ...]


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
    """Group B 표면 정규화: NFKC, 괄호 약어/구두점 정리, 한국어 조사·임상 복합어 분리(영문 미추가).

    Returns:
        `(clean_surface_query, group_b_bm25_query)`
    """
    nfkc = unicodedata.normalize("NFKC", query).strip()
    if not nfkc:
        return "", ""

    # 괄호 안 약어/영문을 공백으로 펼쳐 보존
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

    # 조사 제거 어간 및 한국어 복합어 확장 (영문 미주입)
    stems: list[str] = []
    for tok in raw_tokens:
        stem = _strip_surface_suffix(tok)
        stems.append(stem)
        if stem != tok and stem.lower() not in seen:
            seen.add(stem.lower())
            extra.append(stem)
        for compound, parts in _KO_SURFACE_COMPOUND_SYNONYMS:
            if compound == stem or compound == tok:
                for p in parts:
                    if p.lower() not in seen:
                        seen.add(p.lower())
                        extra.append(p)

    # 인접 2단어 결합이 한국어 복합어 사전에 있으면 결합형 추가 ("식이 제한" -> "식이제한")
    for idx in range(len(stems) - 1):
        joined = stems[idx] + stems[idx + 1]
        for compound, parts in _KO_SURFACE_COMPOUND_SYNONYMS:
            if joined == compound:
                if joined.lower() not in seen:
                    seen.add(joined.lower())
                    extra.append(joined)
                for p in parts:
                    if p.lower() not in seen:
                        seen.add(p.lower())
                        extra.append(p)

    group_b = cleaned if not extra else f"{cleaned} {' '.join(extra)}"
    return cleaned, group_b


def normalize_clinical_query(query: str) -> NormalizedQuery:
    """EXP-18 Group A/B/C 질의 정규화 및 제한적 한영 개념 매핑을 수행한다."""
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

    compact_ko = group_b.replace(" ", "")
    lowered = surface.lower()
    seen = {t.lower() for t in group_b.split()}
    applied_ids: list[str] = []
    added_terms: list[str] = []

    for entry in CONTROLLED_CONCEPT_MAPPINGS:
        matched = False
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


def verify_conditions_preserved(raw_query: str, transformed_query: str) -> bool:
    """변환 질의가 원본의 모든 수치·단위·부정/예외 표현을 경계 일치로 보존하는지 검증한다."""
    units, negations = extract_preserved_conditions(raw_query)
    norm_trans = _MULTI_SPACE_RE.sub(" ", unicodedata.normalize("NFKC", transformed_query)).lower()
    compact_trans = re.sub(r"\s+", "", norm_trans)
    for u in units:
        u_low = _MULTI_SPACE_RE.sub(" ", u.lower()).strip()
        u_regex_body = r"\s*".join(re.escape(part) for part in u_low.split())
        tail_guard = r"(?![a-z0-9/])" if u_low[-1].isascii() and u_low[-1].isalnum() else ""
        unit_pat = re.compile(rf"(?<![\d.,]){u_regex_body}{tail_guard}", re.IGNORECASE)
        if not unit_pat.search(norm_trans):
            return False
    for neg in negations:
        neg_low = neg.lower()
        if neg_low.isascii():
            pat = re.compile(rf"(?<![a-z]){re.escape(neg_low)}(?![a-z])", re.IGNORECASE)
            if not pat.search(norm_trans):
                return False
        else:
            if neg_low not in norm_trans and neg_low.replace(" ", "") not in compact_trans:
                return False
    return True
