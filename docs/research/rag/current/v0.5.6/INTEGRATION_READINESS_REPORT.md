# NutriSight v0.5.6 — Production Integration Readiness Report

- **작성일**: 2026-11-30
- **통합 후보 브랜치**: `feature/rag-v0-5-6-local-integration` (기반: `upstream/develop` `8c24b0967fee455d0760acc9f194a2e8cf4d5248`)
- **연구 기준 브랜치**: `exp/rag-v0-5-6-local-context-retrieval` (`909966195a445abd7aa3f9121f32f152de716c5b`, 무변경 분리 보존)
- **통합 준비성 판정**: **`CONDITIONAL`** *(오프라인 계약·E2E·실물 ONNX INT8 스모크 및 `#21`~`#24`·`#31`·`#41` 보안 보강은 **`PASS`** · 실 유료 Claude API 종단 연계 및 독립 GP 블라인드 임상 평가는 `$0` 승인 범위 밖으로 **`NOT RUN`**)*

> 본 보고서는 실제 임상 환경에서의 임상 검증을 대체하지 않으며, **임상적 안전성·효과를 보장하지 않는다.**

---

## 1. 브랜치·저장소 분리 및 무결성 원칙

1. 공식 저장소(`AI-SMTP/NutriSight`) `main`/`develop`, 발표용 시연 설정, v2.2 활성 Chroma 색인(`var/chroma_guidelines/`)과 `active_pointer.json`은 일절 수정하지 않았다.
2. 연구 브랜치 `exp/rag-v0-5-6-local-context-retrieval` 전체를 병합하지 않고, 최신 `upstream/develop` (`8c24b09`)에서 분리한 `feature/rag-v0-5-6-local-integration`에 검증된 서비스 모듈만 선별 통합했다.
3. 연구용 스크립트(`backend/scripts/v056/`)에 의존하지 않도록 순수 서비스 모듈로 재구성했다.
4. 승인 문헌 4종 원본 및 SHA-256 무결성(`source_manifest.json` SHA-256 `92dbd8a3835c2620d2ae0cbb5d7542289772e685580c033d3fb30a9d3ea3457e`)을 유지했으며, 외부 API 전송이 없는 로컬 ONNX INT8 추론(`$0`)만 사용했다.

---

## 2. `LocalHybridGuidelineSearch` 서비스 계약 및 모듈 구조

| 모듈 | 역할 | 관련 계약/이슈 |
| --- | --- | --- |
| [`guideline_types.py`](../../../../../backend/app/recommender/guideline_types.py) | `GuidelineSearch`, `EvidenceResolver`, `GuidelineSearchError` 정의 | `#21` |
| [`query_normalizer.py`](../../../../../backend/app/recommender/query_normalizer.py) | 스코핑 정규화(`v0.5.6-scoped-c`, `CM-01`~`CM-25`, `CM-15a`/`CM-15b`), 수치/단위/부정 보존 검증 | `v0.5.6` |
| [`parent_child_sources.py`](../../../../../backend/app/recommender/parent_child_sources.py) | `Child 400/80 → Parent <=750/150` 청킹, `restore_dedup_parents`, `compute_corpus_sha256` | `v0.5.6`, `HIT_TEXT_MAX=800` |
| [`local_embeddings.py`](../../../../../backend/app/recommender/local_embeddings.py) | `OnnxLocalEmbeddingModel` (`local_files_only=True`, SHA-256 검증, `_MAX_INFER_BATCH_SIZE=16`, `_ready` 잠금) | `#31` |
| [`local_hybrid_search.py`](../../../../../backend/app/recommender/local_hybrid_search.py) | `LocalHybridGuidelineSearch`, `index_local_guideline_sources` 원자적 빌더, 역조회/v2.2 호환 | `local_hybrid` |
| [`model_manifest.json`](../../../../../backend/app/recommender/model_manifest.json) | 고정 리비전·SHA-256·차원·풀링·임계치 매니페스트 | `#31` |
| [`index_local_guidelines.py`](../../../../../backend/scripts/index_local_guidelines.py) | 원문 감사(`--audit-only`), 모델 다운로드(`--download-model`), 로컬 색인 CLI | 운영/롤백 |

`LocalHybridGuidelineSearch`는 기존 `GuidelineSearch` 및 `EvidenceResolver` 계약을 모두 만족한다:
- `async search(query, limit=5) -> tuple[GuidelineHit, ...]`: `limit < 1`이면 `ValueError`, 빈 질의 또는 정규화 후 공백 질의는 `()`, Dense 임계치 통과 0건(OOS)은 `()`를 반환한다.
- 모든 반환 구절은 Parent 상한(`<=750자`) 이내여서 에이전트 도구 절단 상한(`HIT_TEXT_MAX=800`) 내 절단률 `0%`를 유지한다.
- `agent/tools.py`의 `_TOOL_SPECS`, 프롬프트, JSON 페이로드(`status`, `hits`, `abstain_reason`, `SYSTEM_TOOLS_SHA256 = 6b4953dc...`) 및 HTTP API 응답 스키마를 전혀 변경하지 않았다.

---

## 3. 선택형 검색 모드 및 `Settings` 통합 (`#22`)

기존 기본값 `GUIDELINE_SEARCH=fake` 및 기존 5종(`fake`, `bm25`, `chroma`, `hybrid`, `hybrid_rerank`)을 그대로 유지한 채 `local_hybrid`를 선택형으로 등록했다.

- `backend/app/config.py`의 `Settings` 및 `rag_paths(settings)`로 모든 `RAG_*` 설정을 통합하고, `wiring.py`·`scripts/index_guidelines.py`의 `_read_rag_env`·`dotenv_values` 이중 로더를 제거했다(`StoragePaths` 5필드 및 `Settings()` 디렉토리 미생성 불변식 유지).
- `.env`의 빈 문자열 설정(`KEY=`)으로 `Path`가 저장소 루트에 붙거나 `ValidationError`가 나지 않도록 `mode="before"` pre-validator(`_empty_str_to_none`)를 적용했다.

| 환경 변수 | 기본값 | 설명 |
| --- | --- | --- |
| `GUIDELINE_SEARCH` | `fake` | `local_hybrid` 선택 시 로컬 Parent-Child 하이브리드 활성 |
| `RAG_LOCAL_EMBEDDING_MODEL` | `bge_m3_int8` | `bge_m3_int8` (고정밀) 또는 `arctic_m_v20_int8` (경량) |
| `RAG_LOCAL_INDEX_DIR` | `None` (`var/local_guidelines`) | Chroma(`var/chroma_guidelines`)와 분리된 로컬 색인 경로 |
| `RAG_LOCAL_MODELS_DIR` | `None` (HF 로컬 캐시) | 오프라인 모델 캐시 직접 지정 경로 |
| `RAG_LOCAL_MIN_SCORE` | `None` (프로필 기본값) | `[-1.0, 1.0]` 범위; 미지정 시 `0.5505` / `0.4112` 적용 |
| `RAG_LOCAL_CANDIDATE_K` | `10` | BM25/Dense RRF 후보 수 (`ge=1`) |
| `RAG_LOCAL_RRF_K` | `60` | RRF 순위 보정 상수 (`ge=1`) |
| `RAG_LOCAL_CHILD_FETCH_MULT` | `3` | Parent 중복 제거 전 Child 탐색 배수 (`1~10`) |

---

## 4. 지원 모델 프로필 비교 (`bge_m3_int8` vs `arctic_m_v20_int8`)

`exp/rag-v0-5-6-local-context-retrieval`에서 동결된 통제 실험(`EXP-26`/`EXP-29`) 결과 및 이번 통합 후보에서 고정한 `model_manifest.json` 사양은 다음과 같다.

| 항목 | `bge_m3_int8` (고정밀 기본) | `arctic_m_v20_int8` (경량 대안) |
| --- | --- | --- |
| Repo / Revision | `Xenova/bge-m3` (`4de13258...`) | `Snowflake/snowflake-arctic-embed-m-v2.0` (`95c27414...`) |
| 라이선스 / 차원 | `MIT` / `1024d` (`cls`) | `Apache-2.0` / `768d` (`sentence_embedding`) |
| 기본 임계치 | `0.5505` | `0.4112` |
| 동결 연구 정확도 (`EXP-26`) | `Exact@3 18/27`, `Exact@5 22/27 (81.5%)`, `Cand@10 23/27 (85.2%)` | `Exact@3 16/27`, `Exact@5 17/27`, `Cand@10 20/27` |
| 동결 자원·지연 (`EXP-29`) | Peak RSS `1,169.07 MiB`, Warm P95 `403.94 ms` | Peak RSS `862.68 MiB`, Warm P95 `236.02 ms` |
| 외부 문헌 전송 | `false` (`0`건) | `false` (`0`건) |

---

## 5. 독립 색인 · 무결성 검증 · `EvidenceRef` 하위 호환

- **독립 저장 구조**: `var/local_guidelines/active_pointer.json` 및 `versions/<version_id>/{index_meta.json, corpus.json, child_vectors.npz}`로 관리한다.
- **기동 및 로드 시 무결성 검증(Fail-Closed)**:
  1. `model_manifest.json`에 고정된 ONNX·토크나이저 SHA-256과 런타임 의존성(`onnxruntime`, `tokenizers`) 확인 (`local_files_only=True`).
  2. `active_pointer.json`과 `index_meta.json` 간 해시·모델 대조 및 버전 메타의 `model_key`, `vector_dim`, `revision`, `onnx_sha256`, `tokenizer_sha256`, `pooling`, `query_prefix`, `passage_prefix` 일치 확인.
  3. 심볼릭 링크 거부, `child_vectors.npz` SHA-256 및 `NaN`/`Inf`·차원 검증.
  4. 로드된 `parents`·`children` 간 `parent_text`·`source_url`·Child 포함 관계 검사 후 본문·`document_title`·`source_url`을 포함한 `compute_corpus_sha256` 재계산 값까지 대조해 본문·인용 메타 변조를 차단한다.
- **`EvidenceRef` 역조회 호환 및 운영 제약**:
  - 2인자 `EvidenceResolver.resolve_evidence(doc_id, section)`는 API 스키마(`EvidenceRef = {doc_id, section}`) 변경 없이 활성 Parent-Child(`750/150`)를 우선 조회하고, 해당 키가 없을 때만 승인 원문 4종의 v2.2(`900/180`) 스냅샷으로 폴백한다.
  - v2.2와 `local_hybrid`가 동일 `(doc_id, section)` 식별자(예: `p.5#c1`)를 공유하는 구간에서는 이전 v2.2 카드를 재생성하거나, 명시적 스냅샷 조회(`resolve_evidence_with_provenance(..., version_id="v2.2")`) 경로를 사용해야 구·신 청크 경계 혼동을 피할 수 있다.

---

## 6. Fail-Closed 안전성, 에이전트 오류 인지 및 Open Issues 조치 현황

- 검색/추론 장애(모델 누락·SHA-256 불일치·벡터/코퍼스 손상·BM25/RRF 예외)는 조용한 저하나 외부 API 폴백 없이 `GuidelineSearchError`로 전파된다.
- `safe_search_guidelines`가 `RetrievalStatus.SEARCH_ERROR`로 변환하고, `agent/tools.py`가 `{"status": "search_error", "hits": [], "abstain_reason": ...}`를 반환해 에이전트가 오류를 인지하고 의료진 확인으로 보류하도록 검증했다.
- T5 정책(`FakeGuidelineSearch`의 `EvidenceResolver` 미구현 유지, 처방 초안 후 의료진 수동 확정 `POST /api/recommendations/{id}/confirm`)을 변경 없이 유지했다.

| 이슈 | 조치 요약 | 검증 상태 |
| --- | --- | --- |
| `#21` | `EvidenceResolver` 프로토콜 및 `GuidelineSearchError` 계약 정의, `OPENAI_API_KEY` 누락 시 기동 단계 `ConfigError` | `PASS` |
| `#22` | 모든 RAG 설정 `Settings`·`rag_paths` 이전, `_read_rag_env` 제거, 빈 `.env` 문자열(`None`/기본값) 정규화 | `PASS` |
| `#23` | `extract_verified_recommendation_no` 서두 200자·교차참조 배제·다중 패턴 합산 고유 검사 + `SECTION_ID_VERSION = "v2.1"` *(PDF 레이아웃 헤딩 AST는 없는 휴리스틱 보강)* | `PARTIAL / HARDENED` |
| `#24` | `resolve_within_base` 경로 탈출 차단, XML 전체 바이트(UTF-8/UTF-16) `<!ENTITY` 거부, `\bml\b` 보존, `_reindex_locks`, SDK 예외 체인 마스킹(`from None`) | `PASS` |
| `#31` | `model_manifest.json` 고정 리비전·SHA-256 검증, `OnnxBgeReranker`·`OnnxLocalEmbeddingModel` 오류 캐싱 및 fail-closed 기동 | `PASS` |
| `#32` | `test_shutdown_waits_running_patch_before_releasing_lock` 2 vCPU VM 단독 5회 연속 실행(`0.40s~0.46s`) | `NOT REPRODUCED STANDALONE` (`5/5 PASS`) |
| `#41` | `chroma_search.py`·`index_guidelines.py` 로컬 `PersistentClient` 전용 제약 명시 (`pip-audit` 바이너리 미설치로 미실행) | 문서/제약 반영 완료 (`pip-audit NOT RUN`) |

---

## 7. E2E 모의 흐름 검증 및 라이브 ONNX 스모크 실측 결과

> **비용 준수**: 모든 테스트·스모크에서 외부 유료 임베딩/LLM API 호출은 `0`회(`$0.000000`)다. 모의 `mocked_real_model`·`ScriptedModel` 기반 E2E와 실물 ONNX INT8 + 승인 원문 4종 스모크를 분리해 기록한다.

1. **자동 E2E 통합 테스트** ([`test_integration_readiness_v056.py`](../../../../../backend/tests/test_integration_readiness_v056.py)):
   - `GUIDELINE_SEARCH=local_hybrid`로 `create_app` 기동 → `GET /api/health`·`GET /api/patients` → `get_intake_summary` + `search_guidelines` → `verify_evidence_refs` (`VERIFIED_OFFICIAL`) → `AgentRecommendationGenerator(mocked_real_model)` 카드 생성(`201`) → `GET /api/patients/{id}/recommendation` → `POST /api/recommendations/{id}/confirm` 처방 수동 확정(`201`) → `SEARCH_ERROR` 발생 시 대화 에이전트 보류 응답 일괄 검증 완료.
2. **실물 ONNX INT8 + 승인 원문 4종 라이브 스모크 (비용 `$0`, 독립 서브프로세스)**:
   - 코퍼스: 승인 원문 4종 추출 `1,404` Parents / `3,349` Children (`sec_diffs=0`), `index_local_guidelines.py --audit-only` 4/4 `approved_ready`.
   - `bge_m3_int8`: 로드+초기 질의 `6,872.3ms` / 콜드 첫 검색(`NS07_protein`) `8,539.2ms` (`found`, hits=3, top `kjg_elderly_nutrition_2019::p.4#c5`, `VERIFIED_OFFICIAL`) / 웜 검색(`NS09B_pressure`) `170.1ms` (`khna_pressure_injury::p.86#c4`) / 범위 밖(`OOS_flight`) `121.4ms` (`no_evidence`, hits=0) / `bm25`·`fake` 롤백 `PASS`.
   - `arctic_m_v20_int8`: 로드+초기 질의 `5,703.4ms` / 콜드 첫 검색(`NS07_protein`) `3,070.3ms` (`found`, hits=3, top `kjg_elderly_nutrition_2019::p.3#c2`, `VERIFIED_OFFICIAL`) / 웜 검색(`NS09B_pressure`) `109.7ms` (`khna_pressure_injury::p.86#c4`) / 범위 밖(`OOS_flight`) `47.2ms` (`no_evidence`, hits=0) / `bm25`·`fake` 롤백 `PASS`.
   - *(구현 시 발견 및 보완)* 대량 passage 인코딩 시 ONNX 활성 텐서 OOM을 막기 위해 `OnnxLocalEmbeddingModel._encode_batch`에 `_MAX_INFER_BATCH_SIZE = 16` 내부 분할 배치를 적용했다.

---

## 8. 승격 게이트 판정표 (PASS / FAIL / BLOCKED / NOT RUN)

| 검증 게이트 | 결과 | 세부 근거 |
| --- | :---: | --- |
| 정적·타입 검사 (`ruff format`, `ruff check`, `pyright`) | **`PASS`** | 포맷/린트 통과, `pyright app scripts/index_guidelines.py scripts/index_local_guidelines.py` `0 errors` |
| 오프라인 단위·계약·안전·API·E2E·에이전트 테스트 | **`PASS (RAG/API) · PARTIAL (Agent 409/411)`** | RAG·설정·와이어링·API·서비스·E2E 11개 스위트 **`237/237 passed`** · `tests/agent` **`409 passed, 2 failed`** *(기존 업스트림 `test_history.py::test_repair_pairs_calls_after_cancel_at_every_tick[sqlite_async, sqlite_sync]`의 본 VM SQLite `TimeoutError`, RAG 무관; `test_payload_prefix` 등 계약 통과)* |
| 실물 ONNX INT8 (`bge_m3_int8`, `arctic_m_v20_int8`) 스모크 | **`PASS`** | 로컬 캐시 SHA-256 검증 통과, 승인 4종 색인·NS07·NS09-B·OOS·역조회·롤백 확인 (`$0`) |
| Codex CLI (`gpt-6.2-sol`) 독립 읽기 전용 감사 | **`ADDRESSED (2회)`** | 1~2차 감사 P1/P2 지적사항(코퍼스·`source_url` SHA 재계산, `active_pointer` 해시 대조, `legacy_v22` 명시 조회, Chroma `ChromaError` 재색인 복구, 빈 `.env` 기본값 폴백, `#23` 교차참조 배제, 롤백 경로 병기) 코드·문서 전량 반영 및 재테스트 완료 *(단, `resolve_evidence(doc_id, section)` 2인자 API 스키마 제약상 동일 키 구 카드와 구분은 카드 재생성/`version_id="v2.2"` 필요)* |
| 유료 Claude API 종단 실호출 E2E (`AGENT=real`) | **`NOT RUN`** | 작업 원칙(`$0` 예산, 유료 API 호출 금지)에 따라 별도 승인 항목으로 보류 |
| 독립 임상 전문가(GP) 블라인드 평가 | **`NOT RUN`** | 연구 동결 후보 상태 유지; 외부 임상 검증 미수행 |
| 의존성 취약점 자동 스캔 (`pip-audit`) | **`NOT RUN`** | 가상환경에 `pip-audit` 미설치 |

---

## 9. 설치 · 모델 준비 · 로컬 색인 운영 절차

```bash
# 1. 승인 원문 4종 배치 및 SHA-256 감사 (저장소 루트 기준)
cd backend
uv run python scripts/index_local_guidelines.py --audit-only

# 2. 고정밀(bge_m3_int8) 또는 경량(arctic_m_v20_int8) 모델 다운로드 + SHA-256 검증
uv run python scripts/index_local_guidelines.py --download-model --model-key bge_m3_int8

# 3. 독립 로컬 색인 구축 (var/local_guidelines/)
uv run python scripts/index_local_guidelines.py --model-key bge_m3_int8
```

이후 [`backend/.env.example`](../../../../../backend/.env.example)의 Option A 블록을 참고해 `backend/.env`에 다음을 설정한다:

```dotenv
GUIDELINE_SEARCH=local_hybrid
RAG_LOCAL_EMBEDDING_MODEL=bge_m3_int8
RAG_LOCAL_INDEX_DIR=var/local_guidelines
```

---

## 10. 즉시 롤백 절차

운영/시연 중 `local_hybrid` 지연, 메모리 부족(`bge_m3_int8` 기준 Peak ~1.17 GiB), 또는 ONNX 런타임 이상 시 `backend/.env` 수정 후 백엔드를 재시작해 즉시 복귀할 수 있다:

- **경량 로컬 프로필로 완화**: 반드시 `RAG_LOCAL_EMBEDDING_MODEL=arctic_m_v20_int8` **및** 별도 구축한 `RAG_LOCAL_INDEX_DIR=var/local_guidelines_arctic`를 **함께 변경한 뒤 서버를 재시작**한다(단독 모델명 변경 시 기동 무결성 검증이 불일치를 차단함).
- **v2.2 시연 기준으로 롤백**: `GUIDELINE_SEARCH=hybrid` (OpenAI API 키 및 `var/chroma_guidelines/` 필요; 기존 카드와 구문 경계가 다를 수 있으므로 필요 시 추천 재생성)
- **오프라인 `$0` 비상 롤백**: `GUIDELINE_SEARCH=bm25` (승인 원문 4종만 필요)
- **안전 더미 복귀**: `GUIDELINE_SEARCH=fake` (코드 기본값)
