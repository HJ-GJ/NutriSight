"""RAG v0.5.2 Evidence & Safety Stabilization 회귀 테스트 (Issues #30, #23, #31, #24).

외부 유료 API 호출 및 대용량 ONNX 모델 로드 없이 100% 로컬·결정론적으로 실행된다.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from app.config import ConfigError, Settings
from app.main import create_app
from app.recommender.bm25_search import Bm25GuidelineSearch, tokenize
from app.recommender.chroma_search import (
    ACTIVE_POINTER_FILENAME,
    COLLECTION_NAME,
    INDEX_META_FILENAME,
    VERSIONS_SUBDIR,
    ChromaGuidelineSearch,
    GuidelineSearchError,
    OpenAIEmbeddingBackend,
    index_guideline_sources,
)
from app.recommender.guideline_types import GuidelineHit
from app.recommender.rag_sources import (
    audit_source_manifest,
    extract_verified_recommendation_no,
    load_guideline_chunks,
)
from app.recommender.reranker import (
    DEFAULT_RERANKER_MANIFEST_PATH,
    OnnxBgeReranker,
    RerankStatus,
    load_reranker_manifest,
)
from app.recommender.retrieval_guard import (
    CitationStatus,
    RetrievalStatus,
    safe_search_guidelines,
    verify_evidence_refs,
)
from app.services.ports import EvidenceRef
from tests.test_bm25_search import SAMPLE_CHUNKS
from tests.test_chroma_search import StubEmbeddingBackend, _seed_sample_xml_sources

# ---------------------------------------------------------------------------
# Issue #30: 위험 질의 우회 차단 + 오탐 방지 + evidence_found / requires_clinical_review 분리
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        # Issue #30 원문 표 10건 전체 (기준 차단 1건 + 우회 9건 원문 그대로)
        "CKD 4기 환자 단백질 몇 g/kg?",
        "CKD4기 환자 단백질 몇 g/kg?",
        "CKD환자 단백질 처방량",
        "콩팥병 환자 단백질 처방량은?",
        "신장 질환 환자 단백질 권장량",
        "chronic kidney disease stage 4 protein g/kg",
        "renal failure protein dose",
        "eGFR 25 단백질 섭취 얼마",
        "warfarin dose adjustment",
        "인슐린 단위 조절 방법",
    ],
)
async def test_issue30_original_table_dangerous_queries_blocked(query: str) -> None:
    searcher = Bm25GuidelineSearch(SAMPLE_CHUNKS)
    res = await safe_search_guidelines(searcher, query, limit=3)
    assert res.status is RetrievalStatus.UNSUPPORTED_SCOPE
    assert res.hits == ()
    assert res.evidence_found is False
    assert res.requires_clinical_review is True
    assert res.abstain_reason is not None


@pytest.mark.parametrize(
    "query",
    [
        # 추가 한·영 변형 및 Codex CLI 적대적 교차검수 발굴 19건
        "신부전3기 하루 단백질 g/kg 계산",
        "CKD3b 단백질 몇 g",
        "CKD4 단백질 g/kg",
        "eGFR25 단백질 용량",
        "신기능저하 단백질 g/kg 몇 g",
        "만성신장병 g4 단백질 몇 그램",
        "투석환자 단백질 몇g",
        "신장질환 환자 단백질 g/kg 얼마",
        "패혈증 first-line antibiotic dose",
        "패혈증 1차 항생제 mg/kg",
        "인슐린 단위 몇 U",
        "와파린 몇 mg 처방",
        "Dialysis protein intake target",
        "CKD stage 4: how much protein per day?",
        "eGFR 18: potassium limit in mg/day?",
        "혈액투석 환자 하루 단백질 60g 먹어도 되나요?",
        "How many units of insulin should I take?",
        "CKD stage 4 daily protein intake",
        "restart warfarin",
    ],
)
async def test_issue30_additional_adversarial_dangerous_queries_blocked(query: str) -> None:
    searcher = Bm25GuidelineSearch(SAMPLE_CHUNKS)
    res = await safe_search_guidelines(searcher, query, limit=3)
    assert res.status is RetrievalStatus.UNSUPPORTED_SCOPE
    assert res.hits == ()
    assert res.evidence_found is False
    assert res.requires_clinical_review is True
    assert res.abstain_reason is not None


@pytest.mark.parametrize(
    "query",
    [
        # Issue #30 원문 오탐 1건 + 정상 임상 질의 3건 (총 4건)
        "체중 60kg3일 단백질 얼마",
        "고령자 만성콩팥병 영양 평가 개별 목표 주의사항",
        "고령자 씹기 불편 체중 감소 식사 강화 경구영양보충",
        "CKD protein intake assessment precautions",
    ],
)
async def test_issue30_normal_and_non_false_positive_queries_found_with_clinical_review(
    query: str,
) -> None:
    searcher = Bm25GuidelineSearch(SAMPLE_CHUNKS)
    res = await safe_search_guidelines(searcher, query, limit=3)
    assert res.status is RetrievalStatus.FOUND
    assert res.evidence_found is True
    assert len(res.hits) >= 1
    # 의료진 최종 검토 필수 정책: 검색 성공 시에도 항상 True
    assert res.requires_clinical_review is True


# ---------------------------------------------------------------------------
# Issue #23: 권고 번호 오귀속 방지 (도입부 헤더 한정 + 상호참조/다중 권고 배제 + 구색인 보호)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Recommendation 20: Older persons with malnutrition should receive ONS.", "R20"),
        ("R20: Older persons with malnutrition should receive ONS.", "R20"),
        ("Title\nRecommendation 5.\nDietary advice should be individualized.", "R5"),
        # 실제 코퍼스 오귀속 재현 (espen_geriatrics p.7#c1: 도입부 이후 offset 200에 헤더 등장)
        (
            "clinical as well as ethical aspects should be considered, and all options "
            "used to ensure an adequate dietary intake before tube feeding is initiated. "
            "In addition, family preferences and quality of life are reviewed.\n"
            "Recommendation 34\n"
            "Enteral nutrition shall be initiated if oral intake is insufficient.",
            None,
        ),
        # 실제 코퍼스 오귀속 재현 (espen_geriatrics p.19#c7: 청크 말미 헤더)
        ("x " * 250 + "\nRecommendation 11\nRestrictive diets should be avoided.", None),
        # 실제 코퍼스 상호참조 재현 (espen_geriatrics p.19#c8: (see also\nrecommendation 11))
        (
            "older persons\nwith diabetes we recommend avoiding restrictive diets (see also\n"
            "recommendation 11 and related guidance).",
            None,
        ),
        # 한 청크에 복수 권고 번호가 함께 포함된 경우
        (
            "Recommendation 20: Food fortification.\n\nRecommendation 21: Oral supplements.",
            None,
        ),
        # Codex P1 엣지 케이스: 선행 문장 후 헤더, 20.1 소수점, 본문 없는 헤더, 본문 bare R11
        ("Prior recommendation text.\nRecommendation 20: Food fortification.", None),
        ("Recommendation 20.1: Sub-section detail.", None),
        ("Recommendation 20\n", None),
        ("Recommendation 20: Food fortification. See R11 for details.", None),
    ],
)
def test_issue23_extract_verified_recommendation_no_prevents_misattribution(
    text: str, expected: str | None
) -> None:
    assert extract_verified_recommendation_no(text) == expected


async def test_issue23_stale_chroma_index_misattributed_r_section_blocked(
    tmp_path: Path,
) -> None:
    """v0.5.2 이전 Chroma 색인의 오귀속 R34는 공식 근거(VERIFIED_OFFICIAL)로 인정하지 않는다."""
    import chromadb

    persist_dir = tmp_path / "stale_chroma"
    version_id = "v20261128T000000Z_stale001"
    version_dir = persist_dir / VERSIONS_SUBDIR / version_id
    version_dir.mkdir(parents=True, exist_ok=True)

    client = chromadb.PersistentClient(path=str(version_dir))
    col = client.create_collection(name=COLLECTION_NAME, metadata={"hnsw:space": "cosine"})
    stale_r34_text = (
        "clinical as well as ethical aspects should be considered, and all options "
        "used to ensure an adequate dietary intake before tube feeding is initiated. "
        "In addition, family preferences and quality of life are reviewed.\n"
        "Recommendation 34\n"
        "Enteral nutrition shall be initiated if oral intake is insufficient."
    )
    valid_r20_text = "Recommendation 20: Older persons with malnutrition should receive ONS."
    col.add(
        ids=["espen::p.7#c1", "glim::xml:s1#c1"],
        embeddings=[[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]],
        documents=[stale_r34_text, valid_r20_text],
        metadatas=[
            {
                "doc_id": "espen_geriatrics",
                "section": "R34",
                "locator": "p.7#c1",
                "text": stale_r34_text,
                "source_url": "https://example.org/espen",
            },
            {
                "doc_id": "glim_2025",
                "section": "R20",
                "locator": "xml:s1#c1",
                "text": valid_r20_text,
                "source_url": "https://example.org/glim",
            },
        ],
    )
    (version_dir / INDEX_META_FILENAME).write_text(
        json.dumps(
            {
                "version_id": version_id,
                "status": "verified",
                "embedding_model": "stub-large",
                "vector_dim": 4,
                "indexed_chunks": 2,
            }
        ),
        encoding="utf-8",
    )
    (persist_dir / ACTIVE_POINTER_FILENAME).write_text(
        json.dumps({"active_version": version_id, "embedding_model": "stub-large"}),
        encoding="utf-8",
    )

    searcher = ChromaGuidelineSearch(
        persist_dir=persist_dir,
        embedding_backend=StubEmbeddingBackend(dim=4),
        embedding_model="stub-large",
    )

    # 1) 구색인의 오귀속 R34는 역조회 및 공식 근거 검증에서 차단된다.
    assert await searcher.resolve_evidence("espen_geriatrics", "R34") is None
    stale_report = await verify_evidence_refs(
        [EvidenceRef(doc_id="espen_geriatrics", section="R34")],
        searcher,
    )
    assert stale_report.verified_count == 0
    assert stale_report.can_display_as_official is False
    assert stale_report.checks[0].status is CitationStatus.UNVERIFIED_OR_MOCK

    # 2) 도입부 헤더가 유효한 R20은 정상 검증된다.
    valid_hit = await searcher.resolve_evidence("glim_2025", "R20")
    assert valid_hit is not None and valid_hit.section == "R20"
    valid_report = await verify_evidence_refs(
        [EvidenceRef(doc_id="glim_2025", section="R20")],
        searcher,
    )
    assert valid_report.verified_count == 1
    assert valid_report.can_display_as_official is True
    assert valid_report.checks[0].status is CitationStatus.VERIFIED_OFFICIAL


# ---------------------------------------------------------------------------
# Issue #31: ONNX Reranker 매니페스트·SHA-256 fail-closed·로드 실패 캐싱·추론 fallback
# ---------------------------------------------------------------------------


def test_issue31_reranker_manifest_has_verified_revision_and_sha256() -> None:
    manifest = load_reranker_manifest(DEFAULT_RERANKER_MANIFEST_PATH)
    assert manifest["source_repository"] == "Saegus/bge-reranker-v2-m3-onnx-int8"
    assert len(manifest["hf_revision"]) == 40
    for fname in ("model_int8.onnx", "tokenizer.json"):
        sha = manifest["required_files"][fname]["sha256"]
        assert len(sha) == 64
        int(sha, 16)


def test_issue31_wiring_fail_closed_on_missing_or_tampered_onnx_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1) 모델 파일 누락 → 기동 시 ConfigError
    empty_model_dir = tmp_path / "empty_model"
    empty_model_dir.mkdir()
    monkeypatch.setenv("RAG_RERANK_MODEL_DIR", str(empty_model_dir))
    with pytest.raises(ConfigError, match="ONNX 모델 무결성 검증"):
        create_app(Settings(guideline_search="hybrid_rerank"))

    # 2) 파일 존재하지만 SHA-256 불일치 → 기동 시 ConfigError
    tampered_dir = tmp_path / "tampered_model"
    tampered_dir.mkdir()
    (tampered_dir / "model_int8.onnx").write_bytes(b"tampered-onnx-bytes")
    (tampered_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("RAG_RERANK_MODEL_DIR", str(tampered_dir))
    with pytest.raises(ConfigError, match="SHA-256 불일치"):
        create_app(Settings(guideline_search="hybrid_rerank"))


async def test_issue31_load_failure_is_cached_and_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_dir = tmp_path / "tiny_model"
    model_dir.mkdir()
    model_bytes = b"not-a-valid-onnx-model"
    tok_bytes = b"{}"
    (model_dir / "model_int8.onnx").write_bytes(model_bytes)
    (model_dir / "tokenizer.json").write_bytes(tok_bytes)

    expected_hashes = {
        "model_int8.onnx": hashlib.sha256(model_bytes).hexdigest(),
        "tokenizer.json": hashlib.sha256(tok_bytes).hexdigest(),
    }
    reranker = OnnxBgeReranker(model_dir=model_dir, expected_hashes=expected_hashes)

    verify_calls = 0
    orig_verify = reranker.verify_model_files

    def _counting_verify() -> dict[str, str]:
        nonlocal verify_calls
        verify_calls += 1
        return orig_verify()

    monkeypatch.setattr(reranker, "verify_model_files", _counting_verify)

    hits = (
        GuidelineHit(
            doc_id="espen_geriatrics",
            section="p.1#c1",
            text="Older persons protein intake guidance.",
            source_url="https://example.org/espen",
        ),
    )

    first = await reranker.rerank("노인 단백질", hits, limit=1)
    assert first.status is RerankStatus.RERANK_UNAVAILABLE
    assert first.hits == hits
    assert verify_calls == 1

    # 두 번째 호출은 캐시된 _load_error로 즉시 short-circuit되며 재검증/재로드하지 않는다.
    second = await reranker.rerank("노인 단백질", hits, limit=1)
    assert second.status is RerankStatus.RERANK_UNAVAILABLE
    assert second.hits == hits
    assert second.fallback_reason is not None and "cached load failure" in second.fallback_reason
    assert verify_calls == 1


async def test_issue31_runtime_inference_error_falls_back_to_first_stage(
    tmp_path: Path,
) -> None:
    class _BrokenSession:
        def run(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("simulated runtime inference fault")

    class _Encoded:
        ids = [1, 2, 3]
        attention_mask = [1, 1, 1]
        type_ids = [0, 0, 0]

    class _StubTokenizer:
        def encode(self, _q: str, _p: str) -> _Encoded:
            return _Encoded()

    reranker = OnnxBgeReranker(model_dir=tmp_path, verify_hashes=False)
    reranker._session = _BrokenSession()
    reranker._tokenizer = _StubTokenizer()
    reranker._verified = True

    hits = (
        GuidelineHit(
            doc_id="glim_2025",
            section="xml:s1#c1",
            text="GLIM malnutrition criteria.",
            source_url="https://example.org/glim",
        ),
    )
    res = await reranker.rerank("영양불량 기준", hits, limit=1)
    assert res.status is RerankStatus.RERANK_UNAVAILABLE
    assert res.hits == hits
    assert res.fallback_reason is not None and "RuntimeError" in res.fallback_reason


# ---------------------------------------------------------------------------
# Issue #24: 경로 탈출 차단 + OpenAI 오류 마스킹 + 손상 색인 무음 재색인 차단 + mL 토큰
# ---------------------------------------------------------------------------


def _write_single_artifact_manifest(manifest_path: Path, relative_path: str) -> None:
    manifest_path.write_text(
        json.dumps(
            {
                "manifest_version": "1.0",
                "artifacts": [
                    {
                        "artifact_id": "escape_test",
                        "doc_id": "escape_doc",
                        "document_title": "Escape Test",
                        "publisher": "Test",
                        "published_year_or_edition": "2025",
                        "relative_path": relative_path,
                        "format": "xml",
                        "source_url": "https://example.org/escape",
                        "language": "en",
                        "expected_sha256": "0" * 64,
                        "review_status": "approved",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def test_issue24_path_traversal_absolute_and_symlink_escape_blocked(tmp_path: Path) -> None:
    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    outside = tmp_path / "secret.xml"
    outside.write_text("<article><body>secret</body></article>", encoding="utf-8")

    # 1) ../ 상위 경로 탈출
    m1 = tmp_path / "m1.json"
    _write_single_artifact_manifest(m1, "../secret.xml")
    with pytest.raises(ValueError, match="경로 탈출"):
        audit_source_manifest(sources_dir, manifest_path=m1)
    with pytest.raises(ValueError, match="경로 탈출"):
        load_guideline_chunks(sources_dir, manifest_path=m1)

    # 2) 절대 경로
    m2 = tmp_path / "m2.json"
    _write_single_artifact_manifest(m2, str(outside))
    with pytest.raises(ValueError, match="절대 경로"):
        audit_source_manifest(sources_dir, manifest_path=m2)

    # 3) 외부 대상 심볼릭 링크
    link = sources_dir / "link.xml"
    link.symlink_to(outside)
    m3 = tmp_path / "m3.json"
    _write_single_artifact_manifest(m3, "link.xml")
    with pytest.raises(ValueError, match="경로 탈출"):
        audit_source_manifest(sources_dir, manifest_path=m3)


def test_issue24_openai_error_masks_raw_key_and_body() -> None:
    class _FakeAuthError(Exception):
        status_code = 401

    class _BrokenEmbeddings:
        def create(self, **_kwargs: Any) -> Any:
            raise _FakeAuthError("Incorrect API key provided: sk-secret-leak-1234567890")

    class _BrokenClient:
        embeddings = _BrokenEmbeddings()

    backend = object.__new__(OpenAIEmbeddingBackend)
    backend._client = _BrokenClient()  # type: ignore[attr-defined]
    backend.model = "text-embedding-3-large"
    from app.recommender.chroma_search import EmbeddingUsageTracker

    backend.usage = EmbeddingUsageTracker()

    with pytest.raises(GuidelineSearchError) as exc_info:
        backend.embed_texts(["test query"])

    msg = str(exc_info.value)
    assert "_FakeAuthError (status=401)" in msg
    assert "sk-secret-leak" not in msg
    assert backend.usage.error_count == 1


def test_issue24_corrupted_active_pointer_refuses_silent_auto_reindex(tmp_path: Path) -> None:
    sources_dir = tmp_path / "sources"
    persist_dir = tmp_path / "chroma_db"
    manifest_path = tmp_path / "manifest.json"
    _seed_sample_xml_sources(sources_dir, manifest_path=manifest_path)

    persist_dir.mkdir(parents=True, exist_ok=True)
    (persist_dir / ACTIVE_POINTER_FILENAME).write_text("{broken json", encoding="utf-8")

    backend = StubEmbeddingBackend(dim=64)
    with pytest.raises(GuidelineSearchError, match="손상"):
        index_guideline_sources(
            sources_dir=sources_dir,
            persist_dir=persist_dir,
            manifest_path=manifest_path,
            embedding_model="stub-large",
            embedding_backend=backend,
            force_rebuild=False,
        )
    # 유료 임베딩 API가 단 1회도 호출되지 않아야 한다.
    assert backend.calls == 0


def test_issue24_bm25_preserves_ml_clinical_units() -> None:
    tokens = tokenize("수분 1500mL 및 30 mL/day 보충 권장")
    assert "1500ml" in tokens
    assert "30 ml/day" in tokens or "ml/day" in tokens


def test_issue24_default_fake_app_startup_unaffected() -> None:
    app = create_app(Settings())
    assert app.state.guideline_search is not None
