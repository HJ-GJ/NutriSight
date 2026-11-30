"""로컬 ONNX INT8 다국어 임베딩 모델 로더·무결성 검증 모듈 (외부 API 전송 0건).

지원 프로필 (`model_manifest.json`):
- `bge_m3_int8` (`Xenova/bge-m3`, MIT, 1024d, 기본 고정밀 프로필)
- `arctic_m_v20_int8` (`Snowflake/snowflake-arctic-embed-m-v2.0`, Apache-2.0, 768d, 경량 프로필)

보안·장애 원칙:
- 런타임(`ensure_loaded`)에서는 네트워크 다운로드(`local_files_only=True`)를 절대 수행하지 않는다.
- 모델·토크나이저 파일 존재와 SHA-256을 로드 전에 검증한다.
- 로드/무결성 실패는 인스턴스에 기록해 후속 요청마다 재로드를 반복하지 않는다.
- 추론·메모리 오류는 `GuidelineSearchError`로 명시적 전파한다.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.recommender.guideline_types import GuidelineSearchError

_MODEL_MANIFEST_PATH = Path(__file__).resolve().parent / "model_manifest.json"
DEFAULT_LOCAL_MODEL_KEY = "bge_m3_int8"


def _compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


@dataclass(frozen=True)
class LocalEmbeddingModelSpec:
    """고정 리비전·SHA-256·임계치가 선언된 로컬 임베딩 모델 프로필."""

    model_key: str
    profile: str
    repo_id: str
    revision: str
    license_id: str
    onnx_file: str
    onnx_sha256: str
    tokenizer_file: str
    tokenizer_sha256: str
    dimension: int
    max_tokens: int
    pooling: str  # "cls" | "sentence_embedding" | "mean"
    query_prefix: str
    passage_prefix: str
    default_similarity_threshold: float
    external_transmission: bool
    notes: str


class LocalEmbeddingBackend(Protocol):
    """로컬 Dense 검색기가 사용하는 임베딩 백엔드 인터페이스 (테스트 모의 가능)."""

    model_key: str
    dimension: int

    def verify_available(self) -> None:
        """모델 파일과 무결성이 유효한지 확인한다. 실패 시 `GuidelineSearchError`."""
        ...

    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        """L2 정규화된 질의 임베딩 목록을 반환한다."""
        ...

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        """L2 정규화된 구절 임베딩 목록을 반환한다."""
        ...


def load_local_embedding_specs(
    manifest_path: Path = _MODEL_MANIFEST_PATH,
) -> tuple[LocalEmbeddingModelSpec, ...]:
    """`model_manifest.json`에서 검증된 로컬 임베딩 모델 프로필 목록을 읽는다."""
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    specs: list[LocalEmbeddingModelSpec] = []
    for item in data.get("local_embedding_models", []):
        specs.append(
            LocalEmbeddingModelSpec(
                model_key=str(item["model_key"]),
                profile=str(item.get("profile", "")),
                repo_id=str(item["repo_id"]),
                revision=str(item["revision"]),
                license_id=str(item["license"]),
                onnx_file=str(item["onnx_file"]),
                onnx_sha256=str(item["onnx_sha256"]),
                tokenizer_file=str(item.get("tokenizer_file", "tokenizer.json")),
                tokenizer_sha256=str(item["tokenizer_sha256"]),
                dimension=int(item["dimension"]),
                max_tokens=int(item.get("max_tokens", 512)),
                pooling=str(item["pooling"]),
                query_prefix=str(item.get("query_prefix", "")),
                passage_prefix=str(item.get("passage_prefix", "")),
                default_similarity_threshold=float(item["default_similarity_threshold"]),
                external_transmission=bool(item.get("external_transmission", False)),
                notes=str(item.get("notes", "")),
            )
        )
    return tuple(specs)


def get_local_embedding_spec(
    model_key: str, manifest_path: Path = _MODEL_MANIFEST_PATH
) -> LocalEmbeddingModelSpec:
    """모델 키에 해당하는 프로필을 반환한다. 없으면 `ValueError`."""
    normalized = model_key.strip()
    for spec in load_local_embedding_specs(manifest_path):
        if spec.model_key == normalized:
            return spec
    available = ", ".join(s.model_key for s in load_local_embedding_specs(manifest_path))
    raise ValueError(
        f"지원하지 않는 RAG_LOCAL_EMBEDDING_MODEL: {model_key!r} (지원 프로필: {available})"
    )


def _resolve_model_files(
    spec: LocalEmbeddingModelSpec,
    *,
    models_dir: Path | None = None,
    allow_download: bool = False,
) -> tuple[Path, Path]:
    """로컬 디렉터리 우선 확인 후 HuggingFace 로컬 캐시에서 ONNX·토크나이저 경로를 찾는다."""
    if spec.external_transmission:
        raise GuidelineSearchError(f"외부 전송이 금지된 로컬 모델 정책 위반: {spec.model_key}")

    if models_dir is not None:
        candidate_dir = Path(models_dir) / spec.model_key
        onnx_candidate = candidate_dir / spec.onnx_file
        tok_candidate = candidate_dir / spec.tokenizer_file
        if onnx_candidate.is_file() and tok_candidate.is_file():
            return onnx_candidate, tok_candidate
        # flat layout (model_int8.onnx directly inside <models_dir>/<model_key>/)
        flat_onnx = candidate_dir / Path(spec.onnx_file).name
        if flat_onnx.is_file() and tok_candidate.is_file():
            return flat_onnx, tok_candidate

    try:
        from huggingface_hub import hf_hub_download
    except ImportError as exc:
        raise GuidelineSearchError(
            f"로컬 모델 파일을 찾지 못했고 huggingface_hub도 없다: {spec.model_key}"
        ) from exc

    try:
        onnx_path = Path(
            hf_hub_download(
                spec.repo_id,
                spec.onnx_file,
                revision=spec.revision,
                local_files_only=not allow_download,
            )
        )
        tok_path = Path(
            hf_hub_download(
                spec.repo_id,
                spec.tokenizer_file,
                revision=spec.revision,
                local_files_only=not allow_download,
            )
        )
    except Exception as exc:
        raise GuidelineSearchError(
            f"로컬 모델 파일({spec.model_key}, {spec.repo_id}@{spec.revision[:8]})이 없다. "
            "먼저 `uv run python scripts/index_local_guidelines.py --download-model`로 "
            f"모델을 배치하세요 ({type(exc).__name__})."
        ) from exc

    return onnx_path, tok_path


def verify_local_model_files(
    spec: LocalEmbeddingModelSpec,
    *,
    models_dir: Path | None = None,
    allow_download: bool = False,
) -> tuple[Path, Path]:
    """ONNX 및 토크나이저 파일의 존재와 SHA-256 체크섬을 검증한다."""
    onnx_path, tok_path = _resolve_model_files(
        spec, models_dir=models_dir, allow_download=allow_download
    )
    actual_onnx = _compute_file_sha256(onnx_path)
    if actual_onnx != spec.onnx_sha256:
        raise GuidelineSearchError(
            f"{spec.model_key} ONNX 파일 SHA-256 불일치: "
            f"expected={spec.onnx_sha256[:12]}..., actual={actual_onnx[:12]}..."
        )
    actual_tok = _compute_file_sha256(tok_path)
    if actual_tok != spec.tokenizer_sha256:
        raise GuidelineSearchError(
            f"{spec.model_key} tokenizer.json SHA-256 불일치: "
            f"expected={spec.tokenizer_sha256[:12]}..., actual={actual_tok[:12]}..."
        )
    return onnx_path, tok_path


def download_local_model(
    model_key: str,
    *,
    models_dir: Path | None = None,
) -> dict[str, Any]:
    """CLI 전용: 지정된 로컬 임베딩 모델을 다운로드하고 SHA-256 무결성을 검증한다."""
    spec = get_local_embedding_spec(model_key)
    onnx_path, tok_path = verify_local_model_files(spec, models_dir=models_dir, allow_download=True)
    return {
        "model_key": spec.model_key,
        "repo_id": spec.repo_id,
        "revision": spec.revision,
        "license": spec.license_id,
        "dimension": spec.dimension,
        "onnx_path": str(onnx_path),
        "onnx_sha256": spec.onnx_sha256,
        "tokenizer_path": str(tok_path),
        "tokenizer_sha256": spec.tokenizer_sha256,
    }


class OnnxLocalEmbeddingModel:
    """`onnxruntime` + `tokenizers` 기반 로컬 CPU ONNX 다국어 임베딩 백엔드."""

    def __init__(
        self,
        spec: LocalEmbeddingModelSpec,
        *,
        models_dir: Path | None = None,
        intra_op_num_threads: int = 2,
    ) -> None:
        self.spec = spec
        self.model_key = spec.model_key
        self.dimension = spec.dimension
        self.models_dir = models_dir
        self.intra_op_num_threads = intra_op_num_threads
        self._lock = threading.Lock()
        self._session: Any | None = None
        self._tokenizer: Any | None = None
        self._input_names: set[str] = set()
        self._output_names: list[str] = []
        self._ready: bool = False
        self._load_error: GuidelineSearchError | None = None
        self.load_attempts: int = 0

    def verify_available(self) -> None:
        """세션 로드 전 모델 파일·SHA-256·런타임 의존성을 검증한다."""
        if self._load_error is not None:
            raise self._load_error
        import importlib.util

        for pkg in ("onnxruntime", "tokenizers"):
            if importlib.util.find_spec(pkg) is None:
                raise GuidelineSearchError(
                    f"로컬 임베딩 런타임 의존성 누락: {pkg} (`uv sync --locked` 확인 필요)"
                )
        verify_local_model_files(self.spec, models_dir=self.models_dir, allow_download=False)

    def _ensure_loaded(self) -> tuple[Any, Any]:
        if self._ready and self._session is not None and self._tokenizer is not None:
            return self._session, self._tokenizer
        with self._lock:
            if self._ready and self._session is not None and self._tokenizer is not None:
                return self._session, self._tokenizer
            if self._load_error is not None:
                raise self._load_error
            self.load_attempts += 1
            try:
                onnx_path, tok_path = verify_local_model_files(
                    self.spec, models_dir=self.models_dir, allow_download=False
                )
                import onnxruntime as ort
                from tokenizers import Tokenizer

                opts = ort.SessionOptions()
                opts.intra_op_num_threads = self.intra_op_num_threads
                opts.inter_op_num_threads = 1
                opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

                session = ort.InferenceSession(
                    str(onnx_path),
                    sess_options=opts,
                    providers=["CPUExecutionProvider"],
                )
                tokenizer = Tokenizer.from_file(str(tok_path))
                tokenizer.no_padding()
                tokenizer.no_truncation()
                input_names = {inp.name for inp in session.get_inputs()}
                output_names = [out.name for out in session.get_outputs()]
            except GuidelineSearchError as exc:
                self._load_error = exc
                raise
            except Exception as exc:
                err = GuidelineSearchError(
                    f"로컬 ONNX 임베딩 모델({self.model_key}) 로드 실패 ({type(exc).__name__})"
                )
                self._load_error = err
                raise err from exc

            self._input_names = input_names
            self._output_names = output_names
            self._session = session
            self._tokenizer = tokenizer
            self._ready = True
            return session, tokenizer

    _MAX_INFER_BATCH_SIZE = 16

    def _encode_batch(self, texts: Sequence[str], *, prefix: str) -> list[list[float]]:
        if not texts:
            return []
        if len(texts) <= self._MAX_INFER_BATCH_SIZE:
            return self._encode_slice(texts, prefix=prefix)
        out: list[list[float]] = []
        for start in range(0, len(texts), self._MAX_INFER_BATCH_SIZE):
            out.extend(
                self._encode_slice(texts[start : start + self._MAX_INFER_BATCH_SIZE], prefix=prefix)
            )
        return out

    def _encode_slice(self, texts: Sequence[str], *, prefix: str) -> list[list[float]]:
        session, tokenizer = self._ensure_loaded()
        try:
            import numpy as np

            prefixed = [f"{prefix}{text}" for text in texts]
            encodings = [tokenizer.encode(t) for t in prefixed]
            max_len = min(
                self.spec.max_tokens,
                max((len(enc.ids) for enc in encodings), default=1),
            )
            max_len = max(1, max_len)

            batch_n = len(encodings)
            input_ids = np.zeros((batch_n, max_len), dtype=np.int64)
            attention_mask = np.zeros((batch_n, max_len), dtype=np.int64)
            token_type_ids = np.zeros((batch_n, max_len), dtype=np.int64)

            for i, enc in enumerate(encodings):
                ids = enc.ids[:max_len]
                mask = enc.attention_mask[:max_len]
                tids = enc.type_ids[:max_len] if enc.type_ids else [0] * len(ids)
                length = len(ids)
                input_ids[i, :length] = ids
                attention_mask[i, :length] = mask
                token_type_ids[i, :length] = tids

            feed: dict[str, Any] = {
                "input_ids": input_ids,
                "attention_mask": attention_mask,
            }
            if "token_type_ids" in self._input_names:
                feed["token_type_ids"] = token_type_ids

            if (
                self.spec.pooling == "sentence_embedding"
                and "sentence_embedding" in self._output_names
            ):
                raw_out = session.run(["sentence_embedding"], feed)[0]
                pooled = np.asarray(raw_out, dtype=np.float32)
            else:
                token_out = np.asarray(
                    session.run([self._output_names[0]], feed)[0], dtype=np.float32
                )
                if token_out.ndim == 2:
                    pooled = token_out
                elif self.spec.pooling == "cls":
                    pooled = token_out[:, 0, :]
                else:
                    mask_f = attention_mask.astype(np.float32)[..., None]
                    summed = np.sum(token_out * mask_f, axis=1)
                    counts = np.clip(np.sum(mask_f, axis=1), 1e-9, None)
                    pooled = summed / counts

            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            norms = np.where(norms > 1e-12, norms, 1.0)
            normalized = pooled / norms
            if not np.all(np.isfinite(normalized)):
                raise GuidelineSearchError(
                    f"로컬 임베딩 출력에 비유한(NaN/Inf) 값이 포함됨: {self.model_key}"
                )
            if normalized.shape[1] != self.spec.dimension:
                raise GuidelineSearchError(
                    "로컬 임베딩 차원 불일치: "
                    f"expected={self.spec.dimension}, got={normalized.shape[1]}"
                )
            return [[float(v) for v in row] for row in normalized]
        except GuidelineSearchError:
            raise
        except Exception as exc:
            raise GuidelineSearchError(
                f"로컬 ONNX 임베딩 추론 실패 ({self.model_key}, {type(exc).__name__})"
            ) from exc

    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        return self._encode_batch(texts, prefix=self.spec.query_prefix)

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return self._encode_batch(texts, prefix=self.spec.passage_prefix)
