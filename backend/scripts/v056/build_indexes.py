"""v0.5.6 Parent-Child Child 임베딩 캐시 배치 구축 유틸리티 (체크포인트 재개 지원)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scripts.v055.local_embeddings import (  # noqa: E402
    build_or_load_local_index,
    load_local_model_specs,
)
from scripts.v056.chunking_pipeline import (  # noqa: E402
    build_parent_child_corpus,
    load_or_cache_source_units,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build bounded batch of v0.5.6 local ONNX index")
    parser.add_argument("--model-key", required=True)
    parser.add_argument("--parent-size", type=int, default=750)
    parser.add_argument("--parent-overlap", type=int, default=150)
    parser.add_argument("--child-size", type=int, default=400)
    parser.add_argument("--child-overlap", type=int, default=80)
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--max-new-chunks", type=int, default=900)
    args = parser.parse_args()

    units, _ = load_or_cache_source_units()
    corpus = build_parent_child_corpus(
        units,
        parent_size=args.parent_size,
        parent_overlap=args.parent_overlap,
        child_size=args.child_size,
        child_overlap=args.child_overlap,
    )
    spec = next(s for s in load_local_model_specs() if s.model_key == args.model_key)
    subdir = f"pc_{args.child_size}_{args.child_overlap}_p{args.parent_size}"
    cache_dir = BACKEND_DIR / "var" / "exp_v056" / "embeddings" / subdir

    _, stats = build_or_load_local_index(
        spec,
        corpus.child_as_chunks,
        cache_dir=cache_dir,
        batch_size=args.batch_size,
        max_new_chunks=args.max_new_chunks if args.max_new_chunks > 0 else None,
    )
    print(
        json.dumps(
            {
                "subdir": subdir,
                "total_children": len(corpus.child_as_chunks),
                **stats,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
