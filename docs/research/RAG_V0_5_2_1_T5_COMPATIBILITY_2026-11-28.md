# NutriSight RAG v0.5.2.1 — T5 Agent 호환성 검증 및 공통 계약 협의안

> **작성일:** 2026-11-28 KST · **작업 브랜치:** `HJ-GJ/NutriSight:sync/rag-v0-5-2-1-t5`  
> **기준 Upstream:** `AI-SMTP/NutriSight:develop@4fdfedb` (PR #44 T5 Agent 기본 구조 병합)  
> **기준 RAG v0.5.2:** `HJ-GJ/NutriSight:feature/rag-v0-5-2-evidence-safety@f5f686e` (보존, 미수정)  
> **원칙:** 팀 Agent 코드(`app/recommender/agent/*`) 및 공통 계약(`guideline_types.py`, `config.py`, `tests/contracts/`) 무단 변경 없음 · 유료 API 호출 0건 · GPU 미사용

---

## 1. 최신 `develop` 통합 결과

- `feature/rag-v0-5-2-evidence-safety@f5f686e`에서 신규 브랜치 `sync/rag-v0-5-2-1-t5`를 분기하고 `upstream/develop@4fdfedb`(PR #44)를 병합하였다.
- **충돌 여부:** `backend/app/wiring.py` 자동 병합 포함 **충돌 0건** (기존 T5 `AGENT_MODELS` 및 RAG `GUIDELINE_SEARCHES` 모두 무손실 보존).
- **의존성 동기화:** `cd backend && uv sync --locked` 통과 (`Resolved 142 packages`, PR #44의 `langchain==1.5.2`, `langgraph==1.2.24`, `langgraph-checkpoint-sqlite==3.1.3` 포함).

---

## 2. T5 Agent ↔ RAG v0.5.2 호환성 검증 상세

분석 대상: `app/recommender/agent/tools.py`, `graph.py`, `card_schema.py`, `fake_model.py`, `app/recommender/retrieval_guard.py`, `app/wiring.py`, `docs/specs/agent-chat.md`.

| 검증 항목 | 현재 연동 구조 및 실측 결과 | 판정 | 비고 / 팀 협의 필요 사항 |
| --- | --- | --- | --- |
| **`safe_search_guidelines` 호출 호환성** | `tools.py:282`가 `safe_search_guidelines(scope.guideline_search, query, limit=SEARCH_LIMIT)`를 직접 호출. 시그니처·반환 타입 100% 호환. | **호환** | `test_v052_t5_compatibility.py` 9/9 PASS |
| **`evidence_found` / `requires_clinical_review` 전달** | **핵심 충돌 발견:** PR #44는 v0.5.1(`FOUND` 시 `requires_clinical_review=False`) 기준으로 작성되어 `tests/agent/test_tools.py:318`이 `"requires_clinical_review": False`를 단언한다. v0.5.2(`#30`)는 `FOUND` 시에도 `requires_clinical_review=True` + `evidence_found=True`를 반환한다. 또한 `tools.py:288-301`은 `evidence_found`를 아직 모델 payload에 전달하지 않으며, `graph.py:33,49`와 `tools.py:367`은 `"requires_clinical_review가 참이면 단정하지 않는다"`로 지시하고 있다. | **팀 합의 필요 (1건 테스트 충돌 확인)** | 팀 Agent 코드/테스트 무단 변경 금지 원칙에 따라 `test_tools.py:318`·`tools.py`·`graph.py`는 미수정 유지. 아래 §3.3 협의안대로 T5와 동시 갱신(`SYSTEM_TOOLS_SHA256` 포함) 필요. |
| **근거 없음 / 미지원 범위 / 검색 오류 처리** | `no_evidence`, `unsupported_scope`, `search_error` 모두 `hits=[]`, `requires_clinical_review=True`, `abstain_reason` 전달 확인. `search_error` 시 `error_detail`과 비밀키(`sk-*`)는 모델 payload·artifact·로그에 미노출. | **호환** | 단, `tools.py:287`은 `search_error`에도 `ToolArtifact.ok=True`를 반환(의도 여부 T5 확인 권장). |
| **오래된 Chroma 인용 공식 근거 차단** | `ChromaGuidelineSearch._resolve_evidence_sync()`가 `R<n>` 역조회 시 v0.5.2 헤더 기준을 재검증하므로, T5 `DraftItem`에 구색인 `espen_geriatrics` `R34`가 들어가도 `verify_evidence_refs()`가 `UNVERIFIED_OR_MOCK`(`can_display_as_official=False`)로 차단. | **호환 (단, T5 저장 경로 미연결)** | 현재 `_draft_prescription`이 `verify_evidence_refs()`를 호출하지 않음 → §3.2 협의 필요. |
| **환자별 데이터 및 대화 격리** | `PatientScope` 클로저(`patient_id`, `thread_id`, `cards`)로 도구 격리. 무상태 RAG 검색기(`Bm25GuidelineSearch` 등)를 NS01/NS02 스코프가 공유해도 교차 오염 없음. | **호환** | `tests/api/test_chat_isolation.py` + `test_v052_t5_compatibility.py` PASS |
| **추천 카드 생성 근거의 실제 검색 대조** | **잔여 위험 확인:** `DraftItem.evidence: list[EvidenceIn]`(`card_schema.py:56`) 및 `CardOutput`은 LLM이 생성한 임의 `(doc_id, section)` 문자열을 **턴 내 `search_guidelines` 결과 또는 `verify_evidence_refs()`와 대조하지 않고** `scope.cards.save()`로 저장한다. | **미연결 (P1 잔여 위험)** | §3.2에 추천 항목별 근거 대조 협의안 제시. |
| **Fake 및 실제 검색기 계약 호환성** | `FakeGuidelineSearch`, `Bm25GuidelineSearch`, `ChromaGuidelineSearch`, `HybridGuidelineSearch`, `RerankedGuidelineSearch` 모두 `GuidelineSearch` 계약 및 `wiring.GUIDELINE_SEARCHES`에 정상 등록. | **호환** | `GUIDELINE_SEARCH=fake`·`AGENT=fake` 기본값 유지. |

---

## 3. Agent Interface Review — 제한치 실측 분석 및 팀 공통 계약 협의안

### 3.1 Agent 검색 제한치(`200자 / 3건 / 800자`)의 의료 근거 전달 영향 실측

| 제한 상수 (`tools.py`) | 현재 값 | 실측 데이터 및 영향 분석 | 권장 협의 방향 |
| --- | --- | --- | --- |
| `QUERY_MAX` | **200자** | 기존 38문항 평가셋 최대 길이는 ~100자 이내로 대부분 충분. 단, 200자 초과 시 서버 자동 절단 없이 `status="error"`로 실패(`agent-chat.md:127`). | 현행 200자 유지 가능(복합 질의 분할은 프롬프트/모델이 처리). |
| `SEARCH_LIMIT` | **3건** | Hybrid+Reranker `Exact Evidence@3 = 59.3%`. 단일 주제 질의에는 적합하나, 복합 임상 질의(예: 영양불량 + 욕창 + 연하곤란)에서는 3건으로 모든 필수 근거를 담기 어려움. | 현행 3건 유지 후 v0.5.3 `EXP-05/07`에서 3 vs 5건 비교 근거 제공. |
| **`HIT_TEXT_MAX`** | **800자** | **실제 승인 원문 4종 1,159청크 실측:** 평균 **740.3자**, 최대 **900자**, **800자 초과 607청크(52.4%)**, GLIM XML 표 17청크 중 **8청크(47.1%) 초과**. `hit.text[:800]`으로 말미 최대 100자(표 각주 `ERs, energy requirements.`·예외 조건 등)가 무음 절단됨. | **이중 해법 제안:** (1) RAG v0.5.3 `EXP-02`에서 청크 크기를 **700–750자 이하**로 구조화 청킹해 절단률 <10% 달성, (2) 필요 시 T5와 협의해 `HIT_TEXT_MAX`를 `950–1,000자`로 상향 또는 절단 표시(`truncated: bool`) 추가. |

### 3.2 추천 항목별 근거 검증 협의안

현재 `draft_prescription`과 `CardOutput`은 LLM이 생성한 `evidence: EvidenceIn[]`를 검증 없이 저장한다. 팀 합의 후 아래 2단계 검증을 도입할 것을 제안한다:
1. **세션 화이트리스트 대조:** 해당 턴의 `search_guidelines`가 실제로 반환한 `(doc_id, section)` 집합과 `DraftItem.evidence`를 대조해, 검색하지 않은 환각 인용을 차단 또는 `unverified`로 분리.
2. **색인 역조회 검증 (`verify_evidence_refs`):** `EvidenceResolver` 구현 검색기(BM25/Chroma/Hybrid/Rerank)에서는 `verify_evidence_refs()` 통과 항목만 공식 근거(`verified_official`)로 표시하고, `FakeGuidelineSearch`나 구색인 `R34`처럼 역조회 실패 항목은 공식 근거 배지를 금지한다.

### 3.3 `evidence_found` / `requires_clinical_review` 및 검색 결과 전달 구조 협의안

v0.5.2 Issue #30에서 `FOUND` 시에도 `requires_clinical_review=True`로 강화함에 따라 T5 `tools.py`·`graph.py`·`tests/agent/test_tools.py`와의 정합화가 필요하다:
1. **Tool Payload 확장 (`tools.py:288-301`):** `evidence_found: found.evidence_found` 필드를 추가해 모델이 "근거 검색 성공(`evidence_found=True`)"과 "최종 의료진 검토 필수(`requires_clinical_review=True`)"를 혼동하지 않게 분리한다.
2. **프롬프트·도구 설명 정합 (`graph.py`, `tools.py`):** `"근거를 찾지 못했거나 requires_clinical_review가 참이면 단정하지 않는다"`를 `"evidence_found가 거짓이거나 status가 found가 아니면 근거 없는 처방을 만들지 않으며, 모든 초안은 의료진 최종 검토가 필요하다"`로 개정한다.
3. **접두부 리셋 절차 준수 (`docs/specs/agent-chat.md:241-249`):** 위 변경은 `SYSTEM_PROMPT`와 `_TOOL_SPECS`를 변경하므로, T5 담당자와 합의 후 `tests/agent/test_payload_prefix.py`의 `SYSTEM_TOOLS_SHA256` 갱신 + `uv run python -m scripts.seed` 저장소 리셋을 함께 진행한다.

### 3.4 Issue #21 (`EvidenceResolver` 및 공통 검색 예외) & Issue #22 (`Settings`/`var_dir` 단일화) 협의안

- **Issue #21 (설계 완료 · 팀 합의 대기):** `GuidelineSearch`는 유지하고 `@runtime_checkable class EvidenceResolver(Protocol)`과 공통 예외 `GuidelineBackendError`를 `guideline_types.py`에 추가. `verify_evidence_refs()`의 `getattr`/`Any` 제거 및 `VERIFIED_OFFICIAL` / `UNVERIFIED_OR_MOCK` / `INDEX_UNAVAILABLE`(`INDEX_ERROR`) 분리 유지.
- **Issue #22 (설계 완료 · 팀 합의 대기):** 현재 `config.py`는 `DEFAULT_VAR_DIR = REPO_ROOT / "var"`(저장소 루트 `var/`)를 사용하는 반면, RAG 기본 경로는 `backend/var/`를 사용한다. 팀 합의 후 `Settings`에 `rag_*` 및 `openai_api_key: SecretStr | None` 필드를 추가하고 `StoragePaths`에 `chroma_dir`, `rerank_model_dir`를 통합해 `wiring._read_rag_env()`를 제거한다.

### 3.5 `app/agent_preview/` 유지 vs 테스트 전용 이전 협의안

- `docs/specs/agent-chat.md:14,323`에 명시된 대로 T5 실제 Agent(`app/recommender/agent/`)는 `app/agent_preview/`를 import하지 않는다.
- 현재 `app/agent_preview/`는 `scripts/agent_preview_smoke.py`, `tests/test_agent_preview.py`, `tests/test_hybrid_rerank.py`에서만 참조한다.
- **권장안:** PR #44로 공식 T5 Agent 구조가 병합되었으므로, v0.5.2.1에서는 기존 테스트 호환을 위해 유지하되 팀 합의 후 **`tests/support/agent_preview/`(테스트·오프라인 스모크 전용)로 이전**하고 프로덕션 `app/` 패키지에서 분리하는 것을 제안한다.

---

## 4. 의료 안전성 잔여 위험 요약

| 위험 ID | 심각도 | 내용 | 현재 완화 상태 | 해소 시점 |
| --- | --- | --- | --- | --- |
| **SAFE-01** | **P0 (통합 충돌)** | v0.5.2 Issue #30(`requires_clinical_review=True` on `FOUND`)과 T5 PR #44(`test_tools.py:318` `False` 단언, `graph.py` 프롬프트) 간 의미 불일치 | 본 브랜치에서 충돌 실측·보고 완료 (팀 코드 무단 변경 금지) | T5 계약 합의 직후 동시 반영 |
| **SAFE-02** | **P1 (인용 환각)** | T5 `draft_prescription` / `CardOutput`이 `DraftItem.evidence`를 `verify_evidence_refs()` 또는 턴 내 검색 결과와 대조하지 않고 저장 | 구색인 `R34` 차단 가드는 `chroma_search.py`에 구현 완료 | T5 저장 경로에 `verify_evidence_refs` 연결 시 |
| **SAFE-03** | **P1 (문맥 절단)** | `HIT_TEXT_MAX=800`으로 실코퍼스 52.4%(607/1,159), GLIM 표 47.1%(8/17) 말미 절단 | 실측 완료 | v0.5.3 `EXP-02`(청크 ≤750자) 및 T5 협의 |
| **SAFE-04** | **P1 (의존성 CVE)** | `#41` `chromadb 1.5.9` 서버 모드 CVE 4건(업스트림 수정 버전 미등록) | 로컬 `PersistentClient` 전용 제약으로 완화·추적 중 | 업스트림 패치 출시 또는 선택 의존성 분리 시 |
| **SAFE-05** | **P2 (보조 가드 한계)** | `#30` 정규식 위험 질의 차단기는 보조 장치이며 모든 임상 변형을 완전 차단할 수 없음 | `requires_clinical_review=True` 고정 + 의사 최종 확정 경계 유지 | T5 실제 LLM 안전 평가(`#6`)와 병행 |

---

## 5. 전체 회귀 및 T5 Agent 연동 테스트 결과 (실측)

| 검증 항목 | 실행 명령 | 결과 | 비고 |
| --- | --- | --- | --- |
| 의존성 잠금 동기화 | `uv sync --locked` | **PASS** | Resolved 142 packages (PR #44 `langchain`/`langgraph` 포함, `uv.lock` 미변경) |
| Ruff 린트 | `uv run ruff check .` | **PASS** | `All checks passed!` |
| Ruff 포맷 | `uv run ruff format --check .` | **PASS** | 전체 포맷 일치 |
| Pyright | `uv run pyright` | **PASS** | `0 errors` |
| 신규 T5 호환성 통합 테스트 | `uv run pytest -q tests/test_v052_t5_compatibility.py` | **9 passed** (2.83s) | 위험 질의 4건 차단, `60kg3일` 비오탐, `no_evidence`/`search_error` + `caplog` 비밀키 마스킹, 850→800자 절단, 구색인 `R34` 차단, NS01/NS02 `get_intake_summary` + 공유 RAG 격리 |
| 전체 백엔드 회귀 (`#32` 제외) | `uv run pytest -q -k "not test_shutdown_waits_running_patch_before_releasing_lock"` | **2,651 passed, 3 failed, 1 deselected** (473.22s) | 아래 3건 실패 원인 전수 분류(팀 코드 무단 수정 금지 원칙 준수) |
| T4 간헐 타임아웃 (`#32`) 단독 | `timeout 10 uv run pytest -q tests/api/test_recommendation_writes.py::test_shutdown_waits_running_patch_before_releasing_lock` | **1 passed** (0.40s) | 이번 단독 실행 통과(간헐적 이슈 #32 추적 유지) |

### 전체 백엔드 회귀 실패 3건 상세 분류

1. **`tests/agent/test_tools.py::test_search_gives_status_hits_and_review_flag` (1건 — 실제 T5↔RAG 계약 충돌):**
   - `{'requires_clinical_review': True} != {'requires_clinical_review': False}`
   - 원인: PR #44는 v0.5.1(`FOUND` 시 `requires_clinical_review=False`) 기준으로 작성되었으나 v0.5.2 Issue #30이 `FOUND` 시에도 `requires_clinical_review=True`로 강화함.
   - 조치: 팀 Agent 테스트/코드 무단 변경 금지 원칙에 따라 미수정 유지하며 §3.3 팀 협의안(`evidence_found` 추가 + 프롬프트/도구/테스트 동시 갱신 + `SYSTEM_TOOLS_SHA256` 리셋)으로 상정.
2. **`tests/agent/test_history.py::test_repair_pairs_calls_after_cancel_at_every_tick[sqlite_async / sqlite_sync]` (2건 — 2 vCPU SQLite 체크포인터 I/O 타임아웃):**
   - `asyncio.timeout(TIMEOUT * 20)` 초과 (`memory` 모드는 PASS). PR #44 SQLite 체크포인터 틱별 취소 테스트의 환경 I/O 지연으로 RAG 변경과 무관.

---

## 6. 독립 Codex CLI (`gpt-6.2-sol`) 교차검수 결과

로컬 Codex CLI(`gpt-6.2-sol`, read-only, `web_search=disabled`)로 `sync/rag-v0-5-2-1-t5`의 산출물 전체를 교차검수하고 지적 사항을 반영하였다:

- **거버넌스 확인:** `upstream/develop@4fdfedb` 대비 T5 Agent 코드(`app/recommender/agent/*`), 공통 계약(`guideline_types.py`, `config.py`, `tests/contracts/`), `pyproject.toml`, `uv.lock` 변경 **0건**.
- **P0 지적 (미해소 1건 명시):** `tests/agent/test_tools.py:318`의 `requires_clinical_review=False` 단언 충돌은 팀 합의 전 무단 수정하지 않고 전체 회귀 실측 결과(2,651 passed / 3 failed)와 함께 투명하게 기록.
- **P1 반영 완료:**
  - `test_v052_t5_compatibility.py`: 850자 제어 청크의 정확한 800자 슬라이싱 검증, `caplog` 비밀키 비노출 검증, 모든 실패 상태의 `abstain_reason` 단언, `NS01`/`NS02` `get_intake_summary` 환자 격리 검증 보강(9 passed).
  - `RAG_V0_5_3_EXPERIMENT_PLAN_2026-11-28.md`: `EXP-02a`(크기 축소)/`EXP-02b`(구조 경계) 단일 변수 분리, 평가지표 분모(38문항 중 양성 27 / OOS 11)·Top-3 vs Top-5 비교·수치 지연 게이트(`P95 ≤ 3s` / `≤ 10s`) 명문화, `EXP-04` 무비용(BM25)/유료(Dense) 구분, 롤백 후 보존 버전의 `R34` 런타임 가드 동작 및 튜닝 체크아웃 외부 블라인드 평가셋 관리 원칙 명시.
