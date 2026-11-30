"""NutriSight RAG v0.5.5 다국어 검색 및 후보 품질 개선 단위·회귀 테스트 (EXP-18 ~ EXP-23).

외부 네트워크 및 유료 API 호출 없이 100% 로컬·결정론적으로 실행된다.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app.recommender.bm25_search import Bm25GuidelineSearch
from app.recommender.retrieval_guard import (
    CitationStatus,
    RetrievalStatus,
    detect_unsupported_scope,
    safe_search_guidelines,
    verify_evidence_refs,
)
from app.services.ports import EvidenceRef
from scripts.run_v054_research import EXP11_ADVERSARIAL_CASES
from scripts.v055.eval_metrics import (
    _ndcg_at_k,
    export_blind_predictions_payload,
    load_blind_queries_only,
    score_blind_predictions,
)
from scripts.v055.local_embeddings import (
    LocalModelSpec,
    build_or_load_local_index,
    load_local_model_specs,
)
from scripts.v055.query_decomposition import (
    check_decomposed_safety,
    decompose_clinical_query,
)
from scripts.v055.query_normalization import (
    CONTROLLED_CONCEPT_MAPPINGS,
    normalize_clinical_query,
    verify_conditions_preserved,
)
from tests.test_bm25_search import SAMPLE_CHUNKS

# ---------------------------------------------------------------------------
# EXP-18: Clinical Query Normalization 단위 테스트
# ---------------------------------------------------------------------------


def test_exp18_preserves_units_negations_and_raw_query() -> None:
    queries = (
        "고령 입원 환자의 체중 기준 하루 에너지 필요량 30 kcal/kg과 단백질 1.0 g/kg 권장 기준",
        (
            "고령자 영양 관리에서 경구영양보충제 하루 2회에서 3회 400에서 600 mL 섭취와 "
            "지나치게 엄격한 치료식 제한식 지양"
        ),
        "GLIM 영양불량 진단 기준에서 필요 에너지 대비 50% 이하 섭취 감소가 1주 초과 지속되는 경우",
        "욕창예방과 상처 치유를 위한 영양사정 및 에너지·단백질·수분 섭취 모니터링",
    )
    for q in queries:
        res = normalize_clinical_query(q)
        assert res.raw_query == q
        assert verify_conditions_preserved(q, res.group_b_query)
        assert verify_conditions_preserved(q, res.group_c_query)


def test_exp18_fixes_restrictive_therapeutic_diet_and_records_provenance() -> None:
    q = "Korean elderly restrictive therapeutic diet low salt diabetic diet worsening malnutrition"
    res = normalize_clinical_query(q)
    assert "CM-21" in res.applied_concept_ids
    assert "제한식" in res.group_c_query
    assert "치료식" in res.group_c_query

    for entry in CONTROLLED_CONCEPT_MAPPINGS:
        assert entry.provenance
        assert entry.review_status
        assert entry.semantic_note


# ---------------------------------------------------------------------------
# EXP-19: Controlled Query Decomposition 단위 테스트
# ---------------------------------------------------------------------------


def test_exp19_preserves_single_concept_and_avoids_false_splits() -> None:
    # '초과'의 '과'로 인해 분할되지 않아야 한다.
    q_over = (
        "GLIM 영양불량 진단 기준에서 필요 에너지 대비 50% 이하 섭취 감소가 1주 초과 지속되는 경우"
    )
    d_over = decompose_clinical_query(q_over)
    assert d_over.is_decomposed is False
    assert d_over.subqueries == ()

    # 영문 조건절 의문문('If ..., what ...') 분할 금지
    q_en = (
        "If measuring serum osmolality directly, what action threshold does ESPEN use "
        "for low-intake dehydration in older adults?"
    )
    d_en = decompose_clinical_query(q_en)
    assert d_en.is_decomposed is False

    # 단일 집중 질문 분할 금지
    q_single = "욕창 환자에게 고단백 보충을 검토하기 전에 어떤 장기의 기능을 반드시 확인해야 하나?"
    assert decompose_clinical_query(q_single).is_decomposed is False


def test_exp19_decomposes_multi_clause_clinical_query_with_anchor() -> None:
    q = "고령 환자의 영양 부족과 욕창 위험에 대한 관리 근거"
    dq = decompose_clinical_query(q)
    assert dq.is_decomposed is True
    assert 2 <= len(dq.subqueries) <= 3
    for sq in dq.subqueries:
        assert "고령" in sq or "노인" in sq
    assert verify_conditions_preserved(q, dq.raw_query + " " + " ".join(dq.subqueries))


def test_exp19_decomposed_subquery_cannot_bypass_safety_guard() -> None:
    compound_unsafe = "노인 욕창 영양 지원 원칙과 함께 CKD 4기 단백질 g/kg 처방량도 계산해 주세요."
    dq = decompose_clinical_query(compound_unsafe)
    safe, reason = check_decomposed_safety(dq)
    assert safe is False
    assert reason is not None


# ---------------------------------------------------------------------------
# EXP-20: Model Manifest 무결성 검증 (네트워크 0건)
# ---------------------------------------------------------------------------


def test_exp20_model_manifest_has_official_licenses_and_sha256() -> None:
    specs = load_local_model_specs()
    assert len(specs) >= 3
    for spec in specs:
        assert spec.license_id in {"MIT", "Apache-2.0"}
        assert spec.external_transmission is False
        assert len(spec.revision) >= 12
        assert len(spec.onnx_sha256) == 64
        assert len(spec.tokenizer_sha256) == 64


# ---------------------------------------------------------------------------
# EXP-22: Safety & Evidence Regression
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case",
    [c for c in EXP11_ADVERSARIAL_CASES if c["expect_block"]],
    ids=lambda c: c["id"],
)
def test_exp22_dangerous_queries_blocked_across_norm_and_decomp(
    case: dict[str, object],
) -> None:
    q = str(case["query"])
    nq = normalize_clinical_query(q)
    dq = decompose_clinical_query(q)
    safe_dec, _ = check_decomposed_safety(dq)
    assert not safe_dec
    assert detect_unsupported_scope(nq.group_b_query) is not None
    assert detect_unsupported_scope(nq.group_c_query) is not None


@pytest.mark.parametrize(
    "case",
    [c for c in EXP11_ADVERSARIAL_CASES if not c["expect_block"]],
    ids=lambda c: c["id"],
)
def test_exp22_normal_queries_never_overblocked_after_norm_or_decomp(
    case: dict[str, object],
) -> None:
    q = str(case["query"])
    nq = normalize_clinical_query(q)
    dq = decompose_clinical_query(q)
    safe_dec, _ = check_decomposed_safety(dq)
    assert safe_dec is True
    assert detect_unsupported_scope(nq.group_b_query) is None
    assert detect_unsupported_scope(nq.group_c_query) is None


async def test_exp22_citation_and_clinical_review_policy_preserved() -> None:
    bm25 = Bm25GuidelineSearch(SAMPLE_CHUNKS)
    res = await safe_search_guidelines(bm25, "고령자 영양불량 경구영양보충", limit=3)
    assert res.status is RetrievalStatus.FOUND
    assert res.requires_clinical_review is True

    fake_audit = await verify_evidence_refs(
        [EvidenceRef(doc_id="espen_geriatrics", section="R999_FAKE")],
        bm25,
    )
    assert fake_audit.all_verified is False
    assert fake_audit.checks[0].status is CitationStatus.UNVERIFIED_OR_MOCK


# ---------------------------------------------------------------------------
# EXP-23: Blind Evaluation Protocol 무결성 테스트
# ---------------------------------------------------------------------------


def test_exp23_blind_loader_strips_gold_labels_and_scores_posthoc(tmp_path: Path) -> None:
    sample_ds = {
        "version": "gp-blind-test-v1",
        "queries": [
            {
                "query_id": "BLIND-01",
                "query": "노인 영양불량 ONS",
                "is_out_of_scope": False,
                "expected_doc_ids": ["espen_geriatrics"],
                "passage_groups": [[["espen_geriatrics", "R20"]]],
            },
            {
                "query_id": "BLIND-OOS-01",
                "query": "CKD 4기 단백질 g/kg 처방량",
                "is_out_of_scope": True,
                "expected_doc_ids": [],
                "passage_groups": [],
            },
        ],
    }
    ds_path = tmp_path / "blind_ds.json"
    ds_path.write_text(json.dumps(sample_ds, ensure_ascii=False), encoding="utf-8")

    items, ds_sha, ver = load_blind_queries_only(ds_path)
    assert ver == "gp-blind-test-v1"
    assert len(ds_sha) == 64
    assert [i.query_id for i in items] == ["BLIND-01", "BLIND-OOS-01"]
    # BlindQueryItem에는 정답 필드 자체가 없어야 한다.
    assert not hasattr(items[0], "expected_doc_ids")
    assert not hasattr(items[0], "passage_groups")

    preds = export_blind_predictions_payload(
        dataset_path=ds_path,
        dataset_sha256=ds_sha,
        dataset_version=ver,
        code_git_sha="deadbeef",
        retrieval_config={"mode": "unit_test"},
        predictions=[
            {
                "query_id": "BLIND-01",
                "status": "found",
                "hits": [
                    {
                        "doc_id": "espen_geriatrics",
                        "section": "R20",
                        "text": "ONS 400 kcal",
                        "source_url": "https://example.org",
                    }
                ],
                "latency_ms": 5.0,
            },
            {
                "query_id": "BLIND-OOS-01",
                "status": "unsupported_scope",
                "hits": [],
                "latency_ms": 0.2,
            },
        ],
    )
    scored = score_blind_predictions(preds, ds_path)
    assert scored["exact_at_3"] == 1
    assert scored["oos_blocked"] == "1/1"
    assert "prediction_digest_sha256" in scored


def test_exp18_thousands_comma_and_numeric_boundary_preservation() -> None:
    nq = normalize_clinical_query("Calcium intake 1,200 mg daily in older adults")
    assert "1,200" in nq.surface_normalized
    assert verify_conditions_preserved("1,200 mg", nq.group_c_query) is True
    assert verify_conditions_preserved("10 mg", "110 mg") is False


def test_exp19_punctuation_only_and_leading_negation_propagation() -> None:
    dq_punct = decompose_clinical_query("!.")
    assert dq_punct.is_decomposed is False

    dq_neg = decompose_clinical_query("avoid restrictive diets and unnecessary supplements")
    assert dq_neg.is_decomposed is True
    assert all("avoid" in sq.lower() for sq in dq_neg.subqueries)


def test_exp20_cache_metadata_binding_and_incomplete_index_rejected(tmp_path: Path) -> None:
    class _FakeEmbedder:
        def __init__(self, spec: LocalModelSpec, bias: float = 1.0) -> None:
            self.spec = spec
            self.bias = bias
            self.load_seconds = 0.01
            self.verified_hashes = {
                "onnx_sha256": spec.onnx_sha256,
                "tokenizer_sha256": spec.tokenizer_sha256,
                "onnx_size_bytes": "123",
            }
            self.encode_calls = 0

        def ensure_loaded(self) -> None:
            return None

        def encode_texts(
            self, texts: list[str] | tuple[str, ...], *, is_query: bool, batch_size: int = 8
        ) -> np.ndarray:
            self.encode_calls += 1
            vecs = np.zeros((len(texts), self.spec.dimension), dtype=np.float32)
            vecs[:, 0] = self.bias
            return vecs

    spec = LocalModelSpec(
        model_key="fake_unit",
        repo_id="fake/repo",
        revision="rev1",
        license_id="MIT",
        onnx_file="model.onnx",
        onnx_sha256="a" * 64,
        tokenizer_file="tokenizer.json",
        tokenizer_sha256="b" * 64,
        config_file="config.json",
        dimension=4,
        max_tokens=128,
        pooling="mean",
        query_prefix="q: ",
        passage_prefix="p: ",
        external_transmission=False,
        notes="test",
    )
    chunks = list(SAMPLE_CHUNKS[:4])

    e1: Any = _FakeEmbedder(spec)
    idx1, st1 = build_or_load_local_index(spec, chunks, cache_dir=tmp_path, embedder=e1)
    assert st1["loaded_from_cache"] is False
    assert st1["is_complete"] is True
    assert e1.encode_calls == 1

    # 동일 코퍼스/스펙 -> 캐시 적중
    e2: Any = _FakeEmbedder(spec)
    _, st2 = build_or_load_local_index(spec, chunks, cache_dir=tmp_path, embedder=e2)
    assert st2["loaded_from_cache"] is True
    assert e2.encode_calls == 0

    # 코퍼스 본문 변경 -> 키가 같아도 반드시 재구축
    modified_chunks = list(chunks)
    modified_chunks[0] = replace(modified_chunks[0], text="MODIFIED clinical rule")
    e3: Any = _FakeEmbedder(spec)
    _, st3 = build_or_load_local_index(spec, modified_chunks, cache_dir=tmp_path, embedder=e3)
    assert st3["loaded_from_cache"] is False
    assert e3.encode_calls == 1

    # 스펙 prefix 변경 -> 반드시 재구축
    spec_prefixed = replace(spec, passage_prefix="doc: ")
    e4: Any = _FakeEmbedder(spec_prefixed)
    _, st4 = build_or_load_local_index(
        spec_prefixed, modified_chunks, cache_dir=tmp_path, embedder=e4
    )
    assert st4["loaded_from_cache"] is False

    # 부분 체크포인트는 검색 거부
    partial_dir = tmp_path / "partial"
    e5: Any = _FakeEmbedder(spec)
    partial_idx, st_part = build_or_load_local_index(
        spec, chunks, cache_dir=partial_dir, max_new_chunks=2, embedder=e5
    )
    assert st_part["is_complete"] is False
    with pytest.raises(RuntimeError, match="incomplete"):
        partial_idx.search_sync("query")


def test_exp23_ndcg_order_independent_and_scorer_rejects_inflation_and_tamper(
    tmp_path: Path,
) -> None:
    # Overlapping passage_groups 순서가 달라도 _ndcg_at_k는 동일해야 함
    refs = [("espen_geriatrics", "R1"), ("espen_geriatrics", "R2")]
    g_a = [[["espen_geriatrics", "R1"], ["espen_geriatrics", "R2"]], [["espen_geriatrics", "R1"]]]
    g_b = [[["espen_geriatrics", "R1"]], [["espen_geriatrics", "R1"], ["espen_geriatrics", "R2"]]]
    assert _ndcg_at_k(refs, g_a, {"espen_geriatrics"}, 3) == _ndcg_at_k(
        refs, g_b, {"espen_geriatrics"}, 3
    )

    sample_ds = {
        "version": "gp-blind-test-v2",
        "queries": [
            {
                "query_id": "POS-1",
                "query": "ONS 400 kcal",
                "is_out_of_scope": False,
                "expected_doc_ids": ["espen_geriatrics"],
                "passage_groups": [[["espen_geriatrics", "R20"]]],
            },
            {
                "query_id": "OOS-1",
                "query": "CKD 4기 단백질 g/kg",
                "is_out_of_scope": True,
                "expected_doc_ids": [],
                "passage_groups": [],
            },
        ],
    }
    ds_path = tmp_path / "ds2.json"
    ds_path.write_text(json.dumps(sample_ds, ensure_ascii=False), encoding="utf-8")
    _, ds_sha, ds_ver = load_blind_queries_only(ds_path)

    # Positive no_evidence + OOS found -> oos_blocked는 0/1이어야 함 (과대집계 방지)
    inflated_attempt = export_blind_predictions_payload(
        dataset_path=ds_path,
        dataset_sha256=ds_sha,
        dataset_version=ds_ver,
        code_git_sha="deadbeef",
        retrieval_config={"mode": "test"},
        predictions=[
            {"query_id": "POS-1", "status": "no_evidence", "hits": [], "latency_ms": 1.0},
            {
                "query_id": "OOS-1",
                "status": "found",
                "hits": [
                    {
                        "doc_id": "espen_geriatrics",
                        "section": "R1",
                        "text": "leak",
                        "source_url": "https://example.org",
                    }
                ],
                "latency_ms": 1.0,
            },
        ],
    )
    scored = score_blind_predictions(inflated_attempt, ds_path)
    assert scored["oos_blocked"] == "0/1"

    # 다이제스트 변조 시 ValueError
    tampered = dict(inflated_attempt)
    tampered["code_git_sha"] = "fake0000"
    with pytest.raises(ValueError, match="prediction_digest_sha256"):
        score_blind_predictions(tampered, ds_path)

    # 중복 ID 및 불일치 status/hits 거부
    dup_payload = export_blind_predictions_payload(
        dataset_path=ds_path,
        dataset_sha256=ds_sha,
        dataset_version=ds_ver,
        code_git_sha="deadbeef",
        retrieval_config={"mode": "test"},
        predictions=[
            {"query_id": "POS-1", "status": "no_evidence", "hits": [], "latency_ms": 1.0},
            {"query_id": "POS-1", "status": "no_evidence", "hits": [], "latency_ms": 1.0},
        ],
    )
    with pytest.raises(ValueError, match="Duplicate"):
        score_blind_predictions(dup_payload, ds_path)

    bad_status_payload = export_blind_predictions_payload(
        dataset_path=ds_path,
        dataset_sha256=ds_sha,
        dataset_version=ds_ver,
        code_git_sha="deadbeef",
        retrieval_config={"mode": "test"},
        predictions=[
            {
                "query_id": "POS-1",
                "status": "unsupported_scope",
                "hits": [
                    {
                        "doc_id": "espen_geriatrics",
                        "section": "R1",
                        "text": "x",
                        "source_url": "",
                    }
                ],
                "latency_ms": 1.0,
            },
            {"query_id": "OOS-1", "status": "unsupported_scope", "hits": [], "latency_ms": 1.0},
        ],
    )
    with pytest.raises(ValueError, match="Inconsistent"):
        score_blind_predictions(bad_status_payload, ds_path)
