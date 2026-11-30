"""EXP-31: 최종 후보 설정 동결 매니페스트 및 GP 독립 블라인드 평가 준비 프로토콜.

설계 원칙:
- 최종 후보를 선정한 직후, 재현에 필요한 코드 커밋 SHA, clean working tree 여부,
  모델 리비전·SHA-256, 코퍼스·원문 SHA-256, 청킹·색인 fingerprint, 정규화 규칙 해시,
  RRF 파라미터, 개발셋에서 보정·동결한 유사도 임계치, 반환 규격, 의존성 스냅샷을
  단일 JSON 매니페스트로 동결한다.
- 외부 GP 평가셋이 아직 제공되지 않았으면 반드시 `READY / NOT RUN`으로 보고한다.
- EXP-23 드라이런을 새로운 독립 평가 완료로 혼동하지 않는다.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.recommender.rag_sources import DEFAULT_MANIFEST_PATH, load_source_manifest
from scripts.v055.eval_metrics import (
    compute_prediction_digest,
    export_blind_predictions_payload,
    load_blind_queries_only,
    score_blind_predictions,
)
from scripts.v055.local_embeddings import LocalModelSpec

REPO_ROOT = Path(__file__).resolve().parents[3]


def _git_info() -> dict[str, Any]:
    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT), text=True
        ).strip()
        branch = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(REPO_ROOT), text=True
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "status", "--porcelain"], cwd=str(REPO_ROOT), text=True
            ).strip()
        )
        return {"git_sha": sha, "branch": branch, "clean_working_tree": not dirty}
    except Exception:
        return {"git_sha": "unknown", "branch": "unknown", "clean_working_tree": False}


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rel_path(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(REPO_ROOT.resolve()))
    except ValueError:
        return str(p)


def build_frozen_candidate_manifest(
    *,
    candidate_name: str,
    model_spec: LocalModelSpec,
    verified_model_hashes: dict[str, str],
    corpus_sha256: str,
    spec_fingerprint: str,
    chunking_config: dict[str, int],
    rrf_config: dict[str, Any],
    similarity_threshold: float,
    normalization_version: str,
    normalization_rules_sha256: str,
    eval_script_paths: list[Path],
    vector_cache_path: Path | None = None,
    eligibility_rule: str = "Parent-Child <=750 chars (0 hits >800 chars), RRF w=1:1 K=10",
) -> dict[str, Any]:
    """EXP-31 동결 후보 매니페스트를 생성한다."""
    if not verified_model_hashes.get("onnx_sha256") or not verified_model_hashes.get(
        "tokenizer_sha256"
    ):
        raise ValueError("verified_model_hashes must include actual onnx_sha256 & tokenizer_sha256")
    for p in eval_script_paths:
        if not p.exists():
            raise FileNotFoundError(f"Evaluation script missing for freeze manifest: {p}")

    specs, manifest_sha = load_source_manifest(DEFAULT_MANIFEST_PATH)
    approved_sources = [
        {
            "artifact_id": s.artifact_id,
            "doc_id": s.doc_id,
            "expected_sha256": s.expected_sha256,
            "language": s.language,
        }
        for s in specs
        if s.review_status == "approved"
    ]

    deps: dict[str, str] = {}
    for pkg in ("onnxruntime", "tokenizers", "numpy", "rank-bm25", "chromadb", "pypdf"):
        try:
            deps[pkg] = importlib.metadata.version(pkg)
        except Exception:
            deps[pkg] = "unavailable"

    vector_cache_sha = (
        _file_sha256(vector_cache_path)
        if vector_cache_path is not None and vector_cache_path.exists()
        else None
    )

    manifest: dict[str, Any] = {
        "freeze_version": "v0.5.6-exp31",
        "frozen_at_utc": datetime.now(UTC).isoformat(),
        "candidate_name": candidate_name,
        "eligibility_rule": eligibility_rule,
        "git_state": _git_info(),
        "model": {
            "model_key": model_spec.model_key,
            "repo_id": model_spec.repo_id,
            "revision": model_spec.revision,
            "license": model_spec.license_id,
            "onnx_file": model_spec.onnx_file,
            "onnx_sha256": verified_model_hashes["onnx_sha256"],
            "tokenizer_sha256": verified_model_hashes["tokenizer_sha256"],
            "dimension": model_spec.dimension,
            "pooling": model_spec.pooling,
            "max_tokens": model_spec.max_tokens,
            "external_transmission": model_spec.external_transmission,
        },
        "corpus": {
            "source_manifest_sha256": manifest_sha,
            "approved_sources": approved_sources,
            "index_corpus_sha256": corpus_sha256,
            "spec_fingerprint": spec_fingerprint,
            "vector_cache_sha256": vector_cache_sha,
        },
        "chunking": chunking_config,
        "normalization": {
            "version": normalization_version,
            "rules_sha256": normalization_rules_sha256,
        },
        "retrieval": {
            "rrf": rrf_config,
            "calibrated_similarity_threshold_dev": similarity_threshold,
            "threshold_frozen_before_independent_eval": True,
        },
        "output_contract": {
            "fields": ["doc_id", "section", "text", "source_url"],
            "hit_text_max": 800,
            "requires_clinical_review": True,
            "safety_boundary": "retrieval_guard -> hybrid_search -> calibrated_min_score",
        },
        "evaluation_code_sha256": {_rel_path(p): _file_sha256(p) for p in eval_script_paths},
        "runtime_environment": {
            "python_version": sys.version.split()[0],
            "dependencies": deps,
        },
        "independent_gp_evaluation_status": "READY / NOT RUN",
        "prior_exp23_dry_run_note": (
            "v0.5.5 EXP-23 드라이런은 내부 38문항 프로토콜 검증용이며 새로운 독립 평가가 아님."
        ),
    }
    manifest["manifest_digest_sha256"] = hashlib.sha256(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    return manifest


__all__ = [
    "build_frozen_candidate_manifest",
    "compute_prediction_digest",
    "export_blind_predictions_payload",
    "load_blind_queries_only",
    "score_blind_predictions",
]
