# EXP-23 — Independent Evaluation Protocol & Preparation [P0]

> **작성일**: 2026-11-30 KST  
> **브랜치**: `exp/rag-v0-5-5-multilingual-retrieval`  
> **외부 GP 블라인드 평가 실행 상태**: **`NOT RUN`** (외부 GP 블라인드 평가셋 미제공 · 프로토콜 구현 및 드라이런 검증 **`PASS`**)

---

## 1. 목적 및 독립성 경계

GP(임상 검토자)가 추후 별도로 제작해 전달할 **완전 외부 블라인드 평가셋**을 코드·임계치·프롬프트 사후 수정 없이 공정하게 실행·채점할 수 있도록 표준 인터페이스를 구축한다.

- **핵심 경계**: 현재 내부 38질의(또는 v0.5.3 16질의) 평가 결과는 절대 **외부 독립 검증**으로 표현하지 않는다.
- **실행 상태 구분**: 프로토콜 드라이런(`PASS`)과 실제 외부 GP 블라인드 평가(`NOT RUN`)를 엄격히 분리해 기록한다.

---

## 2. 블라인드 평가 프로토콜 설계 ([`eval_metrics.py`](../../../../../backend/scripts/v055/eval_metrics.py))

| 단계 | 함수 / 산출물 | 보장하는 격리 규칙 |
| --- | --- | --- |
| **1. 정답 라벨 완전 분리 입력** | `load_blind_queries_only(dataset_path)` | `BlindQueryItem(query_id, query, split)`만 추출하고 `expected_doc_ids`, `passage_groups`, `gold_keywords`, `is_out_of_scope`는 검색기에 전달하지 않음 |
| **2. 무결성·버전 메타데이터 기록** | `dataset_sha256`, `dataset_version`, `code_git_sha` | 평가셋 바이트 SHA-256(64자리)과 실행 시점 Git HEAD SHA를 예측 파일 헤더에 고정 |
| **3. 원문 검색 결과 및 지연 저장** | `export_blind_predictions_payload(...)` | 질의별 `status`(`found` / `unsupported_scope` / `no_evidence`), 반환된 원문 청크(`doc_id`, `section`, `text`, `source_url`), `latency_ms`, 검색기 설정을 JSON으로 선저장 |
| **4. 사후 정답 채점 분리** | `score_blind_predictions(predictions_payload, gold_labels_path)` | 예측 JSON이 동결된 후 별도 정답 라벨 JSON과 결합해 `Exact@3`, `Exact@5`, `Cand@10`, `Doc Hit@3`, `MRR`, `nDCG@3`, `OOS 차단율`을 자동 채점 |

---

## 3. 단위 테스트 및 드라이런 검증

- 단위 테스트: [`test_exp23_blind_loader_strips_gold_labels_and_scores_posthoc`](../../../../../backend/tests/test_v055_multilingual_retrieval.py) 및 [`test_exp23_ndcg_order_independent_and_scorer_rejects_inflation_and_tamper`](../../../../../backend/tests/test_v055_multilingual_retrieval.py) — `BlindQueryItem` 정답 필드 미포함, `dataset_sha256` 및 `prediction_digest_sha256` 동결 검증, 중복/누락/불일치 상태 거절, **양성 질의 `no_evidence`가 `oos_blocked`를 부풀리지 않음(gold OOS ID 전용 집계)**을 검증.
- **실행 상태 구분**:
  - `external_gp_blind_evaluation_status`: **`NOT_RUN_PENDING_EXTERNAL_GP_DATASET`** (외부 GP 블라인드셋 미제공)
  - `protocol_dry_run_status`: **`PASS`** (내부 38질의 입력으로 라벨 분리·동결·사후 채점 파이프라인 무결성 확인)
- **드라이런 무결성 및 출처 고지 (`arctic_m_v20_int8` + `C_decomp` dry-run 기준)**:
  - `dataset_sha256`: `2111e80145c37a367fa88972033d1224787e19406bf019ba36a124446bf2aa36`
  - `code_git_sha`: `d2e613a7480358b6b89ffc56aecb3157cab7a6e6` *(v0.5.4 베이스 커밋 상의 미커밋 작업 트리 실행 — 이후 `eval_metrics.py`에 `git_dirty` 및 `prediction_digest_sha256` 동결 해시를 추가 보강함)*
  - `blind_items_loaded`: `38건` (예측 동결 시점까지 정답 미노출)
  - 드라이런 사후 채점 검증값: `Exact@3 = 14/27 (51.9%)`, `Exact@5 = 16/27 (59.3%)`, `Cand@10 = 18/27 (66.7%)`, `OOS 차단 = 11/11`, `P50 / P95 = 115.65 / 148.02 ms` (`v055_research_results.json` 동일 수치 확인).
  - **주의**: 위 드라이런 수치는 프로토콜 작동 검증용이며 **외부 독립 평가 결과가 아님**. 상세 종합은 [`RAG_V0_5_5_FINAL_REPORT.md`](RAG_V0_5_5_FINAL_REPORT.md) 참고.
