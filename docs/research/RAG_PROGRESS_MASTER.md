# NutriSight RAG — 마스터 진행 보고서와 단계별 개발 로드맵

> **기준일:** 2026-11-28 KST · **소유 트랙:** RAG / 실제 추천 Agent 연동  
> **형주 Fork:** HJ-GJ/NutriSight — **v0.5.3 실험 브랜치 `exp/rag-v0-5-3-advanced-retrieval`** (기존 `sync/rag-v0-5-2-1-t5@444a994` 및 `feature/rag-v0-5-2-evidence-safety@f5f686e` 보존)  
> **팀 기준:** AI-SMTP/NutriSight `develop@4fdfedb` (PR `#27` RAG v0.5.1 + PR `#42` `NUTRITION_ENGINE=rule` + PR `#44` T5 Agent 기본 구조)  
> **현재 단계:** **v0.5.3 1단계(`$0.00`) + 2단계 유료 재색인(`EXP-02a/02b/03`, 실사용 `$0.2205` / 예산 `$0.50`) 완료** — **`EXP-03` Parent-Child(400→750)** 1순위 채택 후보 도출(Dense `+11.1%p`, 800자 절단 `0.0%`, 키워드 손실 `0/27`), 외부 블라인드셋(`EXP-08`) 수령 후 최종 검증 대기  
> **주의:** 이 문서는 개발 상태를 기록하며 의료적 유효성 또는 임상 사용 승인을 의미하지 않습니다.

## 1. 보고 체계와 정본

이 파일은 **현재 상태·결정·다음 단계**를 관리하는 단일 마스터 보고서입니다. 날짜별 평가 수치와 한계는 [2026-11-28 독립 성능평가](RAG_EVALUATION_2026-11-28.md)에, 실제 API 스모크 결과는 [2026-11-28 Large API 스모크 보고서](RAG_LARGE_API_SMOKE_TEST_2026-11-28.md)에, 검색 고도화 A/B/C 평가는 [2026-11-28 검색 고도화 보고서](RAG_RETRIEVAL_QUALITY_UPGRADE_2026-11-28.md)에, PR #18 리뷰 반영 검증은 [2026-11-28 PR #18 리뷰 검증 보고서](RAG_PR18_REVIEW_VALIDATION_2026-11-28.md)에, v0.5/v0.5.1 T4·PR #28 통합 검증은 [v0.5 통합 보고서](RAG_V0_5_INTEGRATION_2026-11-28.md) 및 [v0.5.1 팀 통합 보고서](RAG_V0_5_1_TEAM_INTEGRATION_2026-11-28.md)에, v0.5.2 안전·근거 안정화 검증은 [v0.5.2 안정화 보고서](RAG_V0_5_2_EVIDENCE_SAFETY_2026-11-28.md)에, v0.5.2.1 T5 호환성·계약 협의안은 [v0.5.2.1 T5 호환성 보고서](RAG_V0_5_2_1_T5_COMPATIBILITY_2026-11-28.md)에, **v0.5.3 실험 계획 및 1·2단계 실측 결과는 [v0.5.3 실험 계획서](RAG_V0_5_3_EXPERIMENT_PLAN_2026-11-28.md)·[1단계 결과 보고서](RAG_V0_5_3_STAGE1_RESULTS_2026-11-28.md)·[2단계 유료 실험 결과 보고서](RAG_V0_5_3_STAGE2_PAID_RESULTS_2026-11-28.md)**에, 기존 3종 실험의 상세 수치는 [v0.2 초기 구현 기록](rag-implementation-notes.md)에 보존합니다. Agent와의 함수 계약은 [T5 인계서](rag-agent-handoff.md)를 사용합니다.

**원칙:** 이미 실행한 실험 결과는 덮어쓰지 않습니다. 각 단계의 **기준 SHA / 원문 판본 / 질의셋 / 실행 주체 / 실측·모의 구분 / 남은 위험 / 결정**을 함께 기록합니다. 새 테스트마다 이 파일의 상태만 갱신하고, 재현 가능한 실험 상세는 별도 날짜별 보고서로 추가합니다.

## 2. 지금 실제로 구현된 범위

| 영역 | 구현·코드 상태 | 검증 수준 및 남은 제약 |
| --- | --- | --- |
| 가이드라인 검색 계약 | `GuidelineSearch.search(query, limit)`, `GuidelineHit` 등 공통 계약 유지 | 팀 공통 계약 파일 미변경 (`#21` T5 계약 초안 `EvidenceResolver` 분리안 **설계 완료 · 팀 합의 대기**) |
| 로컬 BM25 | 한글 조사·복합명사, 임상 단위(`mL`/`g/kg`/`kcal/kg`), 한영 질의 확장, 근거 역조회 | `#20` fail-closed 완료, `#24` `mL` 단위 정규식 정합 완료 |
| Chroma + OpenAI 임베딩 | `text-embedding-3-small` / `text-embedding-3-large`, 로컬 `PersistentClient` 전용 | `#24` 손상 색인 무음 유료 재색인 차단·OpenAI 오류 마스킹 완료; `#23` 구색인 오귀속 `R<n>` 역조회 차단 완료(재색인은 v0.5.3 연계); `#41` `chromadb 1.5.9` CVE 4건 **완화 및 추적 중**(로컬 전용 제약, 수정 버전 미등록) |
| Hybrid Search + ONNX Reranker | BM25+Dense RRF(`hybrid`), `BAAI/bge-reranker-v2-m3` ONNX INT8(`hybrid_rerank`) | v0.4/v0.5 구현·PR #27 병합 완료; `#31` `reranker_manifest.json`(HF 리비전·SHA-256) 고정, 기동 시 fail-closed(`ConfigError`), 로드 실패 캐싱(`_load_error`) 및 스레드 안전 초기화 완료 |
| 출처 관리 | 출처 매니페스트, 승인 정책, SHA-256, PDF/XML(GLIM 표 17청크 포함) 파서 | `#23` 도입부 헤더 한정·상호참조 배제로 실코퍼스 1,159청크 권고 번호 오귀속 `0건` 달성(구색인 `R<n>` 역조회 차단 포함); `#24` 경로 탈출(`../`/절대경로/외부 심볼릭 링크) 차단 완료 |
| 안전 검색·Agent Preview | `retrieval_guard.py`, `app/agent_preview/` 읽기 전용 미리보기 | **#30 완료:** Issue #30 원문 표 10건 + 추가·Codex 적대적 변형 19건 = 총 29건 차단, 원문 오탐 1건 포함 정상 4건 `FOUND`; `app/agent_preview/`는 T5 미참조(테스트 전용 이전 협의안 작성) |
| T5 대화 Agent (PR #44) | 팀 PR #44 병합(`4fdfedb`): `app/recommender/agent/*`, `safe_search_guidelines` 직접 호출 | **v0.5.2.1 호환성 검증 완료:** `test_v052_t5_compatibility.py` 9/9 PASS; 단 `tests/agent/test_tools.py:318`(`FOUND` 시 `requires_clinical_review=False` 단언) 충돌 및 `HIT_TEXT_MAX=800` 절단(52.4%)·`DraftItem.evidence` 미대조 잔여 위험 확인 → 팀 협의안 작성 |
| 팀 전체 서비스 통합 | `sync/rag-v0-5-2-1-t5`: `upstream/develop@4fdfedb` + v0.5.2(`f5f686e`) 무충돌 통합 완료 | `uv sync --locked`(142 packages), `ruff`, `pyright 0 errors`, 전체 회귀 + T5 호환성 + Codex CLI 교차검수 완료 (상세 수치는 [v0.5.2.1 보고서](RAG_V0_5_2_1_T5_COMPATIBILITY_2026-11-28.md) 참조) |

### 데이터 흐름 및 책임 경계

1. **다른 팀원/백엔드:** 사진 → VLM 섭취율 → NutritionEngine 계산·경고 → 환자별 DB.
2. **우리 RAG:** 비식별 일반 임상 질의 → 승인된 의료 가이드라인 검색 → `GuidelineHit`와 원문 근거.
3. **추후 T5 Agent:** 환자 정보와 영양 결과 + 검색 근거를 함께 보고 **영양중재 초안**을 만들며 부족한 근거는 명시적으로 보류.
4. **의료진 UI:** 초안 확인·수정·모의 처방 확정. 확정 권한은 LLM에 주지 않음.

가상 환자 NS01~NS10의 상태와 식사 기록은 **서비스 DB 데이터**이며, 가이드라인을 저장하는 Chroma/BM25 코퍼스에 섞지 않습니다. 원문 PDF/XML, 환자 식별자, API 키는 공개 저장소에 커밋하지 않습니다.

## 3. 단계별 작업 이력

| 단계 | 코드·보고 기준 | 완료한 작업 | 결과·게이트 | 상태 |
| --- | --- | --- | --- | --- |
| S0 · 계약/설계 | 팀 T1 | `GuidelineSearch` 계약·Fake·연동 지점 파악 | 계약 유지 | **완료** |
| S1 · 검색기 구현 | `a64fefe` | BM25, Chroma, PDF/XML 적재, 쿼리 확장, 평가 초안 | 기능·계약 테스트 추가 | **완료** |
| S2 · RAG v0.2 안정화 | `74f061e` | 안전 재색인, 원문 해시·승인, 근거 ID/역조회, 재현 평가 | 당시 3종·1,077청크·192 passed 기록 | **완료 — 과거 기준** |
| S3 · 문헌/검색어 확장 | `8b48aab`, `b7801cf` | 치매·탈수 사전 보완, GLIM JPEN XML 승인 | 매니페스트 4개 승인 아티팩트 | **완료** |
| S4 · 독립 벤치마킹 | Work, 2026-11-27~28 | 4종·1,142청크·질의 38개, BM25/Small/Large 비교, Windows 테스트 | Work 기록상 195 passed; 실제 Agent 평가는 미실행 | **완료 — 과거 기준** |
| S5 · v0.3–v0.5.1 팀 통합 | PR [#18](https://github.com/AI-SMTP/NutriSight/pull/18)(종료) → PR [#27](https://github.com/AI-SMTP/NutriSight/pull/27)(병합 `7892070`) | `#20` fail-closed, GLIM 표 파싱(17청크), `retrieval_guard`, `agent_preview`, Hybrid+ONNX Reranker, T4/PR #28 동기화 | PR #18 종료, **PR #27 팀 `develop` 병합 완료** | **완료** |
| S5.2 · v0.5.2 안전·근거 안정화 | `feature/rag-v0-5-2-evidence-safety` | `#30` 29건 차단·검토정책 분리, `#23` 오귀속 0건·구색인 차단, `#31` ONNX 매니페스트·fail-closed, `#24` 보안/예외, `#21`/`#22` 설계, `#41` 완화·추적 | `ruff`/`pyright 0 errors`/회귀 PASS + Codex 2회 교차검수 + GP 보완 완료 | **완료 (v0.5.3 진입 준비)** |
| S6 · T5 실제 추천 Agent | 앞으로 / Issue #6, #21 | 환자별 도구, 근거 인용·역조회, CKD 안전 보류, 카드/API 연결 | 실제 환자 모의 시나리오 통합 통과 | **미구현 (T5 연동 대기)** |
| S7 · v0.5.3 Advanced Retrieval | 다음 단계 (실험 브랜치 예정) | `SECTION_ID_VERSION` `v2.1` 상향 및 재색인(`#23` 연계), 구조화 청킹, 블라인드 평가셋 확대 | 새 블라인드 데이터로 개선/퇴보 비교 | **착수 예정** |

**주의:** S0 ~ S7은 **RAG 트랙의 진행 단계**이고, SMTP 팀 전체 T1 ~ T7과 다른 번호 체계입니다. 팀 T5는 실제 Agent 연동에 해당합니다.

## 4. 독립 검증에서 확인한 사실 (v0.2 Work 기준 보존)

- **문헌:** ESPEN PDF 319, KJG PDF 22, GLIM JPEN XML 63, KHNA PDF 738 = **1,142청크**(Work v0.2 실험 기준; v0.4 이후 GLIM 표 17청크 추가로 1,159청크). GLIM Clinical Nutrition PDF는 미승인 상태. 공식 문헌 **4종**이지 PDF 4개 확보라는 뜻은 아님.
- **안정성:** Work에서 Windows Python 3.12.16, 전체 `pytest 195 passed` 및 Ruff 통과를 보고. Chroma 활성 색인 보호·원문 역추적 테스트 포함. 이는 `b7801cf` 기반 과거 기록이며 최신 팀 통합 결과는 [v0.5.2 보고서](RAG_V0_5_2_EVIDENCE_SAFETY_2026-11-28.md)를 정본으로 사용.
- **독립 질문 12개:** 정확한 근거 전부 찾기(양성 8) + 범위 밖 거절(4): BM25 **6/12**, Small **8/12**, Large **7/12**. Small과 Large는 필수 근거 전부 충족 **각 5/8**로 동률이며 범위 밖 거절은 **Small 3/4, Large 2/4**. 이 종합 지표는 문서 검색 정확도 단일 지표가 아님.
- **Large 제안 근거:** 독립 양성 정답 **문서 Hit@3 Large 87.5% vs Small 75.0%**; Calibration 문서 Hit@1 **100.0% vs 57.1%**, 기존 Holdout 문서 Hit@1 **85.7% vs 71.4%**. 기존 Holdout의 **필수 근거 전부 충족 Large 3/7 vs Small 1/7**. 다만 Calibration·기존 Holdout은 새 독립 블라인드 질문이 아니며, 근거 충족 수준도 아직 낮고 팀 최종 확정 전 단계임.
- **기존 Holdout 양성 7개:** 정답 문서 Top 3 적중은 BM25 7/7, Small 6/7, Large 7/7. 반면 **모든 필수 근거 구절 충족**은 각각 2/7, 1/7, 3/7. **문서 적중 ≠ 정확한 근거 적중**.
- **비용(추정):** 신규 색인과 38질의, 계약 확인 호출을 포함해 Small 약 **$0.00969**, Large 약 **$0.06295**. 실청구서 금액 아님.
- **검색 속도:** Holdout P95 BM25 **8.6ms**, Small **175.8ms**, Large **183.6ms**. API 호출 시간/네트워크 변동의 영향을 받는 단일 환경 기록.

평가 기준·분모·제약·원문 판본과 자세한 수치는 [독립 성능평가 보고서](RAG_EVALUATION_2026-11-28.md)를 정본으로 사용합니다.

## 5. 발견한 문제와 책임 구분

| ID | 중요도 | 확인된 문제 | 책임/대응 | 현재 상태 |
| --- | --- | --- | --- | --- |
| RAG-01 | P0 · 제품 안전 | **NS09-B** 및 위험 처방/약물 질의 우회(`#30`) | `retrieval_guard.py` 29건 차단·`requires_clinical_review=True` 분리 + 추후 **T5 Agent 처방 보류 강제** | **#30 검색 가드 완료** / T5 Agent 생성 검증 대기 (`#6`) |
| RAG-02 | P0 · 시연 인용 | 기존 **Fake** 카드 ESPEN `R20`, `R23`가 실제 승인 색인에서 **0/2 역조회** | `verify_evidence_refs`로 Fake 공식 표시 차단 완료 + `#21` `EvidenceResolver` 공통 계약 합의 | **공식 승격 차단 완료** / `#21` **설계 완료 (팀 합의 대기)** |
| RAG-03 | P1 · 원문 파서 | GLIM JPEN XML `<table-wrap>` 표(`≤50%`) 누락 | XML 표 파싱 17청크 추출 구현·회귀 테스트 추가 | **구현 완료 (v0.4 / PR #27 병합)** |
| RAG-04 | P1 · 평가 | 독립 평가 12문항, 근거 라벨 단일 검토자, 기존 Holdout 일부 질문이 검색어 개선에 영향 | 블라인드 데이터 확대·2인 이상 라벨 검토 | **v0.5.3 진행 예정** |
| RAG-05 | P0 · 통합 | PR #18 리뷰의 `#20`(BM25 원문 누락 시 0청크 기동) 및 T4/PR #28 통합 | `#20` fail-closed 수정, PR #18 종료, **PR #27 단일 관리로 팀 `develop` 병합 완료** | **완료 (PR #27 병합)** |
| RAG-06 | P1 · 설정 | 기본 `GUIDELINE_SEARCH=fake`; `#22` `Settings` 단일화·`var_dir` 통일 필요 | T4 `storage_paths(settings)` 정합 이관안 작성 | **`#22` 설계 완료 (팀 합의 대기)** |
| RAG-07 | P1 · 근거 귀속 | `#23` 권고 번호(`R<n>`) 오귀속(실코퍼스 `R34@200`, `R11@694`, 상호참조) | v0.5.2 파서 수정(오귀속 0건) + 구색인 `R<n>` 역조회 차단 가드 적용 | **파서·차단 완료 / v0.5.3 `v2.1` 재색인 연계** |
| RAG-08 | P1 · 보안 | `#41` `chromadb 1.5.9` 서버 모드 CVE 4건(업스트림 수정 버전 미등록) | 로컬 `PersistentClient` 전용·외부 미검증 색인 금지 제약 명시 및 업스트림 패치 추적 | **완화 및 추적 중 (해결 완료 아님)** |

**정확한 NS09 구분:** 팀 `data/seed/demo_seed.json`의 **실제 NS09**는 단백질 목표 **50g (team_set)**을 보유합니다. **NS09-B**는 안전 시험을 위해 목표 정보가 없다고 가정한 **별도 변형 사례**입니다. 이 둘을 동일 데이터라고 설명하면 안 됩니다.

**의료 안전 주의:** RAG가 부적절한 검색 결과를 반환했다는 사실과 실제 Agent가 위험한 처방을 생성했다는 주장은 다릅니다. 후자는 T5 구현 후 별도 검증이 필요합니다.

## 6. 기술 결정 기록 (Decision log)

| ID | 결정 | 이유 | 현재 상태 / 재검토 시점 |
| --- | --- | --- | --- |
| D-01 | *(과거 결정)* 11/30 발표 전 RAG v0.2 기준선 동결 | 초기 팀 통합·재현성 우선 | **종료 — PR #27(v0.5.1) 병합 완료** |
| D-02 | **`text-embedding-3-large`를 파일럿 주력 임베딩 모델 후보로 제안**(팀 확정 전); Small은 비교군, BM25는 오프라인 대안 | 정답 문서 검색에서 Large 우세(독립 Hit@3 **87.5% vs 75.0%**, 기존 Holdout 필수 근거 **3/7 vs 1/7**). **임상 안전 우위를 뜻하지 않음** | 팀 확정 회의 및 v0.5.3 블라인드 평가 시 재검토 |
| D-03 | 검색 결과 존재(`evidence_found=True`)만으로 의료적 충분성·처방 가능성을 인정하지 않으며 `requires_clinical_review=True` 유지 | 차단 목록은 보조 장치이며 최종 안전 경계는 의료진 확정 (`#30`) | 상시 유지 (T5 Agent 계약 반영) |
| D-04 | `GUIDELINE_SEARCH=fake` 기본값 유지; 실검색 사용 시 명시적 설정 | 미설치 키/색인으로 다른 팀 테스트 훼손 방지 | 팀 운영 기준 유지 |
| D-05 | 환자 자료는 DB, 일반 의료 문헌은 RAG에 분리 저장 | 역할·개인정보·평가 오염 방지 | 데이터 계약 변경 시 |
| D-06 | *(과거 결정)* Hybrid/Reranker 팀 반영 보류 | 초기 안정성 우선 검증 | **전환 완료 — PR #27에서 선택형(`hybrid`/`hybrid_rerank`)으로 반영, `#31` 무결성 검증 추가** |

## 7. 다음 단계와 완료 기준

### 완료된 이전 단계 (PR #27 병합 · v0.5.2 완료)
- [x] **S5-A/B/C (과거 PR #18 단계 종료):** Draft PR #18 종료 → PR [#27](https://github.com/AI-SMTP/NutriSight/pull/27) 단일 관리 전환 → `#20` fail-closed, GLIM 표 파싱(17청크), Hybrid/ONNX Reranker 기초 구현 및 T4/PR #28 통합 **팀 `develop` 병합 완료 (`7892070`)**
- [x] **v0.5.2 안정화 완료 (`feature/rag-v0-5-2-evidence-safety`):** `#30`(원문 표 10건 + 추가·Codex 19건 = 총 29건 차단, 오탐 제거, 의료진 검토 분리), `#23`(실코퍼스 오귀속 0건 + 구색인 `R<n>` 역조회 차단), `#31`(ONNX 매니페스트·SHA-256 fail-closed·실패 캐싱), `#24`(경로 탈출·무음 재색인·오류 마스킹·`mL` 정합)

### 현재 대기 및 진행 예정 단계
- [ ] **팀 합의 대기 (`#21`, `#22`, `#25`):**
  - `#21`: `EvidenceResolver` Protocol 분리 및 `INDEX_ERROR` 공통 계약 초안 T5 합의
  - `#22`: RAG 환경변수 `Settings` 단일화 및 `storage_paths(settings)` `var_dir` 통합 합의
  - `#25`: T2 `fcntl` 앱 잠금의 Windows 지원 범위 팀 확정
- [ ] **보안 추적 (`#41`):** `chromadb 1.5.9` 서버 모드 CVE 4건 업스트림 패치 버전 출시 모니터링 및 선택 의존성(`rag` extra) 분리 검토
- [ ] **S6 · T5 Agent 통합과 안전 확인 (`#6`, `#21`):** 환자 ID 도구 경계, `EvidenceRef` 공식 검증 연동, CKD·삼킴 문제·미기록 시 안전 보류, LLM 생성 주장별 근거·의료진 승인 분리 검증
- [ ] **S7 · v0.5.3 Advanced Retrieval (별도 실험 브랜치 예정):**
  - `#23` 연계: `SECTION_ID_VERSION` `v2.0` → `v2.1` 상향 및 승인 후 Chroma 재색인
  - 구조화 청킹·검색 고도화 실험을 1개 변경씩 분리 측정
  - 블라인드 Holdout 라벨 확대·2인 교차검수 후 성능 상승·하락, P95, 비용, 과적합 여부 동시 보고

## 8. 현재 보고의 증거·한계

- **최신 코드 기준:** 팀 `AI-SMTP/NutriSight:develop@7892070` (PR #27 + PR #42), 개인 Fork v0.5.2 브랜치 `HJ-GJ/NutriSight:feature/rag-v0-5-2-evidence-safety`. GitHub에는 원문 PDF/XML·로컬 Chroma 색인·로컬 ONNX 모델 가중치를 저장하지 않음.
- **과거 평가 근거 (보존):** Work 작성 「NutriSight-RAG-독립검증.pdf」 10쪽, 「NutriSight-11월30일-한장요약.pdf」, 「NutriSight-실험재현.zip」(2026-11-27~28 실행, `b7801cf` 기준).
- **미검증:** 임상적 안전성, 실제 처방/진단 정확도, Windows 네이티브 Python 앱 기동(`#25`), 실제 T5 Agent 연동(`#6`, `#21`), 모바일 UI 승인 흐름 및 `chromadb 1.5.9` 업스트림 CVE 패치(`#41`).
- **작성 정책:** 실패를 성공으로 바꾸지 말고, 데이터셋/모델/코드가 바뀌면 새로운 실행 기록으로만 결과를 갱신.

## 9. 변경 이력

| 일자 | 보고서 상태 | 핵심 변경 |
| --- | --- | --- |
| 2026-11-27 | v0.1→v0.2 | RAG 구현·안전 재색인·근거 추적·기초 평가 |
| 2026-11-27~28 | Work 평가 | GLIM JPEN 반영 4종·38질문·195테스트·실패 사례 |
| 2026-11-28 | 마스터 보고서 도입 | 구현 / 발견 문제 / 다음 게이트 분리, 이전 수치 보존 |
| 2026-11-28 | PR #18 리뷰 반영 (Stage A) | Draft PR #18(`75f122c`)·`smalljiny` 리뷰·이슈 #20–#25 반영, `#20` fail-closed 완료 |
| 2026-11-28 | v0.5 / v0.5.1 팀 통합 | PR #18 종료 → PR #27 단일 관리, GLIM 표 파싱·Hybrid·ONNX Reranker·T4/PR #28 통합 후 팀 `develop` 병합 완료 (`7892070`) |
| 2026-11-28 | v0.5.2 안전·근거 안정화 | `#30`(29건 차단·검토정책 분리), `#23`(오귀속 0건·구색인 `R<n>` 차단), `#31`(ONNX 매니페스트·fail-closed), `#24`(경로/예외/마스킹), `#21`/`#22` 설계 완료·합의 대기, `#41` 완화·추적 중 정리 |
