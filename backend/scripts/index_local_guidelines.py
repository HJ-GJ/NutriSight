"""NutriSight v0.5.6 로컬 Parent-Child ONNX 다국어 가이드라인 색인·모델 관리 CLI.

외부 OpenAI/Claude API 호출 없이(`$0`) 승인 원문 4종에서 로컬 ONNX INT8 색인을 구축한다.
기존 Chroma 색인(`var/chroma_guidelines`)과는 완전히 분리된 경로(`var/local_guidelines`)를 쓴다.

사용 예시:
  cd backend
  uv run python scripts/index_local_guidelines.py --audit-only
  uv run python scripts/index_local_guidelines.py --download-model --model-key bge_m3_int8
  uv run python scripts/index_local_guidelines.py --model-key bge_m3_int8
  uv run python scripts/index_local_guidelines.py \\
    --model-key arctic_m_v20_int8 --persist-dir ../var/local_guidelines_arctic
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import Settings, rag_paths  # noqa: E402
from app.recommender.local_embeddings import (  # noqa: E402
    download_local_model,
    get_local_embedding_spec,
)
from app.recommender.local_hybrid_search import index_local_guideline_sources  # noqa: E402
from app.recommender.rag_sources import audit_source_manifest  # noqa: E402


def main() -> int:
    settings = Settings()
    paths = rag_paths(settings)

    parser = argparse.ArgumentParser(
        description="NutriSight v0.5.6 로컬 Parent-Child 가이드라인 색인·모델 관리 CLI"
    )
    parser.add_argument("--sources-dir", default=str(settings.rag_sources_dir))
    parser.add_argument("--manifest-path", default=str(settings.rag_manifest_path))
    parser.add_argument("--persist-dir", default=str(paths.local_index_dir))
    parser.add_argument("--model-key", default=settings.rag_local_embedding_model)
    parser.add_argument(
        "--models-dir",
        default=str(settings.rag_local_models_dir) if settings.rag_local_models_dir else None,
    )
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--rebuild", action="store_true", help="기존 색인을 무시하고 새 버전 구축")
    parser.add_argument(
        "--audit-only", action="store_true", help="색인 없이 원문·모델 매니페스트 감사 결과만 출력"
    )
    parser.add_argument(
        "--download-model",
        action="store_true",
        help="지정된 model_key의 ONNX·토크나이저를 받고 SHA-256을 검증한다",
    )
    args = parser.parse_args()

    spec = get_local_embedding_spec(args.model_key)
    models_dir = Path(args.models_dir) if args.models_dir else None

    if args.audit_only:
        audit = audit_source_manifest(args.sources_dir, manifest_path=args.manifest_path)
        print(
            json.dumps(
                {
                    "sources_audit": audit,
                    "selected_model_profile": {
                        "model_key": spec.model_key,
                        "profile": spec.profile,
                        "repo_id": spec.repo_id,
                        "revision": spec.revision,
                        "license": spec.license_id,
                        "dimension": spec.dimension,
                        "default_similarity_threshold": spec.default_similarity_threshold,
                        "onnx_sha256": spec.onnx_sha256,
                        "tokenizer_sha256": spec.tokenizer_sha256,
                    },
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.download_model:
        dl_info = download_local_model(args.model_key, models_dir=models_dir)
        print(json.dumps({"downloaded": dl_info}, ensure_ascii=False, indent=2))
        return 0

    report = index_local_guideline_sources(
        sources_dir=args.sources_dir,
        persist_dir=args.persist_dir,
        manifest_path=args.manifest_path,
        model_key=args.model_key,
        models_dir=models_dir,
        batch_size=args.batch_size,
        force_rebuild=args.rebuild,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
