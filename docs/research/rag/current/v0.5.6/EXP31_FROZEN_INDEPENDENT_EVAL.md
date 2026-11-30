# EXP-31 — Frozen Candidate Manifest & Independent GP Evaluation Prep [P0]

> **실험일**: 2026-11-30 KST  
> **브랜치**: `exp/rag-v0-5-6-local-context-retrieval`  
> **구현**: [`frozen_eval.py`](../../../../../backend/scripts/v056/frozen_eval.py) · 로컬 산출물 `backend/var/eval_reports/v056_frozen_candidate_manifest.json`  
> **외부 GP 블라인드 평가 실행 상태**: **`READY / NOT RUN`** *(외부 GP 평가셋 미수령 · 기존 v0.5.5 EXP-23 드라이런을 신규 독립 평가로 혼동하지 않음)*

---

## 1. 동결 후보 매니페스트 요약 (`v0.5.6-exp31`)

사전 등록된 `w_bm25=1.0, w_dense=1.0, cand_k=10, rrf_k=60` 후보군 중 객관 순위(`Exact@3 → Exact@5 → Cand@10 → MRR → P50`) 1위인 **`bge_m3_int8__D_pc_plus_norm_cross`**를 동결하였다.

| 매니페스트 항목 | 동결 값 (`v0.5.6-exp31`) |
| --- | --- |
| **후보 식별자** | `bge_m3_int8__D_pc_plus_norm_cross` |
| **기준 코드 상태 (`run_v056_research.py` 실행 시점)** | `git_sha: bb431433ea2265e7876c3b03a45ee76d8a01b9ed` (`branch: exp/rag-v0-5-6-local-context-retrieval`, 최종 커밋 전 실험 실행으로 `clean_working_tree: false` 정직 기록 — 최종 커밋 시 clean tree SHA 확정 예정) |
| **임베딩 모델 / Revision / 라이선스** | `Xenova/bge-m3` (`4de13258303883538bd53b696b452bf8099f0858`, `MIT`, `external_transmission: false`) |
| **ONNX / Tokenizer SHA-256** | `onnx: a206e10e...a1c51d6` · `tokenizer: 6710678b...c2faf790` |
| **승인 원문 4종 매니페스트 SHA-256** | `92dbd8a3835c2620d2ae0cbb5d7542289772e685580c033d3fb30a9d3ea3457e` (`espen`, `kjg`, `glim`, `khna` 불변) |
| **적격 후보 규칙 (`eligibility_rule`)** | `Pre-registered Parent-Child (<=750 chars, >800=0) under RRF w=1:1, K=10` |
| **코퍼스·색인 Fingerprint** | `index_corpus_sha256: d714f937...99c4a9b` · `spec_fingerprint: b52ab1ec...6affda9d` · `vector_cache_sha256: 6a076d4e...0dbaa09` (repo-relative `evaluation_code_sha256` 키 포함) |
| **청킹 구성** | `Parent 750/150` (`1,404`개) · `Child 400/80` (`3,349`개) · `HIT_TEXT_MAX=800` (`>800 = 0건`) |
| **질의 정규화 버전 & 규칙 해시** | `v0.5.6-scoped-c` (`rules_sha256: e33389b8...b6de760`) |
| **RRF & 개발셋 동결 임계치** | `w_bm25=1.0, w_dense=1.0, rrf_k=60, cand_k=10, child_fetch_mult=3, bm25=c_v056, dense=c_v056`, **`calibrated_similarity_threshold_dev = 0.5505`** |
| **반환·안전 계약** | 필드 `["doc_id", "section", "text", "source_url"]`, `requires_clinical_review=True`, 경계 `retrieval_guard -> hybrid_search -> calibrated_min_score` |
| **의존성 스냅샷 (Python `3.12.16`)** | `onnxruntime 1.32.0`, `tokenizers 0.23.3`, `numpy 2.5.5`, `chromadb 1.5.9`, `pypdf 7.2.0` |
| **전체 매니페스트 SHA-256 다이제스트** | **`190a08fe4112571e3b84612b2ac53ec69212ab73fe235bd16886a065069a8582`** |
| **GP 독립 블라인드 평가 상태** | **`READY / NOT RUN`** |

---

## 2. 외부 GP 블라인드 평가 실행 절차 및 정직성 경계

- 외부 GP 블라인드셋(미공개 질문셋)이 수령되면 [`frozen_eval.py`](../../../../../backend/scripts/v056/frozen_eval.py)가 재export하는 [`eval_metrics.py`](../../../../../backend/scripts/v055/eval_metrics.py)의 `load_blind_queries_only` → `export_blind_predictions_payload` → `score_blind_predictions` 순서로 **코드·매핑·임계치(`0.5505`)를 일절 수정하지 않고** 1회 평가한다.
- **보수적 경계**: 기존 내부 `38`문항과 v0.5.5 `EXP-23` 드라이런은 프로토콜 작동 검증 이력일 뿐 **새로운 독립 일반화 평가가 아니므로**, 외부 GP 평가 결과는 수령·실행 전까지 **`READY / NOT RUN`** 상태를 유지한다.
