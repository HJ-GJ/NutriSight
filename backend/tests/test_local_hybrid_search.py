"""v0.5.6 `LocalHybridGuidelineSearch` 및 오픈 이슈(#21~#24, #31) 통합 검증 테스트.

모든 테스트는 외부 유료 API 호출 없이 로컬 오프라인 더블 및 소형 픽스처로 실행된다.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from app.config import REPO_ROOT, ConfigError, Settings, rag_paths
from app.main import create_app
from app.recommender import chroma_search
from app.recommender.bm25_search import Bm25GuidelineSearch, tokenize
from app.recommender.fake_guideline import FakeGuidelineSearch
from app.recommender.guideline_types import EvidenceResolver, GuidelineSearch, GuidelineSearchError
from app.recommender.local_embeddings import get_local_embedding_spec, load_local_embedding_specs
from app.recommender.local_hybrid_search import (
    CORPUS_FILENAME,
    VERSIONS_SUBDIR,
    LocalHybridGuidelineSearch,
    index_local_guideline_sources,
    read_local_active_pointer,
)
from app.recommender.parent_child_sources import build_parent_child_corpus
from app.recommender.query_normalizer import (
    normalize_clinical_query_v056,
    verify_conditions_preserved,
)
from app.recommender.rag_sources import (
    audit_source_manifest,
    compute_file_sha256,
    extract_verified_recommendation_no,
    resolve_within_base,
)
from app.recommender.reranker import OnnxBgeReranker, RerankStatus
from app.recommender.retrieval_guard import (
    CitationStatus,
    RetrievalStatus,
    safe_search_guidelines,
    verify_evidence_refs,
)
from app.services.ports import EvidenceRef
from app.wiring import GUIDELINE_SEARCHES
from tests.contracts.guideline import GuidelineSearchContract
from tests.test_chroma_search import _seed_sample_xml_sources


class _StubLocalEmbeddingBackend:
    """테스트용 결정론적 로컬 임베딩 백엔드 (다운로드·외부 전송 없음)."""

    def __init__(
        self,
        *,
        model_key: str = "bge_m3_int8",
        dimension: int = 64,
        fail_verify: bool = False,
        fail_query: bool = False,
        return_wrong_dim: bool = False,
        return_nan: bool = False,
    ) -> None:
        self.model_key = model_key
        self.dimension = dimension
        self.fail_verify = fail_verify
        self.fail_query = fail_query
        self.return_wrong_dim = return_wrong_dim
        self.return_nan = return_nan

    def verify_available(self) -> None:
        if self.fail_verify:
            raise GuidelineSearchError("simulated missing or corrupted ONNX model")

    def _embed(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            vec = np.zeros(self.dimension, dtype=np.float32)
            for token in tokenize(text):
                idx = int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16) % self.dimension
                vec[idx] += 1.0
            if float(np.linalg.norm(vec)) == 0.0:
                vec[0] = 1.0
            vec /= np.linalg.norm(vec)
            out.append([float(v) for v in vec])
        return out

    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        if self.fail_query:
            raise GuidelineSearchError("simulated ONNX inference OOM error")
        if self.return_wrong_dim:
            return [[0.1] * (self.dimension + 4) for _ in texts]
        if self.return_nan:
            bad = [float("nan")] * self.dimension
            return [bad for _ in texts]
        return self._embed(texts)

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return self._embed(texts)


class TestLocalHybridGuidelineSearchContract(GuidelineSearchContract):
    """`LocalHybridGuidelineSearch`가 `GuidelineSearchContract`를 만족함을 검증한다."""

    @pytest.fixture
    def search(self, tmp_path: Path) -> GuidelineSearch:
        sources_dir = tmp_path / "rag_sources"
        manifest_path = tmp_path / "manifest.json"
        persist_dir = tmp_path / "local_guidelines"
        _seed_sample_xml_sources(sources_dir, manifest_path=manifest_path)

        backend = _StubLocalEmbeddingBackend(dimension=64)
        index_local_guideline_sources(
            sources_dir=sources_dir,
            persist_dir=persist_dir,
            manifest_path=manifest_path,
            embedding_backend=backend,
        )
        return LocalHybridGuidelineSearch(
            persist_dir=persist_dir,
            embedding_backend=backend,
            similarity_threshold=0.05,
            sources_dir=sources_dir,
            manifest_path=manifest_path,
        )


def test_evidence_resolver_protocol_distinguishes_fake_vs_verified_implementations(
    tmp_path: Path,
) -> None:
    assert isinstance(FakeGuidelineSearch(), EvidenceResolver) is False

    sources_dir = tmp_path / "rag_sources"
    manifest_path = tmp_path / "manifest.json"
    persist_dir = tmp_path / "local_guidelines"
    _seed_sample_xml_sources(sources_dir, manifest_path=manifest_path)
    backend = _StubLocalEmbeddingBackend(dimension=64)
    index_local_guideline_sources(
        sources_dir=sources_dir,
        persist_dir=persist_dir,
        manifest_path=manifest_path,
        embedding_backend=backend,
    )
    local_search = LocalHybridGuidelineSearch(
        persist_dir=persist_dir,
        embedding_backend=backend,
        sources_dir=sources_dir,
        manifest_path=manifest_path,
    )
    assert isinstance(local_search, EvidenceResolver) is True
    assert isinstance(Bm25GuidelineSearch(()), EvidenceResolver) is True


def test_model_manifest_has_pinned_high_precision_and_lightweight_profiles() -> None:
    specs = {spec.model_key: spec for spec in load_local_embedding_specs()}
    assert {"bge_m3_int8", "arctic_m_v20_int8"} <= set(specs)
    bge = specs["bge_m3_int8"]
    arctic = specs["arctic_m_v20_int8"]
    assert bge.dimension == 1024 and bge.external_transmission is False
    assert bge.default_similarity_threshold == pytest.approx(0.5505)
    assert arctic.dimension == 768 and arctic.external_transmission is False
    assert arctic.default_similarity_threshold == pytest.approx(0.4112)
    with pytest.raises(ValueError, match="지원하지 않는"):
        get_local_embedding_spec("unknown_model")


def test_settings_and_wiring_support_local_hybrid_without_changing_defaults(
    clean_settings_env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    defaults = Settings(_env_file=None)
    assert defaults.guideline_search == "fake"
    assert defaults.rag_local_embedding_model == "bge_m3_int8"
    assert "local_hybrid" in GUIDELINE_SEARCHES

    clean_settings_env.setenv("GUIDELINE_SEARCH", "local_hybrid")
    clean_settings_env.setenv("RAG_LOCAL_EMBEDDING_MODEL", "arctic_m_v20_int8")
    clean_settings_env.setenv("RAG_LOCAL_INDEX_DIR", "var/local_guidelines")
    cfg = Settings(_env_file=None)
    assert cfg.guideline_search == "local_hybrid"
    assert cfg.rag_local_embedding_model == "arctic_m_v20_int8"
    assert rag_paths(cfg).local_index_dir == REPO_ROOT / "var" / "local_guidelines"
    assert rag_paths(cfg).chroma_dir == REPO_ROOT / "var" / "chroma_guidelines"

    clean_settings_env.setenv("RAG_LOCAL_MIN_SCORE", "not-a-float")
    with pytest.raises(ValidationError, match="rag_local_min_score"):
        Settings(_env_file=None)

    # API key missing for chroma -> ConfigError (#21)
    clean_settings_env.delenv("RAG_LOCAL_MIN_SCORE", raising=False)
    clean_settings_env.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ConfigError, match=r"^GUIDELINE_SEARCH=chroma requires OPENAI_API_KEY$"):
        create_app(Settings(_env_file=None, guideline_search="chroma"))


async def test_local_hybrid_parent_child_search_dedup_normalization_and_evidence_compat(
    tmp_path: Path,
) -> None:
    sources_dir = tmp_path / "rag_sources"
    manifest_path = tmp_path / "manifest.json"
    persist_dir = tmp_path / "local_guidelines"
    _seed_sample_xml_sources(sources_dir, manifest_path=manifest_path)

    corpus = build_parent_child_corpus(sources_dir, manifest_path=manifest_path)
    assert corpus.parents
    assert all(len(p.text) <= 750 for p in corpus.parents)
    assert all(rec.child_text in rec.parent_text for rec in corpus.children)

    backend = _StubLocalEmbeddingBackend(dimension=64)
    idx_report = index_local_guideline_sources(
        sources_dir=sources_dir,
        persist_dir=persist_dir,
        manifest_path=manifest_path,
        embedding_backend=backend,
    )
    assert idx_report["success"] is True
    assert idx_report["skipped_unchanged"] is False

    # Re-run unchanged skips rebuild cleanly
    skip_report = index_local_guideline_sources(
        sources_dir=sources_dir,
        persist_dir=persist_dir,
        manifest_path=manifest_path,
        embedding_backend=backend,
    )
    assert skip_report["skipped_unchanged"] is True

    searcher = LocalHybridGuidelineSearch(
        persist_dir=persist_dir,
        embedding_backend=backend,
        similarity_threshold=0.05,
        sources_dir=sources_dir,
        manifest_path=manifest_path,
    )
    details = await searcher.search_with_details("고령자 영양불량 경구영양보충", limit=3)
    assert details.hits
    assert all(len(h.text) <= 800 for h in details.hits)
    assert details.normalization_version == "v0.5.6-scoped-c"

    # Active Parent-Child resolve_evidence & EvidenceRef audit pass
    audit = await verify_evidence_refs(
        [EvidenceRef(doc_id=details.hits[0].doc_id, section=details.hits[0].section)],
        searcher,
    )
    assert audit.can_display_as_official is True
    assert audit.checks[0].status is CitationStatus.VERIFIED_OFFICIAL

    # Fake mock ID still rejected
    fake_audit = await verify_evidence_refs(
        [EvidenceRef(doc_id="espen_geriatrics", section="R20")],
        searcher,
    )
    assert fake_audit.can_display_as_official is False
    assert fake_audit.checks[0].status is CitationStatus.UNVERIFIED_OR_MOCK

    # Version snapshot resolve works
    snap_hit, prov = await searcher.resolve_evidence_with_provenance(
        details.hits[0].doc_id,
        details.hits[0].section,
        version_id=searcher.active_version,
    )
    assert snap_hit is not None and prov == "active_parent_child"


async def test_local_hybrid_fail_closed_on_tamper_mismatch_and_runtime_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources_dir = tmp_path / "rag_sources"
    manifest_path = tmp_path / "manifest.json"
    persist_dir = tmp_path / "local_guidelines"
    _seed_sample_xml_sources(sources_dir, manifest_path=manifest_path)

    backend = _StubLocalEmbeddingBackend(dimension=64)
    index_local_guideline_sources(
        sources_dir=sources_dir,
        persist_dir=persist_dir,
        manifest_path=manifest_path,
        embedding_backend=backend,
    )

    # 1) Missing index at wiring startup -> ConfigError (fail-closed)
    monkeypatch.setenv("RAG_LOCAL_INDEX_DIR", str(tmp_path / "nonexistent_local_idx"))
    with pytest.raises(ConfigError, match="GUIDELINE_SEARCH=local_hybrid 초기화 실패"):
        create_app(Settings(_env_file=None, guideline_search="local_hybrid"))

    # 2) Model key mismatch -> GuidelineSearchError
    wrong_model = _StubLocalEmbeddingBackend(model_key="arctic_m_v20_int8", dimension=64)
    with pytest.raises(GuidelineSearchError, match="모델 불일치"):
        LocalHybridGuidelineSearch(persist_dir=persist_dir, embedding_backend=wrong_model)

    # 3) Dimension mismatch -> GuidelineSearchError
    wrong_dim = _StubLocalEmbeddingBackend(model_key="bge_m3_int8", dimension=128)
    with pytest.raises(GuidelineSearchError, match="차원 불일치"):
        LocalHybridGuidelineSearch(persist_dir=persist_dir, embedding_backend=wrong_dim)

    # 4) Runtime inference failure -> GuidelineSearchError -> SEARCH_ERROR (never silent!)
    failing_searcher = LocalHybridGuidelineSearch(
        persist_dir=persist_dir,
        embedding_backend=_StubLocalEmbeddingBackend(dimension=64, fail_query=True),
    )
    safe_err = await safe_search_guidelines(failing_searcher, "노인 식사 강화", limit=3)
    assert safe_err.status is RetrievalStatus.SEARCH_ERROR
    assert safe_err.hits == ()
    assert safe_err.requires_clinical_review is True

    # 5) Corrupted vector file SHA-256 -> GuidelineSearchError
    pointer = read_local_active_pointer(persist_dir)
    assert pointer is not None
    vdir = persist_dir / VERSIONS_SUBDIR / pointer["active_version"]
    vec_path = vdir / "child_vectors.npz"
    vec_orig = vec_path.read_bytes()
    vec_path.write_bytes(vec_orig + b"tamper")
    with pytest.raises(GuidelineSearchError, match="SHA-256"):
        LocalHybridGuidelineSearch(persist_dir=persist_dir, embedding_backend=backend)
    vec_path.write_bytes(vec_orig)

    # 6) NaN/corrupt corpus detected -> GuidelineSearchError
    corpus_path = vdir / CORPUS_FILENAME
    corpus_path.write_text("{corrupted json", encoding="utf-8")
    with pytest.raises(GuidelineSearchError, match="코퍼스 파일 손상"):
        LocalHybridGuidelineSearch(persist_dir=persist_dir, embedding_backend=backend)


def test_known_issue_23_trailing_rec_no_is_rejected_while_leading_accepted() -> None:
    trailing = ("unrelated preceding sentence " * 15) + "\nRecommendation 34\nStart EN."
    leading = "Recommendation 20: Oral nutritional supplements are recommended for older adults."
    competing = "Recommendation 20: Use ONS.\n" + ("context " * 12) + "\nRecommendation 21: Next."

    assert extract_verified_recommendation_no(trailing) is None
    assert extract_verified_recommendation_no(leading) == "R20"
    assert extract_verified_recommendation_no(competing) is None


def test_known_issue_24_path_traversal_xml_entity_ml_unit_and_openai_redaction(
    tmp_path: Path,
) -> None:
    # 1) Path traversal blocked
    with pytest.raises(ValueError, match="경로 탈출"):
        resolve_within_base(tmp_path, "../../etc/passwd")
    with pytest.raises(ValueError, match="절대 경로"):
        resolve_within_base(tmp_path, "/etc/passwd")

    # 2) XML <!ENTITY blocked while <!DOCTYPE allowed
    sources = tmp_path / "src"
    (sources / "glim-2025").mkdir(parents=True)
    xml_bad = sources / "glim-2025" / "bad.xml"
    xml_bad.write_text(
        '<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "y">]><article><body>'
        + ("z" * 100)
        + "</body></article>",
        encoding="utf-8",
    )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "manifest_version": "1.0",
                "artifacts": [
                    {
                        "artifact_id": "glim_bad",
                        "doc_id": "glim_2025",
                        "document_title": "Bad",
                        "publisher": "GLIM",
                        "published_year_or_edition": "2025",
                        "relative_path": "glim-2025/bad.xml",
                        "format": "xml",
                        "source_url": "https://example.org",
                        "language": "en",
                        "expected_sha256": compute_file_sha256(xml_bad),
                        "review_status": "approved",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    audit = audit_source_manifest(sources, manifest_path=manifest)
    assert audit["artifacts"][0]["status"] == "invalid_format"

    # 3) BM25 tokenize preserves standalone mL unit (#24)
    tokens = tokenize("하루 수분 섭취량은 1500 mL 또는 30 mL/kg 권고된다")
    assert "ml" in tokens

    # 4) OpenAI exception sanitizer omits secret strings (#24)
    class _SecretError(RuntimeError):
        status_code = 401

    class _FakeEmbeddingsClient:
        class _Embeddings:
            def create(self, **_: Any) -> Any:
                raise _SecretError("Incorrect API key provided: sk-secret-do-not-leak-12345")

        embeddings = _Embeddings()

    backend = chroma_search.OpenAIEmbeddingBackend.__new__(chroma_search.OpenAIEmbeddingBackend)
    backend._client = _FakeEmbeddingsClient()
    backend.model = "text-embedding-3-large"
    backend.usage = chroma_search.EmbeddingUsageTracker()
    with pytest.raises(GuidelineSearchError) as excinfo:
        backend.embed_texts(["protein"])
    assert "sk-secret-do-not-leak" not in str(excinfo.value)
    assert "status_code=401" in str(excinfo.value)


async def test_known_issue_31_reranker_sha256_verification_failure_caching_and_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources_dir = tmp_path / "rag_sources"
    manifest_path = tmp_path / "manifest.json"
    _seed_sample_xml_sources(sources_dir, manifest_path=manifest_path)

    model_dir = tmp_path / "rerank_model"
    model_dir.mkdir()
    onnx_file = model_dir / "model_int8.onnx"
    tok_file = model_dir / "tokenizer.json"
    onnx_file.write_bytes(b"fake-onnx-weights")
    tok_file.write_bytes(b'{"version": "1.0"}')

    reranker = OnnxBgeReranker(
        model_dir=model_dir,
        expected_onnx_sha256=compute_file_sha256(onnx_file),
        expected_tokenizer_sha256=compute_file_sha256(tok_file),
    )
    assert reranker.verify_files() == (onnx_file, tok_file)

    # Tampered hash -> fail verify and cache failure so load_attempts stays 1 across 2 calls
    bad_reranker = OnnxBgeReranker(
        model_dir=model_dir,
        expected_onnx_sha256="0" * 64,
        expected_tokenizer_sha256=compute_file_sha256(tok_file),
    )
    chunks, _ = __import__(
        "app.recommender.rag_sources", fromlist=["load_guideline_chunks"]
    ).load_guideline_chunks(sources_dir, manifest_path=manifest_path)
    hits = [
        __import__("app.recommender.guideline_types", fromlist=["GuidelineHit"]).GuidelineHit(
            c.doc_id, c.section, c.text, c.source_url
        )
        for c in chunks[:2]
    ]
    res1 = await bad_reranker.rerank("protein", hits, limit=2)
    res2 = await bad_reranker.rerank("protein", hits, limit=2)
    assert res1.status is RerankStatus.RERANK_UNAVAILABLE
    assert res2.status is RerankStatus.RERANK_UNAVAILABLE
    assert bad_reranker.load_attempts == 1

    # Wiring hybrid_rerank fail-closed when model files are missing (#31)
    monkeypatch.setenv("RAG_SOURCES_DIR", str(sources_dir))
    monkeypatch.setenv("RAG_MANIFEST_PATH", str(manifest_path))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("RAG_RERANK_MODEL_DIR", str(tmp_path / "missing_reranker_dir"))
    with pytest.raises(ConfigError, match="GUIDELINE_SEARCH=hybrid_rerank 모델 검증 실패"):
        create_app(Settings(_env_file=None, guideline_search="hybrid_rerank"))


def test_query_normalization_v056_preserves_units_negations_and_scoping() -> None:
    ns09a = normalize_clinical_query_v056("고령자 만성콩팥병 영양 평가 개별 목표 주의사항")
    assert verify_conditions_preserved(ns09a)
    assert "screening" not in ns09a.group_c_query

    cal06 = normalize_clinical_query_v056(
        "oral nutritional supplement and multidisciplinary team for malnutrition"
    )
    assert "영양보충제" in cal06.group_c_query
    assert "다학제" in cal06.group_c_query
    assert "영양관리팀" in cal06.group_c_query

    cond = normalize_clinical_query_v056("체중 1 kg당 30 kcal/kg 이상, 과도한 제한식 지양")
    assert verify_conditions_preserved(cond)


def test_codex_hardening_blank_settings_delayed_xxe_and_corpus_sha_recompute(
    clean_settings_env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 1) Blank optional RAG env strings normalize to None without ValidationError or anchoring ""
    clean_settings_env.setenv("RAG_LOCAL_MODELS_DIR", "")
    clean_settings_env.setenv("RAG_LOCAL_MIN_SCORE", "")
    clean_settings_env.setenv("RAG_LOCAL_INDEX_DIR", "  ")
    clean_settings_env.setenv("RAG_SOURCES_DIR", "")
    clean_settings_env.setenv("RAG_MIN_RELEVANCE_SCORE", " ")
    cfg = Settings(_env_file=None)
    assert cfg.rag_local_models_dir is None
    assert cfg.rag_local_min_score is None
    assert cfg.rag_local_index_dir is None
    assert (
        cfg.rag_sources_dir == Settings(_env_file=None).rag_sources_dir
        or cfg.rag_sources_dir.exists()
    )
    assert cfg.rag_min_relevance_score == pytest.approx(0.5)

    # 1b) #23 cross-reference & multi-pattern ambiguity rejection
    assert extract_verified_recommendation_no("See Recommendation 20 for details.") is None
    assert (
        extract_verified_recommendation_no(
            "Recommendation 20: Protein.\n" + ("context " * 10) + "\nR21: Follow-up assessment."
        )
        is None
    )

    # 2) Delayed <!ENTITY beyond 4 KiB in XML is still rejected (#24)
    sources = tmp_path / "src_xxe"
    (sources / "glim-2025").mkdir(parents=True)
    xml_delayed = sources / "glim-2025" / "delayed.xml"
    xml_delayed.write_text(
        '<?xml version="1.0"?><article><!-- '
        + ("a" * 5000)
        + ' --><!DOCTYPE a [<!ENTITY x "y">]><body>'
        + ("z" * 100)
        + "</body></article>",
        encoding="utf-8",
    )
    manifest = tmp_path / "manifest_xxe.json"
    manifest.write_text(
        json.dumps(
            {
                "manifest_version": "1.0",
                "artifacts": [
                    {
                        "artifact_id": "glim_delayed",
                        "doc_id": "glim_2025",
                        "document_title": "Delayed",
                        "publisher": "GLIM",
                        "published_year_or_edition": "2025",
                        "relative_path": "glim-2025/delayed.xml",
                        "format": "xml",
                        "source_url": "https://example.org",
                        "language": "en",
                        "expected_sha256": compute_file_sha256(xml_delayed),
                        "review_status": "approved",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    audit = audit_source_manifest(sources, manifest_path=manifest)
    assert audit["artifacts"][0]["status"] == "invalid_format"

    # 3) Canonical corpus_sha256 recompute rejects tampered text even if stored strings still match
    sources_ok = tmp_path / "src_ok"
    manifest_ok = tmp_path / "manifest_ok.json"
    persist_ok = tmp_path / "idx_ok"
    _seed_sample_xml_sources(sources_ok, manifest_path=manifest_ok)
    backend = _StubLocalEmbeddingBackend(dimension=64)
    index_local_guideline_sources(
        sources_dir=sources_ok,
        persist_dir=persist_ok,
        manifest_path=manifest_ok,
        embedding_backend=backend,
    )
    pointer = read_local_active_pointer(persist_ok)
    assert pointer is not None
    corpus_path = persist_ok / VERSIONS_SUBDIR / pointer["active_version"] / CORPUS_FILENAME
    corpus_obj = json.loads(corpus_path.read_text(encoding="utf-8"))
    corpus_obj["parents"][0]["text"] = "TAMPERED PARENT EVIDENCE"
    corpus_obj["children"][0]["parent_text"] = "TAMPERED PARENT EVIDENCE"
    corpus_path.write_text(json.dumps(corpus_obj, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(GuidelineSearchError, match="정본 불일치"):
        LocalHybridGuidelineSearch(persist_dir=persist_ok, embedding_backend=backend)

    # Even when child_text is also modified consistently to stay inside parent_text,
    # recomputing corpus_sha256 from loaded texts catches the tamper.
    for child_row in corpus_obj["children"]:
        if (
            child_row["doc_id"] == corpus_obj["parents"][0]["doc_id"]
            and child_row["section"] == corpus_obj["parents"][0]["section"]
        ):
            child_row["parent_text"] = "TAMPERED PARENT EVIDENCE"
            child_row["child_text"] = "TAMPERED PARENT"
    corpus_path.write_text(json.dumps(corpus_obj, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(GuidelineSearchError, match="재계산 corpus_sha256"):
        LocalHybridGuidelineSearch(persist_dir=persist_ok, embedding_backend=backend)

    # 4) active_pointer tampering mismatched against index_meta is rejected
    persist_ptr = tmp_path / "idx_ptr"
    index_local_guideline_sources(
        sources_dir=sources_ok,
        persist_dir=persist_ptr,
        manifest_path=manifest_ok,
        embedding_backend=backend,
    )
    ptr_file = persist_ptr / "active_pointer.json"
    ptr_obj = json.loads(ptr_file.read_text(encoding="utf-8"))
    ptr_obj["vectors_sha256"] = "0" * 64
    ptr_file.write_text(json.dumps(ptr_obj, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(GuidelineSearchError, match="active_pointer"):
        LocalHybridGuidelineSearch(persist_dir=persist_ptr, embedding_backend=backend)
