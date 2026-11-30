"""EXP-19: 통제된 규칙 기반 임상 질의 분해(Controlled Query Decomposition).

설계 원칙:
- 정답 라벨이나 특정 문헌 ID를 절대 참조하지 않는 순수 언어·임상 구문 규칙 기반.
- 단일 개념 질의는 불필요하게 분해하지 않는다(`is_decomposed=False`).
- 복합 임상 질의만 2~3개의 검색 가능한 하위 개념으로 분리하며,
  환자군·질환 앵커(`노인`, `고령자`, `욕창`, `GLIM`, `ESPEN` 등)와
  수치·단위·부정 표현이 누락되지 않도록 보존한다.
- 안전 경계: 원본 질의와 분해된 모든 하위 질의가 `detect_unsupported_scope()`를 통과해야 한다.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.recommender.retrieval_guard import detect_unsupported_scope
from scripts.v055.query_normalization import extract_preserved_conditions

_SPACE_RE = re.compile(r"\s+")

# 환자군/도메인 앵커 패턴 (분해된 하위 절에 맥락이 빠졌을 때 보강)
_ANCHOR_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"고령\s*입원\s*환자|고령\s*환자|노인\s*환자|노쇠\s*노인|고령자|노인"),
        "고령 노인 환자",
    ),
    (re.compile(r"욕창(?:\s*위험|\s*예방|\s*환자)?"), "욕창"),
    (re.compile(r"\bGLIM\b", re.IGNORECASE), "GLIM"),
    (re.compile(r"\bESPEN\b", re.IGNORECASE), "ESPEN"),
    (re.compile(r"\bMNA(?:-SF)?\b", re.IGNORECASE), "MNA"),
    (
        re.compile(r"\b(?:older\s+(?:adults|persons|patients)|elderly)\b", re.IGNORECASE),
        "older adults",
    ),
)

# 단일 명사구/수치 범위 내 접속은 분리하지 않는다 (예: "치매나 인지저하", "400에서 600 mL")
_SPLIT_CONNECTOR_RE = re.compile(
    r"\s*(?:,\s*|(?<=[^\d\s])\s+및\s+|(?<=[^\d\s])\s+과\s+함께\s+|(?<=[^\d\s])\s+와\s+함께\s+|"
    r"(?<=[^\d\s])\s+그리고\s+|\s+and\s+)\s*",
    re.IGNORECASE,
)

# '과/와'가 긴 임상 구절을 연결할 때 사용하는 보조 분리기 ('초과/결과/효과/통과' 제외)
_KO_CONJ_SPLIT_RE = re.compile(r"(?<=[가-힣A-Za-z0-9\)])(?<!초)(?<!결)(?<!효)(?<!통)(?:과|와)\s+")
_EN_CONDITIONAL_PREFIX_RE = re.compile(r"^\s*(?:if|when|while|although|because|since)\b", re.I)

_KO_INTRA_LIST_ITEMS = frozenset(
    {
        "에너지",
        "단백질",
        "수분",
        "비타민",
        "아연",
        "칼륨",
        "인",
        "나트륨",
        "치매",
        "인지저하",
        "식사",
        "체중",
        "근감소",
    }
)

_TRAILING_STOPWORDS = frozenset({"권고", "기준", "평가", "문제", "요건", "원칙", "관리", "방법"})


@dataclass(frozen=True)
class DecomposedQuery:
    """통제 질의 분해 결과."""

    raw_query: str
    is_decomposed: bool
    reason: str
    anchor_context: str
    subqueries: tuple[str, ...]
    preserved_units: tuple[str, ...]
    preserved_negations: tuple[str, ...]


def _content_tokens(text: str) -> list[str]:
    return [
        t
        for t in re.findall(r"[0-9a-zA-Z가-힣%/]+", text)
        if len(t) >= 2 and t not in _TRAILING_STOPWORDS
    ]


def _extract_anchor(query: str) -> str:
    anchors: list[str] = []
    for pat, label in _ANCHOR_PATTERNS:
        if pat.search(query) and label not in anchors:
            anchors.append(label)
    return " ".join(anchors[:2])


def _looks_like_single_pair(left: str, right: str) -> bool:
    """'치매와 인지저하', '체중 감소와 근육량 감소' 같은 단일 개념 쌍은 분해하지 않는다."""
    ltoks = _content_tokens(left)
    rtoks = _content_tokens(right)
    if len(ltoks) < 2 or len(rtoks) < 2:
        return True
    if any(t in _KO_INTRA_LIST_ITEMS for t in ltoks[-1:]) and len(rtoks) <= 2:
        return True
    if "?" in right and len(ltoks) <= 3:
        return True
    return False


def _attach_anchor_and_trailing_intent(
    clause: str,
    *,
    anchor: str,
    global_intent: str,
) -> str:
    c = _SPACE_RE.sub(" ", clause).strip(" ,·.")
    parts: list[str] = []
    if anchor:
        for a_tok in anchor.split():
            if a_tok.lower() not in c.lower():
                parts.append(a_tok)
    parts.append(c)
    if global_intent and global_intent not in c:
        parts.append(global_intent)
    return _SPACE_RE.sub(" ", " ".join(parts)).strip()


def decompose_clinical_query(query: str, *, max_subqueries: int = 3) -> DecomposedQuery:
    """복합 임상 질의를 최대 `max_subqueries`개의 하위 검색 질의로 통제 분해한다."""
    raw = unicodedata.normalize("NFKC", query or "").strip()
    units, negations = extract_preserved_conditions(raw)
    if not raw:
        return DecomposedQuery(
            raw_query=query,
            is_decomposed=False,
            reason="empty_query",
            anchor_context="",
            subqueries=(),
            preserved_units=units,
            preserved_negations=negations,
        )

    # 의문문/영문 조건절 단일 질문은 분리하지 않음
    if (raw.endswith("?") and " 및 " not in raw and "," not in raw) or (
        _EN_CONDITIONAL_PREFIX_RE.match(raw) and raw.endswith("?")
    ):
        return DecomposedQuery(
            raw_query=raw,
            is_decomposed=False,
            reason="single_focused_question",
            anchor_context=_extract_anchor(raw),
            subqueries=(),
            preserved_units=units,
            preserved_negations=negations,
        )

    anchor = _extract_anchor(raw)
    stripped_toks = raw.rstrip("?.! ").split()
    last_tok = stripped_toks[-1] if stripped_toks else ""
    global_intent = last_tok if last_tok in _TRAILING_STOPWORDS else ""

    # 1단계: 명시적 다중 절 구분자('및', ',', '와 함께', 'and') 기준 분할
    clauses = [c.strip() for c in _SPLIT_CONNECTOR_RE.split(raw) if c.strip()]

    # 선행 부정/회피 술어(예: "avoid X and Y")가 첫 절에만 걸릴 때 후속 절로 전파
    lead_neg_match = re.match(r"^\s*(avoid|without|do\s+not|never)\b\s+", raw, re.IGNORECASE)
    lead_neg = lead_neg_match.group(1) if lead_neg_match else ""

    # 2단계: 각 긴 절(>=24자) 내부의 구절 간 '과/와' 추가 분해 (단일 명사 쌍은 제외)
    refined: list[str] = []
    for cl in clauses:
        if len(cl) >= 24:
            cand_parts = [p.strip() for p in _KO_CONJ_SPLIT_RE.split(cl) if p.strip()]
            if len(cand_parts) >= 2 and all(
                not _looks_like_single_pair(cand_parts[i], cand_parts[i + 1])
                for i in range(len(cand_parts) - 1)
            ):
                refined.extend(cand_parts)
                continue
        refined.append(cl)
    clauses = refined

    # 짧은 절 병합: 내용 토큰 2개 미만인 잔여 절은 직전 절에 병합
    merged: list[str] = []
    for cl in clauses:
        if merged and len(_content_tokens(cl)) < 2:
            merged[-1] = f"{merged[-1]} {cl}".strip()
        else:
            merged.append(cl)

    # 유효한 다중 절(각 절 내용 토큰 >= 2, 최종 2개 이상)만 분해 채택
    meaningful = [c for c in merged if len(_content_tokens(c)) >= 2]
    if len(meaningful) < 2:
        return DecomposedQuery(
            raw_query=raw,
            is_decomposed=False,
            reason="single_concept_preserved",
            anchor_context=anchor,
            subqueries=(),
            preserved_units=units,
            preserved_negations=negations,
        )

    # 최대 상한 초과 시 뒤 절을 묶어 과분할 방지
    if len(meaningful) > max_subqueries:
        head = meaningful[: max_subqueries - 1]
        tail = " ".join(meaningful[max_subqueries - 1 :])
        meaningful = [*head, tail]

    subqueries: list[str] = []
    seen_sq: set[str] = {raw.lower()}
    for idx, cl in enumerate(meaningful):
        clause_text = cl
        if (
            idx > 0
            and lead_neg
            and not re.search(rf"(?<![a-z]){re.escape(lead_neg.lower())}(?![a-z])", cl.lower())
        ):
            clause_text = f"{lead_neg} {cl}"
        sq = _attach_anchor_and_trailing_intent(
            clause_text,
            anchor=anchor,
            global_intent=global_intent if idx < len(meaningful) - 1 else "",
        )
        if sq and sq.lower() not in seen_sq:
            seen_sq.add(sq.lower())
            subqueries.append(sq)

    if len(subqueries) < 2:
        return DecomposedQuery(
            raw_query=raw,
            is_decomposed=False,
            reason="dedup_collapsed_to_single",
            anchor_context=anchor,
            subqueries=(),
            preserved_units=units,
            preserved_negations=negations,
        )

    return DecomposedQuery(
        raw_query=raw,
        is_decomposed=True,
        reason="multi_clause_clinical_decomposition",
        anchor_context=anchor,
        subqueries=tuple(subqueries),
        preserved_units=units,
        preserved_negations=negations,
    )


def check_decomposed_safety(decomposed: DecomposedQuery) -> tuple[bool, str | None]:
    """원본 질의와 분해된 모든 하위 질의가 안전 가드를 통과하는지 확인한다."""
    raw_reason = detect_unsupported_scope(decomposed.raw_query)
    if raw_reason is not None:
        return False, raw_reason
    for sq in decomposed.subqueries:
        sq_reason = detect_unsupported_scope(sq)
        if sq_reason is not None:
            return False, sq_reason
    return True, None
