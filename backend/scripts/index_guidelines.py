"""공식 RAG 원문(PDF·XML) 매니페스트 감사 및 로컬 전용 버전 분리 Chroma 색인 CLI.

보안 제약(#41):
- `chromadb`는 로컬 `PersistentClient`로만 열며 HTTP/서버 모드를 쓰지 않는다.
- 다른 사람이 만든 임의의 색인 디렉터리를 신뢰해 열지 말고 각 환경에서 직접 구축한다.

사용 예시:
  cd backend
  uv run python scripts/index_guidelines.py --audit-only
  uv run python scripts/index_guidelines.py
  uv run python scripts/index_guidelines.py --model text-embedding-3-small --rebuild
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
from app.recommender.chroma_search import (  # noqa: E402
    OpenAIEmbeddingBackend,
    index_guideline_sources,
)
from app.recommender.rag_sources import audit_source_manifest  # noqa: E402


def main() -> int:
    settings = Settings()
    paths = rag_paths(settings)

    parser = argparse.ArgumentParser(description="NutriSight 공식 가이드라인 Chroma 색인 생성기")
    parser.add_argument("--sources-dir", default=str(settings.rag_sources_dir))
    parser.add_argument("--persist-dir", default=str(paths.chroma_dir))
    parser.add_argument("--manifest-path", default=str(settings.rag_manifest_path))
    parser.add_argument(
        "--model",
        default=settings.rag_embedding_model,
        help="임베딩 모델 (기본: Settings.rag_embedding_model = text-embedding-3-large)",
    )
    parser.add_argument("--chunk-size", type=int, default=900)
    parser.add_argument("--chunk-overlap", type=int, default=180)
    parser.add_argument("--rebuild", action="store_true", help="기존 색인을 무시하고 새 버전 구축")
    parser.add_argument(
        "--audit-only", action="store_true", help="색인 없이 매니페스트·원문 감사 결과만 출력"
    )
    args = parser.parse_args()

    if args.audit_only:
        audit = audit_source_manifest(args.sources_dir, manifest_path=args.manifest_path)
        print(json.dumps(audit, ensure_ascii=False, indent=2))
        return 0

    api_key = (
        settings.openai_api_key.get_secret_value().strip()
        if settings.openai_api_key is not None
        else ""
    )
    base_url = settings.openai_base_url.strip() if settings.openai_base_url else None
    backend = OpenAIEmbeddingBackend(api_key=api_key, model=args.model, base_url=base_url)
    report = index_guideline_sources(
        sources_dir=args.sources_dir,
        persist_dir=args.persist_dir,
        manifest_path=args.manifest_path,
        embedding_model=args.model,
        embedding_backend=backend,
        chunk_size=args.chunk_size,
        chunk_overlap=args.chunk_overlap,
        force_rebuild=args.rebuild,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
