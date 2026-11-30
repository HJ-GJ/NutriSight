"""EXP-20: 외부 API 호출 없는 로컬 ONNX 다국어 임베딩 벤치마크 어댑터.

설계 원칙:
- `onnxruntime` + `tokenizers` + `numpy` + `chromadb`만으로 동작하며, 외부 API 전송($0)이 없다.
- 공식 배포처·모델 라이선스·리비전·파일 SHA-256을 매니페스트로 명시하고 검증한다.
- 기존 v2.2 활성 색인(`var/eval_chroma_final/`, `var/chroma_guidelines/`)은 절대 건드리지 않고
  격리된 디렉터리(`var/exp_v055/`)만 사용한다.
- 모델·원문·로컬 벡터 DB는 `.gitignore` 대상(`var/`)으로 Git에 커밋하지 않는다.
"""

from __future__ import annotations

import hashlib
import json
import resource
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime as ort
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

from app.recommender.guideline_types import GuidelineHit
from app.recommender.rag_sources import GuidelineChunk

DEFAULT_MODEL_MANIFEST_PATH = Path(__file__).resolve().parent / "v055_model_manifest.json"
DEFAULT_EXP_V055_DIR = Path(__file__).resolve().parents[2] / "var" / "exp_v055"


@dataclass(frozen=True)
class LocalModelSpec:
    """로컬 다국어 임베딩 모델 사양 및 무결성 메타데이터."""

    model_key: str
    repo_id: str
    revision: str
    license_id: str
    onnx_file: str
    onnx_sha256: str
    tokenizer_file: str
    tokenizer_sha256: str
    config_file: str
    dimension: int
    max_tokens: int
    pooling: str  # "mean" | "cls" | "sentence_embedding"
    query_prefix: str
    passage_prefix: str
    external_transmission: bool
    notes: str


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def load_local_model_specs(
    manifest_path: Path = DEFAULT_MODEL_MANIFEST_PATH,
) -> list[LocalModelSpec]:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    specs: list[LocalModelSpec] = []
    for item in data.get("models", []):
        specs.append(
            LocalModelSpec(
                model_key=str(item["model_key"]),
                repo_id=str(item["repo_id"]),
                revision=str(item["revision"]),
                license_id=str(item["license"]),
                onnx_file=str(item["onnx_file"]),
                onnx_sha256=str(item["onnx_sha256"]),
                tokenizer_file=str(item.get("tokenizer_file", "tokenizer.json")),
                tokenizer_sha256=str(item["tokenizer_sha256"]),
                config_file=str(item.get("config_file", "config.json")),
                dimension=int(item["dimension"]),
                max_tokens=int(item.get("max_tokens", 512)),
                pooling=str(item["pooling"]),
                query_prefix=str(item.get("query_prefix", "")),
                passage_prefix=str(item.get("passage_prefix", "")),
                external_transmission=bool(item.get("external_transmission", False)),
                notes=str(item.get("notes", "")),
            )
        )
    return specs


def _peak_rss_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2)


class OnnxMultilingualEmbedder:
    """CPU ONNX 다국어 문장 임베딩 인코더 (L2 정규화 코사인 유사도용)."""

    def __init__(self, spec: LocalModelSpec, *, intra_op_num_threads: int = 2) -> None:
        self.spec = spec
        self.intra_op_num_threads = intra_op_num_threads
        self._session: ort.InferenceSession | None = None
        self._tokenizer: Tokenizer | None = None
        self._input_names: set[str] = set()
        self._output_names: list[str] = []
        self.load_seconds: float = 0.0
        self.verified_hashes: dict[str, str] = {}

    def ensure_loaded(self) -> None:
        if self._session is not None and self._tokenizer is not None:
            return
        t0 = time.perf_counter()
        tok_path = Path(
            hf_hub_download(
                self.spec.repo_id,
                self.spec.tokenizer_file,
                revision=self.spec.revision,
            )
        )
        cfg_path = Path(
            hf_hub_download(self.spec.repo_id, self.spec.config_file, revision=self.spec.revision)
        )
        onnx_path = Path(
            hf_hub_download(self.spec.repo_id, self.spec.onnx_file, revision=self.spec.revision)
        )

        actual_onnx_sha = compute_sha256(onnx_path)
        actual_tok_sha = compute_sha256(tok_path)
        if self.spec.onnx_sha256 and actual_onnx_sha != self.spec.onnx_sha256:
            raise ValueError(
                f"{self.spec.model_key} ONNX SHA-256 mismatch: "
                f"expected={self.spec.onnx_sha256[:12]}, actual={actual_onnx_sha[:12]}"
            )
        if self.spec.tokenizer_sha256 and actual_tok_sha != self.spec.tokenizer_sha256:
            raise ValueError(
                f"{self.spec.model_key} tokenizer SHA-256 mismatch: "
                f"expected={self.spec.tokenizer_sha256[:12]}, actual={actual_tok_sha[:12]}"
            )
        self.verified_hashes = {
            "onnx_sha256": actual_onnx_sha,
            "tokenizer_sha256": actual_tok_sha,
            "onnx_size_bytes": str(onnx_path.stat().st_size),
        }

        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        tok = Tokenizer.from_file(str(tok_path))
        tok.enable_truncation(max_length=self.spec.max_tokens)
        tok.enable_padding(pad_id=int(cfg.get("pad_token_id", 1)), pad_token="<pad>")

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = self.intra_op_num_threads
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

        sess = ort.InferenceSession(
            str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self._input_names = {i.name for i in sess.get_inputs()}
        self._output_names = [o.name for o in sess.get_outputs()]
        self._tokenizer = tok
        self._session = sess
        self.load_seconds = round(time.perf_counter() - t0, 3)

    def encode_texts(
        self, texts: Sequence[str], *, is_query: bool, batch_size: int = 8
    ) -> np.ndarray:
        self.ensure_loaded()
        assert self._session is not None and self._tokenizer is not None
        if not texts:
            return np.zeros((0, self.spec.dimension), dtype=np.float32)

        prefix = self.spec.query_prefix if is_query else self.spec.passage_prefix
        prefixed = [f"{prefix}{t}" for t in texts]
        order = sorted(range(len(prefixed)), key=lambda i: len(prefixed[i]))
        out_vectors = np.zeros((len(prefixed), self.spec.dimension), dtype=np.float32)

        for start in range(0, len(order), batch_size):
            batch_indices = order[start : start + batch_size]
            batch = [prefixed[i] for i in batch_indices]
            enc = self._tokenizer.encode_batch(batch)
            ids = np.asarray([e.ids for e in enc], dtype=np.int64)
            mask = np.asarray([e.attention_mask for e in enc], dtype=np.int64)
            feed: dict[str, Any] = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self._input_names:
                feed["token_type_ids"] = np.asarray([e.type_ids for e in enc], dtype=np.int64)

            outs = self._session.run(None, feed)
            if (
                self.spec.pooling == "sentence_embedding"
                and "sentence_embedding" in self._output_names
            ):
                emb = np.asarray(
                    outs[self._output_names.index("sentence_embedding")],
                    dtype=np.float32,
                )
            else:
                last_hidden = np.asarray(outs[0], dtype=np.float32)
                if self.spec.pooling == "mean":
                    m = mask[..., None].astype(np.float32)
                    emb = (last_hidden * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)
                else:
                    emb = last_hidden[:, 0]

            norms = np.linalg.norm(emb, axis=1, keepdims=True)
            normed = emb / np.clip(norms, 1e-12, None)
            for row_i, orig_idx in enumerate(batch_indices):
                out_vectors[orig_idx] = normed[row_i]

        return out_vectors


class LocalVectorIndex:
    """격리 캐시(`.npz`) 기반 로컬 코사인 Dense 검색기 (`GuidelineSearch` 호환)."""

    def __init__(
        self,
        *,
        embedder: OnnxMultilingualEmbedder,
        chunks: Sequence[GuidelineChunk],
        chunk_vectors: np.ndarray,
        min_score: float = 0.0,
        is_complete: bool = True,
    ) -> None:
        self.embedder = embedder
        self.chunks = tuple(chunks)
        self.chunk_vectors = chunk_vectors
        self.min_score = min_score
        self.is_complete = is_complete
        self.hits = tuple(
            GuidelineHit(
                doc_id=c.doc_id,
                section=c.section,
                text=c.text,
                source_url=c.source_url,
            )
            for c in self.chunks
        )
        self._evidence_index = {(h.doc_id, h.section): h for h in self.hits}

    def search_sync(
        self, query: str, limit: int = 10, *, min_score: float | None = None
    ) -> tuple[list[tuple[GuidelineHit, float]], float]:
        if not self.is_complete:
            raise RuntimeError(
                f"LocalVectorIndex({self.embedder.spec.model_key}) is incomplete; "
                "partial checkpoint cannot be evaluated"
            )
        t0 = time.perf_counter()
        q_vec = self.embedder.encode_texts([query], is_query=True, batch_size=1)[0]
        sims = self.chunk_vectors @ q_vec
        thresh = self.min_score if min_score is None else min_score
        top_idx = np.argsort(-sims)[: max(limit * 2, limit)]
        results: list[tuple[GuidelineHit, float]] = []
        for idx in top_idx:
            score = float(sims[int(idx)])
            if score < thresh:
                continue
            results.append((self.hits[int(idx)], round(score, 6)))
            if len(results) >= limit:
                break
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return results, latency_ms

    async def search(self, query: str, limit: int = 5) -> tuple[GuidelineHit, ...]:
        items, _ = self.search_sync(query, limit=limit)
        return tuple(h for h, _ in items)

    async def resolve_evidence(self, doc_id: str, section: str) -> GuidelineHit | None:
        return self._evidence_index.get((doc_id.strip(), section.strip()))


def _compute_corpus_sha256(chunks: Sequence[GuidelineChunk]) -> str:
    h = hashlib.sha256()
    for c in chunks:
        h.update(f"{c.doc_id}\x1f{c.section}\x1f{c.document_title}\x1f{c.text}\n".encode())
    return h.hexdigest()


def _compute_spec_fingerprint(spec: LocalModelSpec, verified_hashes: dict[str, str]) -> str:
    payload = {
        "model_key": spec.model_key,
        "repo_id": spec.repo_id,
        "revision": spec.revision,
        "dimension": spec.dimension,
        "max_tokens": spec.max_tokens,
        "pooling": spec.pooling,
        "query_prefix": spec.query_prefix,
        "passage_prefix": spec.passage_prefix,
        "onnx_sha256": verified_hashes.get("onnx_sha256", spec.onnx_sha256),
        "tokenizer_sha256": verified_hashes.get("tokenizer_sha256", spec.tokenizer_sha256),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def build_or_load_local_index(
    spec: LocalModelSpec,
    chunks: Sequence[GuidelineChunk],
    *,
    cache_dir: Path = DEFAULT_EXP_V055_DIR / "embeddings",
    batch_size: int = 8,
    max_new_chunks: int | None = None,
    embedder: OnnxMultilingualEmbedder | None = None,
) -> tuple[LocalVectorIndex, dict[str, Any]]:
    """격리 캐시에서 청크 벡터를 로드하거나 최초 1회 로컬 ONNX로 색인을 구축한다."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / f"{spec.model_key}_v22.npz"
    ckpt_path = cache_dir / f"{spec.model_key}_v22_ckpt.npz"
    if embedder is None:
        embedder = OnnxMultilingualEmbedder(spec)
    embedder.ensure_loaded()

    expected_keys = [f"{c.doc_id}::{c.section}" for c in chunks]
    corpus_sha256 = _compute_corpus_sha256(chunks)
    spec_fp = _compute_spec_fingerprint(spec, embedder.verified_hashes)

    loaded_from_cache = False
    index_build_seconds = 0.0
    vectors: np.ndarray | None = None
    is_complete = False

    if cache_path.exists():
        data = np.load(cache_path, allow_pickle=False)
        cached_keys = [str(x) for x in data["keys"].tolist()]
        cached_corpus = str(data["corpus_sha256"][0]) if "corpus_sha256" in data.files else ""
        cached_spec = str(data["spec_fingerprint"][0]) if "spec_fingerprint" in data.files else ""
        if (
            cached_keys == expected_keys
            and data["vectors"].shape == (len(chunks), spec.dimension)
            and cached_corpus == corpus_sha256
            and cached_spec == spec_fp
        ):
            vectors = np.asarray(data["vectors"], dtype=np.float32)
            index_build_seconds = float(data["build_seconds"][0])
            loaded_from_cache = True
            is_complete = True
        else:
            cache_path.unlink()

    if not loaded_from_cache or vectors is None:
        done_count = 0
        elapsed_so_far = 0.0
        vectors = np.zeros((len(chunks), spec.dimension), dtype=np.float32)

        if ckpt_path.exists():
            ck = np.load(ckpt_path, allow_pickle=False)
            ck_keys = [str(x) for x in ck["keys"].tolist()]
            ck_corpus = str(ck["corpus_sha256"][0]) if "corpus_sha256" in ck.files else ""
            ck_spec = str(ck["spec_fingerprint"][0]) if "spec_fingerprint" in ck.files else ""
            if (
                ck_keys == expected_keys
                and ck["vectors"].shape == (len(chunks), spec.dimension)
                and ck_corpus == corpus_sha256
                and ck_spec == spec_fp
            ):
                vectors = np.asarray(ck["vectors"], dtype=np.float32)
                done_count = int(ck["done_count"][0])
                elapsed_so_far = float(ck["elapsed_seconds"][0])
            else:
                ckpt_path.unlink()

        texts = [f"{c.document_title} {c.section} {c.text}" for c in chunks]
        target_end = (
            len(chunks) if max_new_chunks is None else min(len(chunks), done_count + max_new_chunks)
        )
        step = 100
        while done_count < target_end:
            sub_end = min(target_end, done_count + step)
            t0 = time.perf_counter()
            sub_vecs = embedder.encode_texts(
                texts[done_count:sub_end], is_query=False, batch_size=batch_size
            )
            elapsed_so_far += time.perf_counter() - t0
            vectors[done_count:sub_end] = sub_vecs
            done_count = sub_end
            np.savez_compressed(
                ckpt_path,
                keys=np.asarray(expected_keys),
                vectors=vectors.astype(np.float32),
                done_count=np.asarray([done_count], dtype=np.int64),
                elapsed_seconds=np.asarray([elapsed_so_far], dtype=np.float64),
                corpus_sha256=np.asarray([corpus_sha256]),
                spec_fingerprint=np.asarray([spec_fp]),
            )

        index_build_seconds = round(elapsed_so_far, 3)
        if done_count >= len(chunks):
            is_complete = True
            np.savez_compressed(
                cache_path,
                keys=np.asarray(expected_keys),
                vectors=vectors.astype(np.float32),
                build_seconds=np.asarray([index_build_seconds], dtype=np.float64),
                corpus_sha256=np.asarray([corpus_sha256]),
                spec_fingerprint=np.asarray([spec_fp]),
            )
            if ckpt_path.exists():
                ckpt_path.unlink()

    stats = {
        "model_key": spec.model_key,
        "repo_id": spec.repo_id,
        "revision": spec.revision,
        "license": spec.license_id,
        "dimension": spec.dimension,
        "pooling": spec.pooling,
        "external_transmission": spec.external_transmission,
        "loaded_from_cache": loaded_from_cache,
        "is_complete": is_complete,
        "corpus_sha256": corpus_sha256,
        "spec_fingerprint": spec_fp,
        "index_build_seconds": index_build_seconds,
        "load_seconds": embedder.load_seconds,
        "peak_rss_mb": _peak_rss_mb(),
        **embedder.verified_hashes,
    }
    return LocalVectorIndex(
        embedder=embedder, chunks=chunks, chunk_vectors=vectors, is_complete=is_complete
    ), stats
