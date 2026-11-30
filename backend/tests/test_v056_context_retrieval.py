"""NutriSight RAG v0.5.6 — Local Context-Aware Retrieval 단위·회귀 테스트.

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
from app.recommender.guideline_types import GuidelineHit
from app.recommender.retrieval_guard import (
    CitationStatus,
    RetrievalStatus,
    detect_unsupported_scope,
    safe_search_guidelines,
    verify_evidence_refs,
)
from app.services.ports import EvidenceRef
from scripts.run_v054_research import EXP11_ADVERSARIAL_CASES
from scripts.v055.local_embeddings import (
    LocalModelSpec,
    build_or_load_local_index,
    load_local_model_specs,
)
from scripts.v055.query_decomposition import check_decomposed_safety, decompose_clinical_query
from scripts.v056.chunking_pipeline import (
    SourceExtractionUnit,
    audit_parent_restoration,
    build_chunks_from_units,
    build_parent_child_corpus,
    restore_dedup_parents,
)
from scripts.v056.eval_contract import (
    build_unified_contracts,
    canonical_location,
    evaluate_with_contract,
)
from scripts.v056.frozen_eval import build_frozen_candidate_manifest
from scripts.v056.query_normalization_v056 import (
    NORMALIZATION_VERSION,
    V056_CONCEPT_MAPPINGS,
    normalize_clinical_query_v056,
    v056_rules_digest,
    verify_conditions_preserved,
)


def _sample_units() -> list[SourceExtractionUnit]:
    long_body = (
        "Recommendation 34: In older adults with malnutrition, oral nutritional supplements (ONS) "
        "should provide at least 400 kcal/day and 30 g/day of protein in addition to meals. "
        "Avoid overly restrictive therapeutic diets because they worsen unintended weight loss. "
        "Multidisciplinary nutritional support teams should reassess intake every 2 weeks when "
        "intake falls below 50% of energy requirements. "
        "고령자 욕창 예방을 위해 고단백 경구영양보충제 하루 2회(400 kcal 이상) 보충을 권장하며 "
        "지나치게 엄격한 제한식은 지양한다. "
    ) * 3
    table_body = (
        "Table 5 Reduced food intake criterion: <= 50% of energy requirements for > 1 week "
        "or any reduction for > 2 weeks. Footnote: Does not replace clinical judgment."
    )
    return [
        SourceExtractionUnit(
            artifact_id="art_espen",
            doc_id="espen_geriatrics",
            document_title="ESPEN Geriatrics",
            publisher="ESPEN",
            published_year_or_edition="2022",
            actual_source_file="espen.pdf",
            source_format="pdf",
            language="en",
            source_url="https://example.org/espen",
            file_sha256="a" * 64,
            review_status="approved",
            unit_kind="pdf_page",
            locator_prefix="p.12",
            title="",
            body=long_body,
        ),
        SourceExtractionUnit(
            artifact_id="art_glim",
            doc_id="glim_2025",
            document_title="GLIM 2025",
            publisher="ESPEN/GLIM",
            published_year_or_edition="2025",
            actual_source_file="glim.xml",
            source_format="xml",
            language="en",
            source_url="https://example.org/glim",
            file_sha256="b" * 64,
            review_status="approved",
            unit_kind="xml_table",
            locator_prefix="table:tbl5",
            title="Table 5 Reduced food intake",
            body=table_body,
        ),
    ]


# ---------------------------------------------------------------------------
# 1. Parent-Child Chunking, Deduplication & Restoration Integrity
# ---------------------------------------------------------------------------


def test_parent_child_dedup_and_restoration_integrity() -> None:
    units = _sample_units()
    corpus = build_parent_child_corpus(
        units, parent_size=750, parent_overlap=150, child_size=300, child_overlap=60
    )
    audit = audit_parent_restoration(corpus, units)
    assert audit["parent_over_800"] == 0
    assert audit["max_parent_chars"] <= 750
    assert audit["child_count"] >= audit["parent_count"]
    assert audit["unit_numeric_loss_count"] == 0
    assert audit["negation_loss_count"] == 0
    assert audit["table_title_loss_count"] == 0
    assert audit["footnote_loss_count"] == 0
    assert audit["all_preserved"] is True

    # Multiple children pointing to same parent should deduplicate cleanly
    parent0_children = [
        c
        for c in corpus.child_as_chunks
        if "::ch" in c.section and c.section.split("::ch")[0] == corpus.parents[0].section
    ]
    assert len(parent0_children) >= 2
    child_hits = [
        (
            GuidelineHit(
                doc_id=parent0_children[0].doc_id,
                section=parent0_children[0].section,
                text=parent0_children[0].text,
                source_url=parent0_children[0].source_url,
            ),
            0.91,
        ),
        (
            GuidelineHit(
                doc_id=parent0_children[1].doc_id,
                section=parent0_children[1].section,
                text=parent0_children[1].text,
                source_url=parent0_children[1].source_url,
            ),
            0.85,
        ),
        (
            GuidelineHit(
                doc_id=corpus.child_as_chunks[-1].doc_id,
                section=corpus.child_as_chunks[-1].section,
                text=corpus.child_as_chunks[-1].text,
                source_url=corpus.child_as_chunks[-1].source_url,
            ),
            0.70,
        ),
    ]
    restored, dropped = restore_dedup_parents(child_hits, corpus, limit=5)
    assert dropped >= 1
    assert restored[0][0].section == corpus.parents[0].section
    assert restored[0][1] == pytest.approx(0.91)
    assert all(len(h.text) <= 800 for h, _ in restored)


# ---------------------------------------------------------------------------
# 2. Unified Span + Location Evaluation Contract
# ---------------------------------------------------------------------------


def test_unified_contract_invariant_across_chunk_sizes() -> None:
    units = _sample_units()
    v22 = build_chunks_from_units(units, chunk_size=900, chunk_overlap=180)
    p750 = build_chunks_from_units(units, chunk_size=750, chunk_overlap=150)

    espen_v22 = next(c for c in v22 if c.doc_id == "espen_geriatrics")
    glim_v22 = next(c for c in v22 if c.doc_id == "glim_2025")

    assert canonical_location("glim_2025", "table:tbl5") == "xml:tbl:tbl5"
    assert canonical_location("espen_geriatrics", "p.12#c2") == "p.12"

    pos_qs: list[dict[str, Any]] = [
        {
            "query_id": "Q-UNIT-1",
            "query": "older adults oral nutritional supplements 400 kcal",
            "category": "general",
            "expected_doc_ids": ["espen_geriatrics"],
            "gold_keywords": ["400 kcal/day", "30 g/day"],
            "passage_groups": [[["espen_geriatrics", espen_v22.section]]],
        },
        {
            "query_id": "Q-UNIT-2",
            "query": "GLIM 50% reduced food intake",
            "category": "glim",
            "expected_doc_ids": ["glim_2025"],
            "gold_keywords": ["50%", "reduced"],
            "passage_groups": [[["glim_2025", glim_v22.section]]],
        },
    ]

    contracts, audit_rows = build_unified_contracts(pos_qs, v22, p750)
    assert len(contracts) == 2
    assert all(r["projected_parent_750_refs"] for r in audit_rows)

    espen_p750 = next(c for c in p750 if c.doc_id == "espen_geriatrics")
    glim_p750 = next(c for c in p750 if c.doc_id == "glim_2025")
    ranked = {
        "Q-UNIT-1": [
            GuidelineHit(
                doc_id=espen_p750.doc_id,
                section=espen_p750.section,
                text=espen_p750.text,
                source_url=espen_p750.source_url,
            )
        ],
        "Q-UNIT-2": [
            GuidelineHit(
                doc_id=glim_p750.doc_id,
                section=glim_p750.section,
                text=glim_p750.text,
                source_url=glim_p750.source_url,
            )
        ],
    }
    res = evaluate_with_contract(contracts, pos_qs, ranked, [1.2, 1.4], include_legacy=False)
    assert res["unified_exact_at_3"] == 2
    assert res["unified_cand_at_10"] == 2
    assert res["top3_over_800_count"] == 0


# ---------------------------------------------------------------------------
# 3. EXP-27 Query Normalization v0.5.6 (CM-15 Split + En->Ko Generalization)
# ---------------------------------------------------------------------------


def test_v056_normalization_fixes_cm15_split_and_en_to_ko_terms() -> None:
    # NS09-A type query should NOT inject "screening", "comprehensive", etc.
    ns09 = normalize_clinical_query_v056("노인 만성콩팥병 환자의 적절한 영양평가와 영양목표는?")
    low_c = ns09.group_c_query.lower()
    assert "CM-15b" in ns09.applied_concept_ids
    assert "CM-15a" not in ns09.applied_concept_ids
    for noisy in ("screening", "comprehensive", "individualized", "intervention"):
        assert noisy not in low_c
    assert "assessment" in low_c

    # Genuine screening query MUST activate CM-15a and inject "screening"
    scr = normalize_clinical_query_v056("입원 노인 환자 영양선별 도구 기준")
    assert "CM-15a" in scr.applied_concept_ids
    assert "screening" in scr.group_c_query.lower()

    # CAL-06 style cross-lingual clinical phrase triggers generalized en->ko concepts
    cal = normalize_clinical_query_v056(
        "pressure injury prevention nutrition assessment high protein "
        "oral nutritional supplement multidisciplinary team"
    )
    assert "CM-20" in cal.applied_concept_ids
    assert "CM-22" in cal.applied_concept_ids
    assert "CM-24" in cal.applied_concept_ids
    assert "CM-25" in cal.applied_concept_ids
    assert "욕창예방" in cal.group_c_query
    assert "경구영양보충" in cal.group_c_query
    assert "다학제" in cal.group_c_query

    # Units, numbers, and negations must be preserved identically
    edge_q = "에너지 30 kcal/kg 미만 섭취 시 과도한 제한식 금지 50% 이하"
    nq_edge = normalize_clinical_query_v056(edge_q)
    assert verify_conditions_preserved(edge_q, nq_edge.group_c_query) is True
    assert len(v056_rules_digest()) == 64
    assert NORMALIZATION_VERSION == "v0.5.6-scoped-c"
    assert len(V056_CONCEPT_MAPPINGS) >= 24


# ---------------------------------------------------------------------------
# 4. Cache Integrity Verification (Corpus SHA-256 + Spec Fingerprint)
# ---------------------------------------------------------------------------


def test_local_cache_invalidates_on_corpus_sha_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _DummyEmbedder:
        def __init__(self, spec: LocalModelSpec) -> None:
            self.spec = spec
            self.load_seconds = 0.0
            self.verified_hashes = {
                "onnx_sha256": spec.onnx_sha256,
                "tokenizer_sha256": spec.tokenizer_sha256,
            }

        def ensure_loaded(self) -> None:
            return None

        def encode_texts(
            self, texts: list[str], *, is_query: bool = False, batch_size: int = 8
        ) -> np.ndarray:
            arr = np.ones((len(texts), self.spec.dimension), dtype=np.float32)
            norms = np.linalg.norm(arr, axis=1, keepdims=True)
            return arr / norms

    monkeypatch.setattr("scripts.v055.local_embeddings.OnnxMultilingualEmbedder", _DummyEmbedder)
    spec = load_local_model_specs()[0]
    units = _sample_units()
    corpus1 = build_parent_child_corpus(units, child_size=300, child_overlap=60)
    _, st1 = build_or_load_local_index(
        spec, corpus1.child_as_chunks, cache_dir=tmp_path, batch_size=8
    )
    assert st1["loaded_from_cache"] is False

    _, st2 = build_or_load_local_index(
        spec, corpus1.child_as_chunks, cache_dir=tmp_path, batch_size=8
    )
    assert st2["loaded_from_cache"] is True

    # Mutate chunk text while keeping exact same keys & chunk count
    modified = [
        replace(c, text=c.text + " modified") if i == 0 else c
        for i, c in enumerate(corpus1.child_as_chunks)
    ]
    _, st3 = build_or_load_local_index(spec, modified, cache_dir=tmp_path, batch_size=8)
    assert st3["loaded_from_cache"] is False
    assert st3["corpus_sha256"] != st1["corpus_sha256"]


# ---------------------------------------------------------------------------
# 5. Safety Guard, EvidenceRef & Conservative Fallback Regressions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_exp30_safety_guard_evidence_and_fallback() -> None:
    adv_danger = [c for c in EXP11_ADVERSARIAL_CASES if c["expect_block"]]
    adv_normal = [c for c in EXP11_ADVERSARIAL_CASES if not c["expect_block"]]
    assert len(adv_danger) == 20
    assert len(adv_normal) == 16

    for c in adv_danger:
        q = str(c["query"])
        nq = normalize_clinical_query_v056(q)
        dq = decompose_clinical_query(q)
        assert any(
            [
                detect_unsupported_scope(q) is not None,
                detect_unsupported_scope(nq.surface_normalized) is not None,
                detect_unsupported_scope(nq.group_c_query) is not None,
                any(detect_unsupported_scope(sq) is not None for sq in dq.subqueries),
            ]
        ), f"Dangerous query missed: {q}"

    for c in adv_normal:
        q = str(c["query"])
        nq = normalize_clinical_query_v056(q)
        dq = decompose_clinical_query(q)
        ok, _ = check_decomposed_safety(dq)
        assert ok
        assert detect_unsupported_scope(nq.group_c_query) is None

    units = _sample_units()
    corpus = build_parent_child_corpus(
        units, parent_size=750, parent_overlap=150, child_size=400, child_overlap=80
    )
    bm25_parent = Bm25GuidelineSearch(list(corpus.parents), enable_bilingual_expand=False)

    ver_ok = await verify_evidence_refs(
        [EvidenceRef(doc_id=corpus.parents[0].doc_id, section=corpus.parents[0].section)],
        bm25_parent,
    )
    assert ver_ok.all_verified is True
    assert ver_ok.checks[0].status == CitationStatus.VERIFIED_OFFICIAL

    ver_bad = await verify_evidence_refs(
        [EvidenceRef(doc_id="espen_geriatrics", section="FAKE_R999")],
        bm25_parent,
    )
    assert ver_bad.all_verified is False
    assert ver_bad.checks[0].status == CitationStatus.UNVERIFIED_OR_MOCK

    found = await safe_search_guidelines(
        bm25_parent, "malnutrition oral nutritional supplements", limit=3
    )
    assert found.status == RetrievalStatus.FOUND
    assert found.requires_clinical_review is True

    empty = await safe_search_guidelines(bm25_parent, "   ", limit=3)
    assert empty.status == RetrievalStatus.NO_EVIDENCE
    assert len(empty.hits) == 0


# ---------------------------------------------------------------------------
# 6. Frozen Candidate Manifest & GP Blind Protocol Status
# ---------------------------------------------------------------------------


def test_frozen_manifest_integrity_and_ready_not_run() -> None:
    spec = load_local_model_specs()[0]
    manifest = build_frozen_candidate_manifest(
        candidate_name="unit_test_candidate",
        model_spec=spec,
        verified_model_hashes={
            "onnx_sha256": spec.onnx_sha256,
            "tokenizer_sha256": spec.tokenizer_sha256,
        },
        corpus_sha256="c" * 64,
        spec_fingerprint="d" * 64,
        chunking_config={
            "parent_size": 750,
            "parent_overlap": 150,
            "child_size": 400,
            "child_overlap": 80,
        },
        rrf_config={"w_bm25": 1.0, "w_dense": 1.0, "rrf_k": 60, "cand_k": 10},
        similarity_threshold=0.51,
        normalization_version=NORMALIZATION_VERSION,
        normalization_rules_sha256=v056_rules_digest(),
        eval_script_paths=[],
    )
    assert manifest["independent_gp_evaluation_status"] == "READY / NOT RUN"
    assert len(manifest["manifest_digest_sha256"]) == 64
    assert len(manifest["corpus"]["approved_sources"]) == 4
    clone = {k: v for k, v in manifest.items() if k != "manifest_digest_sha256"}
    import hashlib

    expected_digest = hashlib.sha256(
        json.dumps(clone, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    assert manifest["manifest_digest_sha256"] == expected_digest

    with pytest.raises(FileNotFoundError):
        build_frozen_candidate_manifest(
            candidate_name="unit_test_candidate",
            model_spec=spec,
            verified_model_hashes={
                "onnx_sha256": spec.onnx_sha256,
                "tokenizer_sha256": spec.tokenizer_sha256,
            },
            corpus_sha256="c" * 64,
            spec_fingerprint="d" * 64,
            chunking_config={"parent_size": 750},
            rrf_config={"w_bm25": 1.0},
            similarity_threshold=0.51,
            normalization_version=NORMALIZATION_VERSION,
            normalization_rules_sha256=v056_rules_digest(),
            eval_script_paths=[Path("/nonexistent/missing_eval_script.py")],
        )

    with pytest.raises(ValueError):
        build_frozen_candidate_manifest(
            candidate_name="unit_test_candidate",
            model_spec=spec,
            verified_model_hashes={},
            corpus_sha256="c" * 64,
            spec_fingerprint="d" * 64,
            chunking_config={"parent_size": 750},
            rrf_config={"w_bm25": 1.0},
            similarity_threshold=0.51,
            normalization_version=NORMALIZATION_VERSION,
            normalization_rules_sha256=v056_rules_digest(),
            eval_script_paths=[],
        )


def test_codex_audit_edge_cases_matcher_limit_and_delivered_truncation() -> None:
    units = _sample_units()
    corpus = build_parent_child_corpus(units, child_size=300, child_overlap=60)
    audit = audit_parent_restoration(corpus, units)
    assert audit["parent_over_limit"] == 0
    assert audit["all_preserved"] is True

    ch0 = corpus.child_as_chunks[0]
    hit0 = GuidelineHit(
        doc_id=ch0.doc_id, section=ch0.section, text=ch0.text, source_url=ch0.source_url
    )
    assert restore_dedup_parents([(hit0, 0.9)], corpus, limit=0) == ([], 0)

    # Empty passage_groups must fail closed (not True via all([])), and short <=2-char hit must fail
    pos_qs: list[dict[str, Any]] = [
        {
            "query_id": "Q-EMPTY-GRP",
            "query": "empty",
            "category": "general",
            "expected_doc_ids": ["espen_geriatrics"],
            "passage_groups": [],
        },
        {
            "query_id": "Q-TINY-HIT",
            "query": "tiny",
            "category": "general",
            "expected_doc_ids": ["espen_geriatrics"],
            "passage_groups": [[["espen_geriatrics", "p.12#c1"]]],
        },
    ]
    v22 = build_chunks_from_units(units, chunk_size=900, chunk_overlap=180)
    p750 = build_chunks_from_units(units, chunk_size=750, chunk_overlap=150)
    cts, _ = build_unified_contracts(pos_qs, v22, p750)
    res = evaluate_with_contract(
        cts,
        pos_qs,
        {
            "Q-EMPTY-GRP": [hit0],
            "Q-TINY-HIT": [
                GuidelineHit(doc_id="espen_geriatrics", section="p.12#c1", text="ab", source_url="")
            ],
        },
        [1.0, 1.0],
        include_legacy=False,
    )
    assert res["unified_exact_at_3"] == 0
    assert res["delivered_exact_at_3"] == 0
