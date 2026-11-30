"""v0.5.6 Parent-Child × 로컬 ONNX × 스코핑 정규화 결합 `GuidelineSearch` 구현 (`local_hybrid`).

설계 원칙:
1. Chroma(`var/chroma_guidelines`)·원문 4종·T5 API와 분리된 독립 경로(`var/local_guidelines`)를
   사용한다.
2. 기동/검색 전 활성 포인터, 버전 메타, 모델·차원, 코퍼스·벡터 SHA-256 무결성을 검증하며
   불완전하거나 손상된 색인은 조용히 정상 동작처럼 넘기지 않는다(fail-closed).
3. 추론·OOM·모델 파일 누락 시 `GuidelineSearchError`를 발생시켜 `safe_search_guidelines`와
   에이전트가 `SEARCH_ERROR` 상태를 인지하고 보수적으로 보류할 수 있게 한다.
4. 승인되지 않은 외부 임베딩/LLM API로 절대 자동 전환하지 않는다.
5. `EvidenceResolver` 계약(`resolve_evidence`) 및 v2.2 평면 청크 근거 호환 역조회를 지원한다.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.recommender.bm25_search import Bm25GuidelineSearch
from app.recommender.guideline_types import GuidelineHit, GuidelineSearchError
from app.recommender.hybrid_search import HybridStatus, fuse_rrf
from app.recommender.local_embeddings import (
    DEFAULT_LOCAL_MODEL_KEY,
    LocalEmbeddingBackend,
    LocalEmbeddingModelSpec,
    OnnxLocalEmbeddingModel,
    get_local_embedding_spec,
)
from app.recommender.parent_child_sources import (
    DEFAULT_CHILD_OVERLAP,
    DEFAULT_CHILD_SIZE,
    DEFAULT_PARENT_OVERLAP,
    DEFAULT_PARENT_SIZE,
    HIT_TEXT_MAX,
    PARENT_CHILD_EXTRACTOR_VERSION,
    ChildChunkRecord,
    ParentChildCorpus,
    build_parent_child_corpus,
    compute_corpus_sha256,
    restore_dedup_parents,
)
from app.recommender.query_normalizer import (
    NORMALIZATION_VERSION,
    normalization_rules_sha256,
    normalize_clinical_query_v056,
)
from app.recommender.rag_sources import (
    DEFAULT_MANIFEST_PATH,
    DEFAULT_SOURCES_DIR,
    REPO_ROOT,
    GuidelineChunk,
    load_guideline_chunks,
)

logger = logging.getLogger(__name__)

DEFAULT_LOCAL_INDEX_DIR = REPO_ROOT / "var" / "local_guidelines"
ACTIVE_POINTER_FILENAME = "active_pointer.json"
INDEX_META_FILENAME = "index_meta.json"
CORPUS_FILENAME = "corpus.json"
VECTORS_FILENAME = "child_vectors.npz"
VERSIONS_SUBDIR = "versions"
DEFAULT_CANDIDATE_K = 10
DEFAULT_RRF_K = 60
DEFAULT_CHILD_FETCH_MULT = 3

_SAFE_VERSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_local_reindex_locks: dict[Path, threading.Lock] = {}
_local_reindex_locks_guard = threading.Lock()


def _validate_version_id(version_id: str) -> str:
    if (
        not isinstance(version_id, str)
        or not _SAFE_VERSION_ID_RE.match(version_id)
        or ".." in version_id
    ):
        raise GuidelineSearchError(f"유효하지 않은 로컬 색인 버전 식별자: {version_id!r}")
    return version_id


def _compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def _atomic_write_bytes(target_path: Path, data: bytes, *, retries: int = 5) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(
        f".{target_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    try:
        with tmp_path.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        last_exc: Exception | None = None
        for attempt in range(retries):
            try:
                os.replace(tmp_path, target_path)
                return
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.05 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _atomic_write_json(target_path: Path, payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write_bytes(target_path, encoded)


def read_local_active_pointer(persist_dir: str | Path) -> dict[str, Any] | None:
    """`active_pointer.json`을 읽는다. 없으면 `None`, 손상되면 `GuidelineSearchError`."""
    pointer_path = Path(persist_dir) / ACTIVE_POINTER_FILENAME
    if not pointer_path.exists():
        return None
    try:
        data = json.loads(pointer_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise GuidelineSearchError(
            f"로컬 색인 활성 포인터 파일이 손상되었다: {pointer_path} ({type(exc).__name__})"
        ) from exc
    if not isinstance(data, dict) or not data.get("active_version"):
        raise GuidelineSearchError(f"로컬 색인 활성 포인터 형식이 올바르지 않다: {pointer_path}")
    return data


def read_local_index_meta(version_dir: str | Path) -> dict[str, Any] | None:
    """로컬 색인 버전 디렉터리의 `index_meta.json`을 읽는다."""
    meta_path = Path(version_dir) / INDEX_META_FILENAME
    if not meta_path.exists():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        logger.warning("로컬 index_meta.json 읽기 실패 (%s): %s", meta_path, type(exc).__name__)
        return None


def resolve_local_version_dir(
    persist_dir: str | Path,
    version_id: str,
) -> tuple[Path, dict[str, Any]]:
    """지정된 로컬 버전 디렉터리가 경로 탈출 없이 `verified` 상태인지 검증한다."""
    safe_id = _validate_version_id(version_id)
    root = Path(persist_dir)
    versions_root = (root / VERSIONS_SUBDIR).resolve()
    version_dir = (versions_root / safe_id).resolve()
    if version_dir.parent != versions_root:
        raise GuidelineSearchError(f"로컬 색인 버전 경로 탈출 감지: {version_id!r}")

    meta = read_local_index_meta(version_dir)
    if (
        meta is None
        or not (version_dir / CORPUS_FILENAME).is_file()
        or not (version_dir / VECTORS_FILENAME).is_file()
    ):
        raise GuidelineSearchError(
            f"로컬 색인 버전({safe_id})이 불완전하거나 손상되었다: {version_dir}"
        )
    if meta.get("version_id") != safe_id:
        raise GuidelineSearchError(
            f"로컬 색인 version_id 불일치: expected={safe_id}, got={meta.get('version_id')}"
        )
    if meta.get("status") != "verified":
        raise GuidelineSearchError(
            f"검증되지 않은 로컬 색인 버전({safe_id}, status={meta.get('status')})은 "
            "사용할 수 없다."
        )
    return version_dir, meta


def resolve_local_active_version_dir(persist_dir: str | Path) -> tuple[Path, dict[str, Any]]:
    """활성화된 로컬 색인 버전 디렉터리와 메타데이터를 검증·반환한다."""
    root = Path(persist_dir)
    pointer = read_local_active_pointer(root)
    if pointer is None:
        raise GuidelineSearchError(
            f"활성 로컬 가이드라인 색인이 없다: {root}. "
            "먼저 `uv run python scripts/index_local_guidelines.py`로 로컬 색인을 구축하세요."
        )
    version_dir, meta = resolve_local_version_dir(root, str(pointer["active_version"]))
    for field_name in ("model_key", "corpus_sha256", "vectors_sha256"):
        if field_name in pointer and str(pointer[field_name]) != str(meta.get(field_name, "")):
            raise GuidelineSearchError(
                f"로컬 색인 active_pointer와 메타데이터 불일치({field_name}): "
                f"pointer={pointer[field_name]!r}, meta={meta.get(field_name)!r}"
            )
    if "vector_dim" in pointer:
        try:
            ptr_dim = int(pointer["vector_dim"])
            meta_dim = int(meta.get("vector_dim", 0))
        except (TypeError, ValueError) as exc:
            raise GuidelineSearchError(
                f"로컬 색인 active_pointer vector_dim 손상 ({type(exc).__name__})"
            ) from exc
        if ptr_dim != meta_dim:
            raise GuidelineSearchError(
                f"로컬 색인 active_pointer 차원 불일치: pointer={ptr_dim}, meta={meta_dim}"
            )
    return version_dir, meta


@dataclass(frozen=True)
class LoadedLocalVersion:
    """메모리에 무결성 검증 후 적재된 로컬 Parent-Child 색인 스냅샷."""

    version_id: str
    meta: dict[str, Any]
    parents: tuple[GuidelineChunk, ...]
    parent_by_key: dict[tuple[str, str], GuidelineChunk]
    children: tuple[ChildChunkRecord, ...]
    vectors: Any  # np.ndarray (N_child, vector_dim) float32 normalized


def _load_and_verify_version(
    persist_dir: Path,
    *,
    version_id: str | None,
    expected_model_key: str,
    expected_dimension: int,
    expected_spec: LocalEmbeddingModelSpec | None = None,
) -> LoadedLocalVersion:
    import numpy as np

    if version_id is not None:
        version_dir, meta = resolve_local_version_dir(persist_dir, version_id)
    else:
        version_dir, meta = resolve_local_active_version_dir(persist_dir)

    actual_model_key = str(meta.get("model_key", ""))
    if actual_model_key != expected_model_key:
        raise GuidelineSearchError(
            f"로컬 색인 모델 불일치: index={actual_model_key!r}, requested={expected_model_key!r}"
        )
    try:
        actual_dim = int(meta.get("vector_dim", 0) or 0)
    except (TypeError, ValueError) as exc:
        raise GuidelineSearchError(
            f"로컬 색인 임베딩 차원 메타 손상 ({type(exc).__name__})"
        ) from exc
    if actual_dim != expected_dimension:
        raise GuidelineSearchError(
            f"로컬 색인 임베딩 차원 불일치: index={actual_dim}, model={expected_dimension}"
        )

    if expected_spec is not None:
        for field_name, expected_val in (
            ("revision", expected_spec.revision),
            ("onnx_sha256", expected_spec.onnx_sha256),
            ("tokenizer_sha256", expected_spec.tokenizer_sha256),
            ("pooling", expected_spec.pooling),
            ("query_prefix", expected_spec.query_prefix),
            ("passage_prefix", expected_spec.passage_prefix),
        ):
            actual_val = str(meta.get(field_name, ""))
            if actual_val != expected_val:
                raise GuidelineSearchError(
                    f"로컬 색인 모델 프로필 불일치({field_name}): "
                    f"index={actual_val!r}, model={expected_val!r}"
                )

    resolved_version_dir = version_dir.resolve()
    vectors_path = version_dir / VECTORS_FILENAME
    corpus_path = version_dir / CORPUS_FILENAME
    for file_path in (vectors_path, corpus_path):
        if file_path.is_symlink() or not file_path.is_file():
            raise GuidelineSearchError(f"유효하지 않은 로컬 색인 파일: {file_path}")
        try:
            file_path.resolve().relative_to(resolved_version_dir)
        except ValueError as exc:
            raise GuidelineSearchError(f"로컬 색인 파일 경로 탈출 감지: {file_path}") from exc

    expected_vectors_sha = str(meta.get("vectors_sha256", ""))
    if not expected_vectors_sha or _compute_file_sha256(vectors_path) != expected_vectors_sha:
        raise GuidelineSearchError(f"로컬 색인 벡터 파일 무결성(SHA-256) 불일치: {vectors_path}")

    try:
        corpus_raw = json.loads(corpus_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise GuidelineSearchError(
            f"로컬 색인 코퍼스 파일 손상: {corpus_path} ({type(exc).__name__})"
        ) from exc

    if not isinstance(corpus_raw, dict):
        raise GuidelineSearchError(f"로컬 색인 코퍼스 스키마 손상: dict 아님 ({corpus_path})")

    expected_corpus_sha = meta.get("corpus_sha256")
    if (
        not isinstance(expected_corpus_sha, str)
        or corpus_raw.get("corpus_sha256") != expected_corpus_sha
    ):
        raise GuidelineSearchError("로컬 색인 corpus_sha256이 메타데이터와 일치하지 않는다.")

    raw_parents = corpus_raw.get("parents")
    raw_children = corpus_raw.get("children")
    if not isinstance(raw_parents, list) or not isinstance(raw_children, list):
        raise GuidelineSearchError("로컬 색인 코퍼스 parents/children 목록 형식 손상")

    try:
        parent_size = int(meta.get("parent_size", DEFAULT_PARENT_SIZE))
        parent_overlap = int(meta.get("parent_overlap", DEFAULT_PARENT_OVERLAP))
        child_size = int(meta.get("child_size", DEFAULT_CHILD_SIZE))
        child_overlap = int(meta.get("child_overlap", DEFAULT_CHILD_OVERLAP))
    except (TypeError, ValueError) as exc:
        raise GuidelineSearchError(f"로컬 색인 청킹 메타 손상 ({type(exc).__name__})") from exc

    parents: list[GuidelineChunk] = []
    parent_by_key: dict[tuple[str, str], GuidelineChunk] = {}
    for row in raw_parents:
        if not isinstance(row, dict):
            raise GuidelineSearchError("로컬 색인 Parent 항목 형식 손상")
        try:
            chunk = GuidelineChunk(**row)
        except (TypeError, ValueError) as exc:
            raise GuidelineSearchError(
                f"로컬 색인 Parent 역직렬화 손상 ({type(exc).__name__})"
            ) from exc
        if len(chunk.text) > HIT_TEXT_MAX or len(chunk.text) > parent_size:
            raise GuidelineSearchError(f"Parent 청크 길이 상한 위반: {chunk.chunk_id}")
        key = (chunk.doc_id, chunk.section)
        if key in parent_by_key:
            raise GuidelineSearchError(f"중복 Parent 근거 식별자: {key}")
        parents.append(chunk)
        parent_by_key[key] = chunk

    children: list[ChildChunkRecord] = []
    for row in raw_children:
        if not isinstance(row, dict):
            raise GuidelineSearchError("로컬 색인 Child 항목 형식 손상")
        try:
            rec = ChildChunkRecord(
                child_id=str(row["child_id"]),
                parent_key=(str(row["doc_id"]), str(row["section"])),
                parent_chunk_id=str(row["parent_chunk_id"]),
                doc_id=str(row["doc_id"]),
                section=str(row["section"]),
                child_section=str(row["child_section"]),
                document_title=str(row["document_title"]),
                child_text=str(row["child_text"]),
                parent_text=str(row["parent_text"]),
                source_url=str(row["source_url"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise GuidelineSearchError(
                f"로컬 색인 Child 역직렬화 손상 ({type(exc).__name__})"
            ) from exc
        canonical_parent = parent_by_key.get(rec.parent_key)
        if canonical_parent is None:
            raise GuidelineSearchError(f"고아 Child 청크 감지: {rec.child_id} -> {rec.parent_key}")
        if (
            rec.parent_text != canonical_parent.text
            or rec.source_url != canonical_parent.source_url
            or rec.child_text not in canonical_parent.text
        ):
            raise GuidelineSearchError(f"Child-Parent 정본 불일치/변조 감지: {rec.child_id}")
        children.append(rec)

    try:
        expected_parent_count = int(meta.get("parent_count", -1))
        expected_child_count = int(meta.get("child_count", -1))
    except (TypeError, ValueError) as exc:
        raise GuidelineSearchError(f"로컬 색인 청크 수 메타 손상 ({type(exc).__name__})") from exc
    if len(parents) != expected_parent_count or len(children) != expected_child_count:
        raise GuidelineSearchError("로컬 색인 Parent/Child 청크 수가 메타데이터와 다르다.")

    raw_doc_hashes = meta.get("doc_hashes")
    if raw_doc_hashes is None:
        doc_hashes: dict[str, str] = {}
    elif isinstance(raw_doc_hashes, dict):
        doc_hashes = {str(k): str(v) for k, v in raw_doc_hashes.items()}
    else:
        raise GuidelineSearchError("로컬 색인 doc_hashes 메타 형식이 dict가 아니다.")

    recomputed_corpus_sha = compute_corpus_sha256(
        manifest_sha256=str(meta.get("manifest_sha256", "")),
        doc_hashes=doc_hashes,
        parent_size=parent_size,
        parent_overlap=parent_overlap,
        child_size=child_size,
        child_overlap=child_overlap,
        parents=parents,
        children=children,
    )
    if recomputed_corpus_sha != expected_corpus_sha:
        raise GuidelineSearchError("로컬 색인 코퍼스 본문 무결성(재계산 corpus_sha256) 불일치 감지")

    try:
        with np.load(vectors_path, allow_pickle=False) as npz:
            if "vectors" not in npz or "child_ids" not in npz:
                raise GuidelineSearchError(f"로컬 색인 벡터 스키마 손상: {vectors_path}")
            vectors = np.asarray(npz["vectors"], dtype=np.float32)
            child_ids = [str(cid) for cid in npz["child_ids"].tolist()]
    except GuidelineSearchError:
        raise
    except Exception as exc:
        raise GuidelineSearchError(f"로컬 색인 벡터 파일 로드 손상 ({type(exc).__name__})") from exc

    if vectors.ndim != 2 or vectors.shape != (len(children), actual_dim):
        raise GuidelineSearchError(
            f"로컬 색인 벡터 shape 불일치: expected=({len(children)}, {actual_dim}), "
            f"got={vectors.shape}"
        )
    if not np.all(np.isfinite(vectors)):
        raise GuidelineSearchError("로컬 색인 벡터에 비유한(NaN/Inf) 값이 포함되어 있다.")
    if child_ids != [c.child_id for c in children]:
        raise GuidelineSearchError("로컬 색인 child_ids 순서가 corpus.json과 일치하지 않는다.")

    return LoadedLocalVersion(
        version_id=version_dir.name,
        meta=meta,
        parents=tuple(parents),
        parent_by_key=parent_by_key,
        children=tuple(children),
        vectors=vectors,
    )


def _save_npz_atomic(
    target_path: Path, *, vectors: Any, child_ids: Sequence[str], corpus_sha: str
) -> None:
    import io

    import numpy as np

    buf = io.BytesIO()
    np.savez(
        buf,
        vectors=np.asarray(vectors, dtype=np.float32),
        child_ids=np.asarray(list(child_ids), dtype=np.str_),
        corpus_sha256=np.asarray([corpus_sha], dtype=np.str_),
    )
    _atomic_write_bytes(target_path, buf.getvalue())


def _write_corpus_json(version_dir: Path, corpus: ParentChildCorpus) -> Path:
    corpus_payload = {
        "corpus_sha256": corpus.corpus_sha256,
        "parent_size": corpus.parent_size,
        "parent_overlap": corpus.parent_overlap,
        "child_size": corpus.child_size,
        "child_overlap": corpus.child_overlap,
        "parents": [p.__dict__ for p in corpus.parents],
        "children": [
            {
                "child_id": c.child_id,
                "parent_chunk_id": c.parent_chunk_id,
                "doc_id": c.doc_id,
                "section": c.section,
                "child_section": c.child_section,
                "document_title": c.document_title,
                "child_text": c.child_text,
                "parent_text": c.parent_text,
                "source_url": c.source_url,
            }
            for c in corpus.children
        ],
    }
    encoded = json.dumps(corpus_payload, ensure_ascii=False).encode("utf-8")
    target = version_dir / CORPUS_FILENAME
    _atomic_write_bytes(target, encoded)
    return target


def _serialize_model_meta(
    embedding_backend: LocalEmbeddingBackend,
    spec: LocalEmbeddingModelSpec | None,
) -> dict[str, Any]:
    return {
        "model_key": embedding_backend.model_key,
        "repo_id": spec.repo_id if spec else embedding_backend.model_key,
        "revision": spec.revision if spec else "custom",
        "license": spec.license_id if spec else "custom",
        "onnx_sha256": spec.onnx_sha256 if spec else "",
        "tokenizer_sha256": spec.tokenizer_sha256 if spec else "",
        "pooling": spec.pooling if spec else "",
        "query_prefix": spec.query_prefix if spec else "",
        "passage_prefix": spec.passage_prefix if spec else "",
        "vector_dim": embedding_backend.dimension,
    }


def index_local_guideline_sources(
    *,
    sources_dir: str | Path = DEFAULT_SOURCES_DIR,
    persist_dir: str | Path = DEFAULT_LOCAL_INDEX_DIR,
    manifest_path: str | Path = DEFAULT_MANIFEST_PATH,
    model_key: str = DEFAULT_LOCAL_MODEL_KEY,
    embedding_backend: LocalEmbeddingBackend | None = None,
    models_dir: str | Path | None = None,
    parent_size: int = DEFAULT_PARENT_SIZE,
    parent_overlap: int = DEFAULT_PARENT_OVERLAP,
    child_size: int = DEFAULT_CHILD_SIZE,
    child_overlap: int = DEFAULT_CHILD_OVERLAP,
    batch_size: int = 8,
    force_rebuild: bool = False,
) -> dict[str, Any]:
    """승인 원문 4종을 Parent-Child 로컬 ONNX 색인으로 원자적 구축·검증·활성화한다."""
    import numpy as np

    root = Path(persist_dir)
    spec: LocalEmbeddingModelSpec | None = None
    if embedding_backend is None:
        spec = get_local_embedding_spec(model_key)
        embedding_backend = OnnxLocalEmbeddingModel(
            spec,
            models_dir=Path(models_dir) if models_dir else None,
        )
    else:
        try:
            spec = get_local_embedding_spec(embedding_backend.model_key)
        except ValueError:
            spec = None

    embedding_backend.verify_available()

    try:
        corpus = build_parent_child_corpus(
            sources_dir,
            manifest_path=manifest_path,
            parent_size=parent_size,
            parent_overlap=parent_overlap,
            child_size=child_size,
            child_overlap=child_overlap,
        )
    except ValueError as exc:
        raise GuidelineSearchError(str(exc)) from exc

    with _local_reindex_locks_guard:
        reindex_lock = _local_reindex_locks.setdefault(root.resolve(), threading.Lock())

    with reindex_lock:
        if not force_rebuild:
            try:
                loaded = _load_and_verify_version(
                    root,
                    version_id=None,
                    expected_model_key=embedding_backend.model_key,
                    expected_dimension=embedding_backend.dimension,
                    expected_spec=spec,
                )
                if loaded.meta.get("corpus_sha256") == corpus.corpus_sha256:
                    return {
                        "success": True,
                        "skipped_unchanged": True,
                        "active_version": loaded.version_id,
                        "model_key": embedding_backend.model_key,
                        "vector_dim": embedding_backend.dimension,
                        "parent_count": len(loaded.parents),
                        "child_count": len(loaded.children),
                        "corpus_sha256": corpus.corpus_sha256,
                        "persist_dir": str(root),
                    }
            except GuidelineSearchError as exc:
                logger.info("기존 로컬 색인 미존재/변경 — 새 버전 구축으로 진행 (%s)", exc)

        version_id = f"v{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:8]}"
        version_dir = root / VERSIONS_SUBDIR / version_id
        version_dir.mkdir(parents=True, exist_ok=True)
        meta_path = version_dir / INDEX_META_FILENAME

        def _mark_failed(reason: str) -> None:
            _atomic_write_json(
                meta_path,
                {
                    "version_id": version_id,
                    "status": "failed",
                    "error": reason,
                    "model_key": embedding_backend.model_key,
                    "created_at": datetime.now(UTC).isoformat(),
                },
            )

        try:
            probe = embedding_backend.embed_passages(["dimension probe"])
            if not probe or len(probe[0]) != embedding_backend.dimension:
                got_dim = len(probe[0]) if probe else 0
                raise GuidelineSearchError(
                    f"로컬 임베딩 차원 불일치: expected={embedding_backend.dimension}, "
                    f"got={got_dim}"
                )

            child_texts = [c.child_text for c in corpus.children]
            all_vectors: list[list[float]] = []
            for start in range(0, len(child_texts), max(1, batch_size)):
                batch = child_texts[start : start + max(1, batch_size)]
                vecs = embedding_backend.embed_passages(batch)
                if len(vecs) != len(batch):
                    raise GuidelineSearchError(
                        f"로컬 임베딩 배치 개수 불일치: expected={len(batch)}, got={len(vecs)}"
                    )
                if any(len(v) != embedding_backend.dimension for v in vecs):
                    raise GuidelineSearchError("로컬 임베딩 배치 벡터 차원 불일치")
                all_vectors.extend(vecs)

            vec_arr = np.asarray(all_vectors, dtype=np.float32)
            norms = np.linalg.norm(vec_arr, axis=1, keepdims=True)
            norms = np.where(norms > 1e-12, norms, 1.0)
            vec_arr = (vec_arr / norms).astype(np.float32)

            _write_corpus_json(version_dir, corpus)
            vectors_path = version_dir / VECTORS_FILENAME
            _save_npz_atomic(
                vectors_path,
                vectors=vec_arr,
                child_ids=[c.child_id for c in corpus.children],
                corpus_sha=corpus.corpus_sha256,
            )
            vectors_sha = _compute_file_sha256(vectors_path)

            indexed_at = datetime.now(UTC).isoformat()
            meta_payload = {
                "version_id": version_id,
                "status": "verified",
                **_serialize_model_meta(embedding_backend, spec),
                "parent_size": corpus.parent_size,
                "parent_overlap": corpus.parent_overlap,
                "child_size": corpus.child_size,
                "child_overlap": corpus.child_overlap,
                "extractor_version": PARENT_CHILD_EXTRACTOR_VERSION,
                "normalization_version": NORMALIZATION_VERSION,
                "normalization_rules_sha256": normalization_rules_sha256(),
                "manifest_sha256": corpus.manifest_sha256,
                "corpus_sha256": corpus.corpus_sha256,
                "vectors_sha256": vectors_sha,
                "parent_count": len(corpus.parents),
                "child_count": len(corpus.children),
                "loaded_doc_ids": sorted({p.doc_id for p in corpus.parents}),
                "missing_or_unapproved_doc_ids": list(corpus.missing_or_unapproved_doc_ids),
                "doc_hashes": corpus.doc_hashes,
                "status_by_artifact": corpus.status_by_artifact,
                "indexed_at": indexed_at,
            }
            _atomic_write_json(meta_path, meta_payload)

            # 활성화 전 전체 검증 수행
            _load_and_verify_version(
                root,
                version_id=version_id,
                expected_model_key=embedding_backend.model_key,
                expected_dimension=embedding_backend.dimension,
                expected_spec=spec,
            )

            _atomic_write_json(
                root / ACTIVE_POINTER_FILENAME,
                {
                    "active_version": version_id,
                    "model_key": embedding_backend.model_key,
                    "repo_id": meta_payload["repo_id"],
                    "revision": meta_payload["revision"],
                    "vector_dim": embedding_backend.dimension,
                    "parent_count": len(corpus.parents),
                    "child_count": len(corpus.children),
                    "corpus_sha256": corpus.corpus_sha256,
                    "vectors_sha256": vectors_sha,
                    "activated_at": indexed_at,
                },
            )
        except Exception as exc:
            reason = str(exc) if isinstance(exc, GuidelineSearchError) else type(exc).__name__
            _mark_failed(reason)
            if isinstance(exc, GuidelineSearchError):
                raise
            raise GuidelineSearchError(f"로컬 색인 구축 실패 ({reason})") from exc

        return {
            "success": True,
            "skipped_unchanged": False,
            "active_version": version_id,
            "model_key": embedding_backend.model_key,
            "vector_dim": embedding_backend.dimension,
            "parent_count": len(corpus.parents),
            "child_count": len(corpus.children),
            "corpus_sha256": corpus.corpus_sha256,
            "vectors_sha256": vectors_sha,
            "persist_dir": str(root),
        }


@dataclass(frozen=True)
class LocalHybridSearchResult:
    """진단·평가용 상세 검색 결과."""

    hits: tuple[GuidelineHit, ...]
    status: HybridStatus
    normalization_version: str
    applied_concept_ids: tuple[str, ...]
    bm25_count: int
    dense_child_count: int
    dense_parent_count: int
    dup_parents_removed: int


class LocalHybridGuidelineSearch:
    """Parent-Child(`400/80 → ≤750`) + 로컬 ONNX Dense + Scoped Norm + BM25 RRF 검색기.

    `GuidelineSearch`와 `EvidenceResolver` 계약을 모두 구현한다.
    """

    def __init__(
        self,
        *,
        persist_dir: str | Path = DEFAULT_LOCAL_INDEX_DIR,
        model_key: str = DEFAULT_LOCAL_MODEL_KEY,
        embedding_backend: LocalEmbeddingBackend | None = None,
        models_dir: str | Path | None = None,
        similarity_threshold: float | None = None,
        candidate_k: int = DEFAULT_CANDIDATE_K,
        rrf_k: int = DEFAULT_RRF_K,
        child_fetch_mult: int = DEFAULT_CHILD_FETCH_MULT,
        sources_dir: str | Path | None = None,
        manifest_path: str | Path = DEFAULT_MANIFEST_PATH,
        allow_legacy_v22_fallback: bool = True,
    ) -> None:
        if candidate_k < 1 or rrf_k < 1 or child_fetch_mult < 1:
            raise ValueError("candidate_k, rrf_k, child_fetch_mult는 1 이상이어야 한다")

        self.persist_dir = Path(persist_dir)
        self.candidate_k = candidate_k
        self.rrf_k = rrf_k
        self.child_fetch_mult = child_fetch_mult
        self.allow_legacy_v22_fallback = allow_legacy_v22_fallback

        spec: LocalEmbeddingModelSpec | None = None
        if embedding_backend is None:
            spec = get_local_embedding_spec(model_key)
            embedding_backend = OnnxLocalEmbeddingModel(
                spec,
                models_dir=Path(models_dir) if models_dir else None,
            )
        else:
            try:
                spec = get_local_embedding_spec(embedding_backend.model_key)
            except ValueError:
                spec = None

        self._spec = spec
        self._backend = embedding_backend
        self.model_key = embedding_backend.model_key
        self.dimension = embedding_backend.dimension
        if similarity_threshold is not None:
            self.similarity_threshold = float(similarity_threshold)
        elif spec is not None:
            self.similarity_threshold = spec.default_similarity_threshold
        else:
            self.similarity_threshold = 0.50

        # 시작 시점에 모델 무결성과 활성 로컬 색인 무결성을 즉시 검증(fail-closed).
        self._backend.verify_available()
        self._loaded = _load_and_verify_version(
            self.persist_dir,
            version_id=None,
            expected_model_key=self.model_key,
            expected_dimension=self.dimension,
            expected_spec=self._spec,
        )
        try:
            self._bm25 = Bm25GuidelineSearch(
                self._loaded.parents,
                min_score=0.0,
                enable_bilingual_expand=False,
            )
        except Exception as exc:
            raise GuidelineSearchError(
                f"로컬 BM25 색인 초기화 실패 ({type(exc).__name__})"
            ) from exc
        self._version_evidence_cache: dict[str, dict[tuple[str, str], GuidelineHit]] = {
            self._loaded.version_id: {
                key: GuidelineHit(
                    doc_id=chunk.doc_id,
                    section=chunk.section,
                    text=chunk.text,
                    source_url=chunk.source_url,
                )
                for key, chunk in self._loaded.parent_by_key.items()
            }
        }
        self._legacy_v22_index: dict[tuple[str, str], GuidelineHit] = {}
        if allow_legacy_v22_fallback and sources_dir is not None and Path(sources_dir).exists():
            try:
                v22_chunks, _ = load_guideline_chunks(
                    sources_dir,
                    manifest_path=manifest_path,
                    chunk_size=900,
                    chunk_overlap=180,
                    require_approved=True,
                    fail_on_approved_issue=True,
                )
                self._legacy_v22_index = {
                    (c.doc_id, c.section): GuidelineHit(
                        doc_id=c.doc_id,
                        section=c.section,
                        text=c.text,
                        source_url=c.source_url,
                    )
                    for c in v22_chunks
                }
            except (ValueError, OSError) as exc:
                logger.warning("레거시 v2.2 역조회 보조 색인 로드 생략 (%s)", type(exc).__name__)

    @property
    def active_version(self) -> str:
        return self._loaded.version_id

    @property
    def active_meta(self) -> dict[str, Any]:
        return dict(self._loaded.meta)

    def _dense_search_parents_sync(
        self, normalized_query: str, *, parent_limit: int
    ) -> tuple[list[tuple[GuidelineHit, float]], dict[tuple[str, str], float], int, int]:
        import numpy as np

        try:
            q_vecs = self._backend.embed_queries([normalized_query])
            if not q_vecs:
                raise GuidelineSearchError("로컬 질의 임베딩이 비어 있다.")
            q_vec = np.asarray(q_vecs[0], dtype=np.float32)
            if q_vec.shape != (self.dimension,) or not np.all(np.isfinite(q_vec)):
                raise GuidelineSearchError(
                    "로컬 질의 임베딩 차원/수치 오류: "
                    f"got={q_vec.shape}, expected=({self.dimension},)"
                )
            norm = float(np.linalg.norm(q_vec))
            if norm > 1e-12:
                q_vec = q_vec / norm

            sims = self._loaded.vectors @ q_vec
        except GuidelineSearchError:
            raise
        except Exception as exc:
            raise GuidelineSearchError(
                f"로컬 Dense 검색 실패 ({self.model_key}, {type(exc).__name__})"
            ) from exc

        passing = np.where(sims >= self.similarity_threshold)[0]
        if len(passing) == 0:
            return [], {}, 0, 0

        top_child_cap = min(
            len(passing), max(parent_limit * self.child_fetch_mult, self.candidate_k * 3)
        )
        order = np.argsort(-sims[passing])[:top_child_cap]
        child_hits = [
            (self._loaded.children[int(passing[idx])], float(sims[int(passing[idx])]))
            for idx in order
        ]
        restored, dup_removed = restore_dedup_parents(child_hits, limit=parent_limit)
        scores = {(hit.doc_id, hit.section): round(score, 6) for hit, score in restored}
        return restored, scores, len(child_hits), dup_removed

    async def search_with_details(self, query: str, limit: int = 5) -> LocalHybridSearchResult:
        """상세 상태와 정규화·중복제거 추적을 포함한 로컬 하이브리드 검색을 실행한다."""
        if limit < 1:
            raise ValueError("limit은 1 이상이어야 한다")
        cleaned = query.strip() if query else ""
        if not cleaned:
            return LocalHybridSearchResult(
                hits=(),
                status=HybridStatus.OK,
                normalization_version=NORMALIZATION_VERSION,
                applied_concept_ids=(),
                bm25_count=0,
                dense_child_count=0,
                dense_parent_count=0,
                dup_parents_removed=0,
            )

        try:
            norm = normalize_clinical_query_v056(cleaned)
            if not norm.group_c_query:
                return LocalHybridSearchResult(
                    hits=(),
                    status=HybridStatus.OK,
                    normalization_version=NORMALIZATION_VERSION,
                    applied_concept_ids=norm.applied_concept_ids,
                    bm25_count=0,
                    dense_child_count=0,
                    dense_parent_count=0,
                    dup_parents_removed=0,
                )

            fetch_k = max(self.candidate_k, limit)
            # 실패 시 조용한 저하 없이 GuidelineSearchError를 전파한다.
            dense_pairs, dense_scores, child_count, dup_removed = await asyncio.to_thread(
                self._dense_search_parents_sync,
                norm.group_c_query,
                parent_limit=fetch_k,
            )

            # Dense가 정상 실행되었는데 임계치 이상 결과가 0건이면 범위 밖(OOS)으로 간주.
            if not dense_pairs:
                return LocalHybridSearchResult(
                    hits=(),
                    status=HybridStatus.OK,
                    normalization_version=NORMALIZATION_VERSION,
                    applied_concept_ids=norm.applied_concept_ids,
                    bm25_count=0,
                    dense_child_count=0,
                    dense_parent_count=0,
                    dup_parents_removed=0,
                )

            bm25_scored = await self._bm25.search_with_scores(norm.group_c_query, limit=fetch_k)
            bm25_hits = tuple(hit for hit, _ in bm25_scored)
            bm25_scores = {(hit.doc_id, hit.section): score for hit, score in bm25_scored}
            dense_hits = tuple(hit for hit, _ in dense_pairs)

            candidates = fuse_rrf(
                bm25_hits,
                dense_hits,
                rrf_k=self.rrf_k,
                bm25_weight=1.0,
                dense_weight=1.0,
                bm25_scores=bm25_scores,
                dense_scores=dense_scores,
            )
        except GuidelineSearchError:
            raise
        except Exception as exc:
            raise GuidelineSearchError(
                f"로컬 하이브리드 검색 처리 실패 ({type(exc).__name__})"
            ) from exc

        return LocalHybridSearchResult(
            hits=tuple(c.hit for c in candidates[:limit]),
            status=HybridStatus.OK,
            normalization_version=NORMALIZATION_VERSION,
            applied_concept_ids=norm.applied_concept_ids,
            bm25_count=len(bm25_hits),
            dense_child_count=child_count,
            dense_parent_count=len(dense_hits),
            dup_parents_removed=dup_removed,
        )

    async def search(self, query: str, limit: int = 5) -> tuple[GuidelineHit, ...]:
        """`GuidelineSearch` 계약: 상위 `limit`개 Parent 가이드라인 구절(`<=750자`)을 돌려준다."""
        result = await self.search_with_details(query, limit=limit)
        return result.hits

    def _resolve_evidence_sync(
        self, doc_id: str, section: str, *, version_id: str | None = None
    ) -> tuple[GuidelineHit | None, str]:
        d_key = (doc_id.strip(), section.strip())
        if not d_key[0] or not d_key[1]:
            return None, "invalid_key"

        if version_id is not None:
            if version_id in {"legacy_v22", "v2.2", "v2.0"}:
                if self.allow_legacy_v22_fallback and d_key in self._legacy_v22_index:
                    return self._legacy_v22_index[d_key], "legacy_v22_fallback"
                return None, "not_found"
            cached = self._version_evidence_cache.get(version_id)
            if cached is None:
                loaded_snap = _load_and_verify_version(
                    self.persist_dir,
                    version_id=version_id,
                    expected_model_key=self.model_key,
                    expected_dimension=self.dimension,
                    expected_spec=self._spec,
                )
                cached = {
                    key: GuidelineHit(
                        doc_id=chunk.doc_id,
                        section=chunk.section,
                        text=chunk.text,
                        source_url=chunk.source_url,
                    )
                    for key, chunk in loaded_snap.parent_by_key.items()
                }
                self._version_evidence_cache[version_id] = cached
            hit = cached.get(d_key)
            return hit, ("active_parent_child" if hit else "not_found")

        active_hit = self._version_evidence_cache[self._loaded.version_id].get(d_key)
        if active_hit is not None:
            return active_hit, "active_parent_child"

        if self.allow_legacy_v22_fallback and d_key in self._legacy_v22_index:
            return self._legacy_v22_index[d_key], "legacy_v22_fallback"

        return None, "not_found"

    async def resolve_evidence_with_provenance(
        self, doc_id: str, section: str, *, version_id: str | None = None
    ) -> tuple[GuidelineHit | None, str]:
        """`EvidenceRef` 역조회 결과와 출처(`active_parent_child` 등)를 반환한다."""
        return await asyncio.to_thread(
            self._resolve_evidence_sync,
            doc_id,
            section,
            version_id=version_id,
        )

    async def resolve_evidence(
        self, doc_id: str, section: str, *, version_id: str | None = None
    ) -> GuidelineHit | None:
        """`EvidenceResolver` 계약: 승인 색인 또는 검증된 v2.2 스냅샷에서 원문을 역조회한다."""
        hit, _ = await self.resolve_evidence_with_provenance(doc_id, section, version_id=version_id)
        return hit
