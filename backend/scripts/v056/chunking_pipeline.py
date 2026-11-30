"""EXP-25 / EXP-28: 격리된 Parent-Child 청킹·복원·중복제거 및 무결성 감사 모듈.

설계 원칙:
- 기존 `app/recommender/rag_sources.py`와 100% 동일한 텍스트 추출(`_extract_pdf_pages_from_bytes`,
  `_extract_xml_sections_from_bytes`, `_extract_xml_tables_from_bytes`), `chunk_text`,
  `extract_verified_recommendation_no`, `_assign_unique_sections` 규칙을 재사용한다.
- 승인 원문 4종의 SHA-256 검증 통과 단위(페이지/XML 섹션/표)를 로컬 `var/exp_v056/`에 1회만
  해시 바인딩 캐시해 재실행 시 동일 바이트 무결성을 유지하면서 빠르게 분할한다.
- Child 검색 결과를 Parent(`<=750자`)로 복원할 때 동일 Parent 중복 반환을 방지하고,
  원문 표 제목·각주·수치·부정 표현 무손실을 검증한다.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.recommender.guideline_types import GuidelineHit
from app.recommender.rag_sources import (
    DEFAULT_MANIFEST_PATH,
    DEFAULT_SOURCES_DIR,
    GuidelineChunk,
    _assign_unique_sections,
    _extract_pdf_pages_from_bytes,
    _extract_xml_sections_from_bytes,
    _extract_xml_tables_from_bytes,
    _resolve_within_base,
    _validate_bytes_magic,
    audit_source_manifest,
    chunk_text,
    extract_verified_recommendation_no,
    load_source_manifest,
)

DEFAULT_V056_VAR_DIR = Path(__file__).resolve().parents[2] / "var" / "exp_v056"
HIT_TEXT_MAX = 800

_UNIT_NUM_RE = re.compile(
    r"\d+(?:,\d{3})*(?:\.\d+)?\s*(?:kcal/kg(?:/day)?|g/kg(?:/day)?|mL/kg|mL/day|mOsm/kg|"
    r"kcal|mL|mg|kg|g|%|주|개월|일|회)",
    re.IGNORECASE,
)
_NEG_TOKEN_RE = re.compile(
    r"(?:지양|피해|피해야|금지|제한|이하|이상|초과|미만|않|없|비의도적|"
    r"\b(?:avoid|without|not|no|restrictive|excessive|below|above)\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SourceExtractionUnit:
    """원문 1회 추출 단위 (PDF 페이지 / XML 본문 섹션 / XML 표)."""

    artifact_id: str
    doc_id: str
    document_title: str
    publisher: str
    published_year_or_edition: str
    actual_source_file: str
    source_format: str
    language: str
    source_url: str
    file_sha256: str
    review_status: str
    unit_kind: str  # "pdf_page" | "xml_section" | "xml_table"
    locator_prefix: str
    title: str
    body: str


@dataclass(frozen=True)
class ChildChunkRecord:
    """Child 검색 및 Parent 복원을 위한 격리 레코드."""

    child_id: str
    parent_key: tuple[str, str]  # (doc_id, parent_section)
    parent_chunk_id: str
    doc_id: str
    section: str  # parent section (for EvidenceRef compatibility)
    child_section: str  # e.g. p.12#c1::ch2
    document_title: str
    child_text: str
    parent_text: str
    source_url: str


@dataclass(frozen=True)
class ParentChildCorpus:
    """특정 `(child_size, child_overlap) -> (parent_size, parent_overlap)` 코퍼스 세트."""

    parent_size: int
    parent_overlap: int
    child_size: int
    child_overlap: int
    parents: tuple[GuidelineChunk, ...]
    children: tuple[ChildChunkRecord, ...]
    parent_by_key: dict[tuple[str, str], GuidelineChunk]
    child_as_chunks: tuple[GuidelineChunk, ...]
    corpus_sha256: str


def _manifest_and_files_digest(manifest_sha: str, units: Sequence[SourceExtractionUnit]) -> str:
    h = hashlib.sha256()
    h.update(manifest_sha.encode("utf-8"))
    seen: set[tuple[str, str]] = set()
    for u in units:
        k = (u.artifact_id, u.file_sha256)
        if k not in seen:
            seen.add(k)
            h.update(f"|{u.artifact_id}:{u.file_sha256}".encode())
    return h.hexdigest()


def load_or_cache_source_units(
    sources_dir: str | Path = DEFAULT_SOURCES_DIR,
    *,
    manifest_path: str | Path = DEFAULT_MANIFEST_PATH,
    cache_dir: Path = DEFAULT_V056_VAR_DIR,
) -> tuple[list[SourceExtractionUnit], str]:
    """승인 원문 4종의 SHA-256을 검증한 뒤 추출 단위를 반환한다(로컬 해시 캐시 활용)."""
    base = Path(sources_dir)
    specs, manifest_sha = load_source_manifest(manifest_path)
    audit = audit_source_manifest(sources_dir, manifest_path=manifest_path)
    spec_by_id = {s.artifact_id: s for s in specs}

    approved_specs = []
    file_hashes: dict[str, str] = {}
    for art in audit["artifacts"]:
        aid = art["artifact_id"]
        spec = spec_by_id[aid]
        if spec.review_status != "approved":
            continue
        if art["status"] != "approved_ready":
            raise ValueError(f"승인 문헌 무결성 오류: {aid} status={art['status']}")
        fpath = _resolve_within_base(base, spec.relative_path)
        raw_bytes = fpath.read_bytes()
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha != spec.expected_sha256 or not _validate_bytes_magic(raw_bytes, spec.format):
            raise ValueError(f"승인 문헌 SHA-256 또는 형식 불일치: {aid}")
        approved_specs.append((spec, raw_bytes, actual_sha))
        file_hashes[aid] = actual_sha

    expected_binding = hashlib.sha256(
        json.dumps(
            {
                "extractor_version": "v0.5.6-extractor-v1",
                "manifest_sha": manifest_sha,
                "file_hashes": file_hashes,
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()

    def _units_content_sha256(items: Sequence[SourceExtractionUnit]) -> str:
        uh = hashlib.sha256()
        for item in items:
            uh.update(json.dumps(item.__dict__, ensure_ascii=False, sort_keys=True).encode("utf-8"))
            uh.update(b"\n")
        return uh.hexdigest()

    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / "source_units_cache.json"
    if cache_path.exists():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("binding_sha256") == expected_binding and cached.get("units_sha256"):
            units = [SourceExtractionUnit(**row) for row in cached["units"]]
            if _units_content_sha256(units) == cached.get("units_sha256") and all(
                u.review_status == "approved" and file_hashes.get(u.artifact_id) == u.file_sha256
                for u in units
            ):
                return units, expected_binding

    units: list[SourceExtractionUnit] = []
    for spec, raw_bytes, actual_sha in approved_specs:
        if spec.format == "pdf":
            for page_num, page_text in _extract_pdf_pages_from_bytes(raw_bytes):
                units.append(
                    SourceExtractionUnit(
                        artifact_id=spec.artifact_id,
                        doc_id=spec.doc_id,
                        document_title=spec.document_title,
                        publisher=spec.publisher,
                        published_year_or_edition=spec.published_year_or_edition,
                        actual_source_file=spec.relative_path,
                        source_format=spec.format,
                        language=spec.language,
                        source_url=spec.source_url,
                        file_sha256=actual_sha,
                        review_status=spec.review_status,
                        unit_kind="pdf_page",
                        locator_prefix=f"p.{page_num}",
                        title="",
                        body=page_text,
                    )
                )
        else:
            for sec_ord, sec_title, sec_body in _extract_xml_sections_from_bytes(raw_bytes):
                units.append(
                    SourceExtractionUnit(
                        artifact_id=spec.artifact_id,
                        doc_id=spec.doc_id,
                        document_title=spec.document_title,
                        publisher=spec.publisher,
                        published_year_or_edition=spec.published_year_or_edition,
                        actual_source_file=spec.relative_path,
                        source_format=spec.format,
                        language=spec.language,
                        source_url=spec.source_url,
                        file_sha256=actual_sha,
                        review_status=spec.review_status,
                        unit_kind="xml_section",
                        locator_prefix=f"xml:s{sec_ord}",
                        title=sec_title,
                        body=sec_body,
                    )
                )
            for tbl_id, tbl_title, tbl_body in _extract_xml_tables_from_bytes(raw_bytes):
                units.append(
                    SourceExtractionUnit(
                        artifact_id=spec.artifact_id,
                        doc_id=spec.doc_id,
                        document_title=spec.document_title,
                        publisher=spec.publisher,
                        published_year_or_edition=spec.published_year_or_edition,
                        actual_source_file=spec.relative_path,
                        source_format=spec.format,
                        language=spec.language,
                        source_url=spec.source_url,
                        file_sha256=actual_sha,
                        review_status=spec.review_status,
                        unit_kind="xml_table",
                        locator_prefix=f"xml:tbl:{tbl_id}",
                        title=tbl_title,
                        body=tbl_body,
                    )
                )

    cache_path.write_text(
        json.dumps(
            {
                "binding_sha256": expected_binding,
                "units_sha256": _units_content_sha256(units),
                "units": [u.__dict__ for u in units],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return units, expected_binding


def build_chunks_from_units(
    units: Sequence[SourceExtractionUnit],
    *,
    chunk_size: int,
    chunk_overlap: int,
) -> list[GuidelineChunk]:
    """`load_guideline_chunks`와 바이트 단위로 동일한 청크 리스트를 생성한다."""
    raw_chunks: list[GuidelineChunk] = []
    for u in units:
        pieces = chunk_text(u.body, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        for c_idx, piece in enumerate(pieces, start=1):
            locator = f"{u.locator_prefix}#c{c_idx}"
            rec_no = extract_verified_recommendation_no(piece)
            raw_chunks.append(
                GuidelineChunk(
                    chunk_id=f"{u.artifact_id}::{locator}",
                    doc_id=u.doc_id,
                    artifact_id=u.artifact_id,
                    section=locator,
                    locator=locator,
                    verified_recommendation_no=rec_no,
                    text=piece,
                    source_url=u.source_url,
                    document_title=u.document_title,
                    publisher=u.publisher,
                    published_year_or_edition=u.published_year_or_edition,
                    actual_source_file=u.actual_source_file,
                    source_format=u.source_format,
                    language=u.language,
                    file_sha256=u.file_sha256,
                    review_status=u.review_status,
                )
            )
    return _assign_unique_sections(raw_chunks)


def build_parent_child_corpus(
    units: Sequence[SourceExtractionUnit],
    *,
    parent_size: int = 750,
    parent_overlap: int = 150,
    child_size: int = 400,
    child_overlap: int = 80,
) -> ParentChildCorpus:
    """`Parent (<=parent_size)`와 `Child (child_size/child_overlap)` 매핑 코퍼스를 구축한다."""
    parents = build_chunks_from_units(units, chunk_size=parent_size, chunk_overlap=parent_overlap)
    parent_by_key: dict[tuple[str, str], GuidelineChunk] = {}
    children: list[ChildChunkRecord] = []
    child_as_chunks: list[GuidelineChunk] = []

    for p in parents:
        pkey = (p.doc_id, p.section)
        parent_by_key[pkey] = p
        sub_pieces = chunk_text(p.text, chunk_size=child_size, chunk_overlap=child_overlap)
        if not sub_pieces:
            sub_pieces = [p.text]
        for ch_idx, piece in enumerate(sub_pieces, start=1):
            ch_sec = f"{p.section}::ch{ch_idx}"
            rec = ChildChunkRecord(
                child_id=f"{p.chunk_id}::ch{ch_idx}",
                parent_key=pkey,
                parent_chunk_id=p.chunk_id,
                doc_id=p.doc_id,
                section=p.section,
                child_section=ch_sec,
                document_title=p.document_title,
                child_text=piece,
                parent_text=p.text,
                source_url=p.source_url,
            )
            children.append(rec)
            # LocalVectorIndex 재사용 시 (doc_id, section) 유일 키가 필요하므로
            # child_section을 section에 넣는다.
            child_as_chunks.append(
                GuidelineChunk(
                    chunk_id=rec.child_id,
                    doc_id=p.doc_id,
                    artifact_id=p.artifact_id,
                    section=ch_sec,
                    locator=p.locator,
                    verified_recommendation_no=p.verified_recommendation_no,
                    text=piece,
                    source_url=p.source_url,
                    document_title=p.document_title,
                    publisher=p.publisher,
                    published_year_or_edition=p.published_year_or_edition,
                    actual_source_file=p.actual_source_file,
                    source_format=p.source_format,
                    language=p.language,
                    file_sha256=p.file_sha256,
                    review_status=p.review_status,
                )
            )

    h = hashlib.sha256()
    for ch in children:
        h.update(f"{ch.child_id}\x1f{ch.document_title}\x1f{ch.child_text}\n".encode())
    return ParentChildCorpus(
        parent_size=parent_size,
        parent_overlap=parent_overlap,
        child_size=child_size,
        child_overlap=child_overlap,
        parents=tuple(parents),
        children=tuple(children),
        parent_by_key=parent_by_key,
        child_as_chunks=tuple(child_as_chunks),
        corpus_sha256=h.hexdigest(),
    )


def restore_dedup_parents(
    child_hits: Sequence[tuple[GuidelineHit, float]],
    corpus: ParentChildCorpus,
    *,
    limit: int | None = None,
) -> tuple[list[tuple[GuidelineHit, float]], int]:
    """Child 검색 결과를 동일 Parent 중복 없이 최고 순위/점수 1건만 Parent 원문으로 복원한다.

    Returns:
        `(restored_parent_hits_with_scores, deduplicated_duplicate_count)`
    """
    if limit is not None and limit <= 0:
        return [], 0

    seen_parents: set[tuple[str, str]] = set()
    restored: list[tuple[GuidelineHit, float]] = []
    dup_count = 0

    for ch_hit, score in child_hits:
        parent_sec = ch_hit.section.split("::ch", 1)[0]
        pkey = (ch_hit.doc_id, parent_sec)
        if pkey in seen_parents:
            dup_count += 1
            continue
        parent = corpus.parent_by_key.get(pkey)
        if parent is None:
            continue
        seen_parents.add(pkey)
        restored.append(
            (
                GuidelineHit(
                    doc_id=parent.doc_id,
                    section=parent.section,
                    text=parent.text,
                    source_url=parent.source_url,
                ),
                score,
            )
        )
        if limit is not None and len(restored) >= limit:
            break
    return restored, dup_count


def audit_parent_restoration(
    corpus: ParentChildCorpus, units: Sequence[SourceExtractionUnit]
) -> dict[str, Any]:
    """Parent 복원 시 길이 상한(`parent_size`), 표 제목/각주·수치·부정 보존을 감사한다."""
    parent_over_limit = sum(1 for p in corpus.parents if len(p.text) > corpus.parent_size)
    parent_over_800 = sum(1 for p in corpus.parents if len(p.text) > HIT_TEXT_MAX)
    max_parent_chars = max((len(p.text) for p in corpus.parents), default=0)
    avg_parent_chars = round(
        sum(len(p.text) for p in corpus.parents) / max(1, len(corpus.parents)), 1
    )
    avg_child_chars = round(
        sum(len(c.child_text) for c in corpus.children) / max(1, len(corpus.children)), 1
    )

    # 원문 추출 단위(artifact_id 포함)별 텍스트가 parent 청크들의 합집합으로 무손실 커버되는지 검증
    parents_by_prefix: dict[tuple[str, str, str], list[GuidelineChunk]] = {}
    for p in corpus.parents:
        pref = (p.locator or p.section).split("#", 1)[0]
        parents_by_prefix.setdefault((p.doc_id, p.artifact_id, pref), []).append(p)

    unit_loss_count = 0
    table_title_loss = 0
    footnote_loss = 0
    neg_loss = 0

    for u in units:
        p_list = parents_by_prefix.get((u.doc_id, u.artifact_id, u.locator_prefix), [])
        joined = " ".join(p.text for p in p_list)
        joined_norm = re.sub(r"\s+", " ", joined)
        body_norm = re.sub(r"\s+", " ", u.body.strip())
        if body_norm and not p_list:
            unit_loss_count += 1
            continue
        # Count-aware numeric & negation token preservation
        from collections import Counter

        if Counter(_UNIT_NUM_RE.findall(body_norm)) - Counter(_UNIT_NUM_RE.findall(joined_norm)):
            unit_loss_count += 1
        elif Counter(t.lower() for t in _NEG_TOKEN_RE.findall(body_norm)) - Counter(
            t.lower() for t in _NEG_TOKEN_RE.findall(joined_norm)
        ):
            neg_loss += 1
        # Ordered non-overlapping coverage check for unit head/tail fragments
        if len(body_norm) >= 40:
            head_frag = body_norm[:30]
            tail_frag = body_norm[-30:]
            h_idx = joined_norm.find(head_frag)
            t_idx = joined_norm.rfind(tail_frag)
            if h_idx < 0 or t_idx < h_idx:
                unit_loss_count += 1
        if u.unit_kind == "xml_table" and u.title:
            full_title = re.sub(r"\s+", " ", u.title).strip()
            if full_title and full_title.lower() not in joined_norm.lower():
                table_title_loss += 1
        if "footnote" in body_norm.lower() or "각주" in body_norm or "note:" in body_norm.lower():
            if not any(kw in joined_norm.lower() for kw in ("footnote", "각주", "note:")):
                footnote_loss += 1

    # Child -> Parent 100% 부분문자열 보존 검증
    child_parent_mismatch = sum(
        1 for ch in corpus.children if ch.child_text not in corpus.parent_by_key[ch.parent_key].text
    )

    return {
        "parent_count": len(corpus.parents),
        "child_count": len(corpus.children),
        "parent_size_limit": corpus.parent_size,
        "parent_over_limit": parent_over_limit,
        "parent_over_800": parent_over_800,
        "max_parent_chars": max_parent_chars,
        "avg_parent_chars": avg_parent_chars,
        "avg_child_chars": avg_child_chars,
        "child_not_in_parent_count": child_parent_mismatch,
        "unit_numeric_loss_count": unit_loss_count,
        "negation_loss_count": neg_loss,
        "table_title_loss_count": table_title_loss,
        "footnote_loss_count": footnote_loss,
        "all_preserved": (
            parent_over_limit == 0
            and parent_over_800 == 0
            and child_parent_mismatch == 0
            and unit_loss_count == 0
            and neg_loss == 0
            and table_title_loss == 0
            and footnote_loss == 0
        ),
    }
