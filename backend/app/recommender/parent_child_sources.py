"""서비스용 Parent-Child 청킹(`Child 400/80 → Parent ≤750/150`) 및 무결성 검증 모듈.

- 승인 원문 4종의 SHA-256 무결성과 경로 탈출 방지를 통과한 파일만 1회 바이트 추출한다.
- 기존 `rag_sources`의 텍스트 추출·청킹·고유 절 ID(`(doc_id, section)`) 규칙을 그대로 따른다.
- Parent 길이 상한(`<=750`, 도구 `HIT_TEXT_MAX=800` 이내)과 Child-in-Parent 포함 무결성을 검증한다.
- 연구 스크립트(`scripts/`)에 의존하지 않는 순수 서비스 모듈이다.
"""

from __future__ import annotations

import hashlib
import json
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
    _validate_bytes_magic,
    audit_source_manifest,
    chunk_text,
    extract_verified_recommendation_no,
    load_source_manifest,
    resolve_within_base,
)

PARENT_CHILD_EXTRACTOR_VERSION = "v0.5.6-pc-v1"
DEFAULT_PARENT_SIZE = 750
DEFAULT_PARENT_OVERLAP = 150
DEFAULT_CHILD_SIZE = 400
DEFAULT_CHILD_OVERLAP = 80
HIT_TEXT_MAX = 800


@dataclass(frozen=True)
class SourceExtractionUnit:
    """SHA-256 검증된 단일 원문 추출 단위 (PDF 페이지 / XML 섹션 / XML 표)."""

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
    """Child 벡터 색인 및 Parent(`<=750`) 복원 매핑 레코드."""

    child_id: str
    parent_key: tuple[str, str]  # (doc_id, section)
    parent_chunk_id: str
    doc_id: str
    section: str
    child_section: str
    document_title: str
    child_text: str
    parent_text: str
    source_url: str


@dataclass(frozen=True)
class ParentChildCorpus:
    """Parent(`<=750/150`)와 Child(`400/80`) 코퍼스 및 무결성 다이제스트."""

    parent_size: int
    parent_overlap: int
    child_size: int
    child_overlap: int
    parents: tuple[GuidelineChunk, ...]
    children: tuple[ChildChunkRecord, ...]
    parent_by_key: dict[tuple[str, str], GuidelineChunk]
    manifest_sha256: str
    doc_hashes: dict[str, str]
    status_by_artifact: dict[str, dict[str, Any]]
    missing_or_unapproved_doc_ids: tuple[str, ...]
    corpus_sha256: str


def extract_approved_source_units(
    sources_dir: str | Path = DEFAULT_SOURCES_DIR,
    *,
    manifest_path: str | Path = DEFAULT_MANIFEST_PATH,
    require_approved: bool = True,
) -> tuple[
    list[SourceExtractionUnit],
    str,
    dict[str, str],
    dict[str, dict[str, Any]],
    list[str],
]:
    """승인 원문을 SHA-256 검증 후 1회 추출 단위로 변환한다(TOCTOU 단일 읽기)."""
    base = Path(sources_dir)
    specs, manifest_sha = load_source_manifest(manifest_path)
    spec_by_id = {s.artifact_id: s for s in specs}
    audit = audit_source_manifest(sources_dir, manifest_path=manifest_path)

    allowed_statuses = (
        {"approved_ready"} if require_approved else {"approved_ready", "pending_review"}
    )
    units: list[SourceExtractionUnit] = []
    doc_hashes: dict[str, str] = {}
    status_by_artifact: dict[str, dict[str, Any]] = {}
    approved_failures: list[str] = []

    for art in audit["artifacts"]:
        aid = art["artifact_id"]
        spec = spec_by_id[aid]
        art_status = art["status"]
        if spec.review_status == "approved" and art_status != "approved_ready":
            approved_failures.append(f"{aid}: {art['detail']}")

        if art_status not in allowed_statuses:
            status_by_artifact[aid] = {**art, "loaded": False, "units": 0}
            continue

        file_path = resolve_within_base(base, spec.relative_path)
        raw_bytes = file_path.read_bytes()
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if not _validate_bytes_magic(raw_bytes, spec.format):
            approved_failures.append(f"{aid}: 파싱 직전 형식 검증 실패 ({spec.relative_path})")
            status_by_artifact[aid] = {**art, "status": "invalid_format", "loaded": False}
            continue
        if spec.review_status == "approved" and actual_sha != spec.expected_sha256:
            approved_failures.append(f"{aid}: 파싱 직전 SHA-256 불일치 ({spec.relative_path})")
            status_by_artifact[aid] = {**art, "status": "hash_mismatch", "loaded": False}
            continue

        doc_hashes[aid] = actual_sha
        doc_units = 0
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
                doc_units += 1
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
                doc_units += 1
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
                doc_units += 1

        if doc_units == 0:
            approved_failures.append(f"{aid}: 추출 단위 0개")
            status_by_artifact[aid] = {**art, "status": "zero_chunks", "loaded": False}
            continue
        status_by_artifact[aid] = {**art, "loaded": True, "units": doc_units}

    if approved_failures:
        raise ValueError(f"승인 문헌 무결성 검증 실패: {'; '.join(approved_failures)}")
    if not units:
        raise ValueError(f"색인 가능한 승인 문헌 추출 단위가 없다: {sources_dir}")

    return (
        units,
        manifest_sha,
        doc_hashes,
        status_by_artifact,
        list(audit.get("missing_or_unapproved_doc_ids", [])),
    )


def _chunks_from_units(
    units: Sequence[SourceExtractionUnit], *, chunk_size: int, chunk_overlap: int
) -> list[GuidelineChunk]:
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


def compute_corpus_sha256(
    *,
    manifest_sha256: str,
    doc_hashes: dict[str, str],
    parent_size: int,
    parent_overlap: int,
    child_size: int,
    child_overlap: int,
    parents: Sequence[GuidelineChunk],
    children: Sequence[ChildChunkRecord],
) -> str:
    """Parent-Child 코퍼스의 정규 SHA-256 다이제스트를 계산한다."""
    digest_input = {
        "extractor_version": PARENT_CHILD_EXTRACTOR_VERSION,
        "manifest_sha256": manifest_sha256,
        "doc_hashes": dict(doc_hashes),
        "parent_size": parent_size,
        "parent_overlap": parent_overlap,
        "child_size": child_size,
        "child_overlap": child_overlap,
        "parents": [
            {
                "doc_id": p.doc_id,
                "section": p.section,
                "document_title": p.document_title,
                "source_url": p.source_url,
                "text": p.text,
            }
            for p in parents
        ],
        "children": [
            {"id": c.child_id, "parent": list(c.parent_key), "text": c.child_text} for c in children
        ],
    }
    return hashlib.sha256(
        json.dumps(digest_input, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def build_parent_child_corpus_from_units(
    units: Sequence[SourceExtractionUnit],
    *,
    manifest_sha256: str = "",
    doc_hashes: dict[str, str] | None = None,
    status_by_artifact: dict[str, dict[str, Any]] | None = None,
    missing_or_unapproved_doc_ids: Sequence[str] = (),
    parent_size: int = DEFAULT_PARENT_SIZE,
    parent_overlap: int = DEFAULT_PARENT_OVERLAP,
    child_size: int = DEFAULT_CHILD_SIZE,
    child_overlap: int = DEFAULT_CHILD_OVERLAP,
) -> ParentChildCorpus:
    """추출 단위에서 Parent(`<=750`)·Child(`400/80`) 매핑 코퍼스와 SHA-256을 구축한다."""
    if parent_size > HIT_TEXT_MAX or parent_size < 100 or child_size < 50:
        raise ValueError(
            f"유효하지 않은 Parent-Child 크기 설정: parent={parent_size}, child={child_size}"
        )

    parents = _chunks_from_units(units, chunk_size=parent_size, chunk_overlap=parent_overlap)
    parent_by_key: dict[tuple[str, str], GuidelineChunk] = {}
    children: list[ChildChunkRecord] = []

    for p in parents:
        if len(p.text) > parent_size:
            raise ValueError(f"Parent 크기 상한({parent_size}) 초과: {p.chunk_id} ({len(p.text)})")
        pkey = (p.doc_id, p.section)
        if pkey in parent_by_key:
            raise ValueError(f"Parent 근거 식별자 중복: {pkey}")
        parent_by_key[pkey] = p
        sub_pieces = chunk_text(p.text, chunk_size=child_size, chunk_overlap=child_overlap)
        if not sub_pieces:
            sub_pieces = [p.text]
        for ch_idx, piece in enumerate(sub_pieces, start=1):
            if piece not in p.text:
                raise ValueError(
                    f"Child가 Parent 본문 안에 포함되지 않음: {p.chunk_id}::ch{ch_idx}"
                )
            children.append(
                ChildChunkRecord(
                    child_id=f"{p.chunk_id}::ch{ch_idx}",
                    parent_key=pkey,
                    parent_chunk_id=p.chunk_id,
                    doc_id=p.doc_id,
                    section=p.section,
                    child_section=f"{p.section}::ch{ch_idx}",
                    document_title=p.document_title,
                    child_text=piece,
                    parent_text=p.text,
                    source_url=p.source_url,
                )
            )

    corpus_sha = compute_corpus_sha256(
        manifest_sha256=manifest_sha256,
        doc_hashes=dict(doc_hashes or {}),
        parent_size=parent_size,
        parent_overlap=parent_overlap,
        child_size=child_size,
        child_overlap=child_overlap,
        parents=parents,
        children=children,
    )

    return ParentChildCorpus(
        parent_size=parent_size,
        parent_overlap=parent_overlap,
        child_size=child_size,
        child_overlap=child_overlap,
        parents=tuple(parents),
        children=tuple(children),
        parent_by_key=parent_by_key,
        manifest_sha256=manifest_sha256,
        doc_hashes=dict(doc_hashes or {}),
        status_by_artifact=dict(status_by_artifact or {}),
        missing_or_unapproved_doc_ids=tuple(missing_or_unapproved_doc_ids),
        corpus_sha256=corpus_sha,
    )


def build_parent_child_corpus(
    sources_dir: str | Path = DEFAULT_SOURCES_DIR,
    *,
    manifest_path: str | Path = DEFAULT_MANIFEST_PATH,
    parent_size: int = DEFAULT_PARENT_SIZE,
    parent_overlap: int = DEFAULT_PARENT_OVERLAP,
    child_size: int = DEFAULT_CHILD_SIZE,
    child_overlap: int = DEFAULT_CHILD_OVERLAP,
) -> ParentChildCorpus:
    """승인 원문 디렉터리에서 검증된 Parent-Child 코퍼스를 구축한다."""
    units, manifest_sha, doc_hashes, status_by_art, missing = extract_approved_source_units(
        sources_dir, manifest_path=manifest_path
    )
    return build_parent_child_corpus_from_units(
        units,
        manifest_sha256=manifest_sha,
        doc_hashes=doc_hashes,
        status_by_artifact=status_by_art,
        missing_or_unapproved_doc_ids=missing,
        parent_size=parent_size,
        parent_overlap=parent_overlap,
        child_size=child_size,
        child_overlap=child_overlap,
    )


def restore_dedup_parents(
    child_results: Sequence[tuple[ChildChunkRecord, float]],
    *,
    limit: int,
) -> tuple[list[tuple[GuidelineHit, float]], int]:
    """동일 Parent에 속한 Child 히트들을 최고 유사도 기준 1건의 Parent로 복원·중복제거한다."""
    if limit <= 0:
        return [], 0
    best_by_parent: dict[tuple[str, str], tuple[GuidelineHit, float]] = {}
    dup_removed = 0
    for rec, score in child_results:
        hit = GuidelineHit(
            doc_id=rec.doc_id,
            section=rec.section,
            text=rec.parent_text,
            source_url=rec.source_url,
        )
        prev = best_by_parent.get(rec.parent_key)
        if prev is None:
            best_by_parent[rec.parent_key] = (hit, score)
        else:
            dup_removed += 1
            if score > prev[1]:
                best_by_parent[rec.parent_key] = (hit, score)

    ordered = sorted(
        best_by_parent.values(),
        key=lambda pair: (-pair[1], pair[0].doc_id, pair[0].section),
    )
    return ordered[:limit], dup_removed
