# NutriSight RAG — 버전별 문서 허브

> 정리일: **2026-11-30 KST** · 기준 저장소: `HJ-GJ/NutriSight` (Upstream `AI-SMTP/NutriSight@4fdfedb`)  
> 작업 브랜치: `exp/rag-v0-5-6-local-context-retrieval` (기준: `exp/rag-v0-5-5-multilingual-retrieval@bb43143`)

본 디렉터리는 NutriSight RAG(T2)의 현재 상태, 버전별 패치노트, 로드맵, 실험 계획·결과, T5 Agent 인계 문서 및 과거 아카이브를 **단일 진입점**으로 관리합니다.  
원문 출처 메타데이터([`docs/research/rag-sources/`](../rag-sources/README.md)) 및 팀 공용 문서([`docs/research/README.md`](../README.md))는 기존 경로를 그대로 유지합니다.

---

## 1. 빠른 탐색 (단일 진실 원천)

| 순서 | 문서 | 용도 |
| --- | --- | --- |
| 1 | [CURRENT.md](CURRENT.md) | **현재 상태 요약** — 최신 기준 SHA, v0.5.6/v0.5.5/v0.5.4/v0.5.3 실측 결과, 누적 API 비용, 미해결 항목 |
| 2 | [CHANGELOG.md](CHANGELOG.md) | **버전별 패치노트** — `v0.2`부터 `v0.5.6`까지 변경·검증·결정 이력 |
| 3 | [ROADMAP.md](ROADMAP.md) | **개발 로드맵** — 외부 GP 블라인드 평가 및 프로덕션 모듈화 계획 |
| 4 | [current/v0.5.6/](current/v0.5.6/RAG_V0_5_6_FINAL_REPORT.md) | **최신 v0.5.6 Local Context-Aware Retrieval 보고서 (EXP-24~31)** |
| 5 | [current/v0.5.5/](current/v0.5.5/RAG_V0_5_5_FINAL_REPORT.md) | **직전 v0.5.5 Multilingual Retrieval 보고서 (EXP-17~23)** |
| 6 | [current/v0.5.4/](current/v0.5.4/RAG_V0_5_4_FINAL_REPORT.md) | **v0.5.4 Evidence Quality Upgrade 보고서 (EXP-09~16)** |
| 7 | [current/v0.5.3/](current/v0.5.3/RAG_V0_5_3_STAGE2_PAID_RESULTS_2026-11-28.md) | **v0.5.3 Advanced Retrieval 1·2단계 및 EXP-08 결과 보고서** |
| 8 | [handoff/](handoff/rag-agent-handoff.md) | **T5 Agent 연동 인계 자료** (계약, 안전 경계, Preview/Fast Handoff) |

---

## 2. 문서 구조 및 아카이브 매핑

### 현재 활성 연구 (`current/v0.5.6/`)
- [RAG_V0_5_6_RESEARCH_PLAN.md](current/v0.5.6/RAG_V0_5_6_RESEARCH_PLAN.md) — v0.5.6 결합 연구 계획, 경계 및 도전 목표
- [EXP24_BASELINE_CONTRACT.md](current/v0.5.6/EXP24_BASELINE_CONTRACT.md) — EXP-24 4대 기준선 100% 재현 및 원문 위치+스팬 공통 평가 규격
- [EXP25_PARENT_CHILD_LOCAL.md](current/v0.5.6/EXP25_PARENT_CHILD_LOCAL.md) — EXP-25 Parent-Child(`400/80→≤750`) + 로컬 ONNX 통합(`>800자=0%`)
- [EXP26_ABLATION_STUDY.md](current/v0.5.6/EXP26_ABLATION_STUDY.md) — EXP-26 고정 `w=1:1, K=10` 5-Arm 통제 Ablation & 기여도 분해
- [EXP27_REGRESSION_RECOVERY.md](current/v0.5.6/EXP27_REGRESSION_RECOVERY.md) — EXP-27 `CM-15`/`NS09-A`·`CAL-06` 회귀 복구 및 실패 10건 전수 분석
- [EXP28_CHUNK_OPTIMIZATION.md](current/v0.5.6/EXP28_CHUNK_OPTIMIZATION.md) — EXP-28 `300/60`, `400/80`, `500/100` 청크 크기 비교(`400/80` 유지)
- [EXP29_RESOURCE_BENCHMARK.md](current/v0.5.6/EXP29_RESOURCE_BENCHMARK.md) — EXP-29 독립 서브프로세스 기반 `BGE-M3` vs `Arctic` `VmHWM`/지연 실측
- [EXP30_SAFETY_EVIDENCE_REGRESSION.md](current/v0.5.6/EXP30_SAFETY_EVIDENCE_REGRESSION.md) — EXP-30 OOS `11/11`, EXP-11 `20/20`·`0/16`, 인용·보수적 실패 상태 회귀 검증
- [EXP31_FROZEN_INDEPENDENT_EVAL.md](current/v0.5.6/EXP31_FROZEN_INDEPENDENT_EVAL.md) — EXP-31 후보 매니페스트 동결 및 외부 GP 블라인드 평가(`READY / NOT RUN`)
- [RAG_V0_5_6_FINAL_REPORT.md](current/v0.5.6/RAG_V0_5_6_FINAL_REPORT.md) — v0.5.6 최종 종합 판정 보고서

### 직전 연구 (`current/v0.5.5/`)
- [RAG_V0_5_5_RESEARCH_PLAN.md](current/v0.5.5/RAG_V0_5_5_RESEARCH_PLAN.md) — v0.5.5 다국어 검색·후보 품질 연구 계획 및 사전 목표·경계
- [EXP17_BASELINE_REPRODUCTION.md](current/v0.5.5/EXP17_BASELINE_REPRODUCTION.md) — EXP-17 v2.2 기준선 5대 지표 100% 재현 게이트
- [EXP18_QUERY_NORMALIZATION.md](current/v0.5.5/EXP18_QUERY_NORMALIZATION.md) — EXP-18 임상 질의 정규화 및 출처 추적 한영 매핑(`CM-01~23`)
- [EXP19_QUERY_DECOMPOSITION.md](current/v0.5.5/EXP19_QUERY_DECOMPOSITION.md) — EXP-19 통제 질의 분해(BM25 기각 vs 로컬 Dense `P5/P6` 고지연 트레이드오프)
- [EXP20_LOCAL_EMBEDDING_BENCHMARK.md](current/v0.5.5/EXP20_LOCAL_EMBEDDING_BENCHMARK.md) — EXP-20 `$0` 로컬 ONNX 다국어 임베딩 4종 실측 및 OOS 임계치 캘리브레이션
- [EXP21_CANDIDATE_OPTIMIZATION.md](current/v0.5.5/EXP21_CANDIDATE_OPTIMIZATION.md) — EXP-21 4모델 × 8구성 사전 고정 그리드 전수 비교(`bge_m3_int8 P4a/P3 Exact@3 17/27`)
- [EXP22_SAFETY_REGRESSION.md](current/v0.5.5/EXP22_SAFETY_REGRESSION.md) — EXP-22 안전 가드(`11/11`, `20/20`, `0/16`) 및 근거 역추적 무회귀 검증
- [EXP23_INDEPENDENT_EVAL_PROTOCOL.md](current/v0.5.5/EXP23_INDEPENDENT_EVAL_PROTOCOL.md) — EXP-23 외부 GP 블라인드 평가 프로토콜 및 드라이런(`외부 평가 NOT RUN`)
- [RAG_V0_5_5_FINAL_REPORT.md](current/v0.5.5/RAG_V0_5_5_FINAL_REPORT.md) — v0.5.5 최종 종합 판정 보고서 및 v0.5.6 로드맵

### 직전 연구 (`current/v0.5.4/`)
- [RAG_V0_5_4_RESEARCH_PLAN.md](current/v0.5.4/RAG_V0_5_4_RESEARCH_PLAN.md) — v0.5.4 Evidence Quality Upgrade 연구 계획 및 라이선스·예산 경계
- [EXP09_FAILURE_ANALYSIS.md](current/v0.5.4/EXP09_FAILURE_ANALYSIS.md) — EXP-09 기존 27문항 전수 실패 원인 분석표 및 우선순위
- [EXP10_EVIDENCE_INTEGRITY.md](current/v0.5.4/EXP10_EVIDENCE_INTEGRITY.md) — EXP-10 근거 무결성 감사 (Issue #23, 유일성·오귀속·역조회 vs 충실도 분리)
- [EXP11_GUARD_ROBUSTNESS.md](current/v0.5.4/EXP11_GUARD_ROBUSTNESS.md) — EXP-11 안전 가드 견고성 감사 (Issue #30 적대적 36건, `G-VAR-04` 우회 보완)
- [EXP12_15_OFFLINE_EXPERIMENTS.md](current/v0.5.4/EXP12_15_OFFLINE_EXPERIMENTS.md) — EXP-12~16 로컬 청킹(유료 `BLOCKED`), 다양성/MMR, 적응형 Top-K, 충실도 규격
- [RAG_V0_5_4_FINAL_REPORT.md](current/v0.5.4/RAG_V0_5_4_FINAL_REPORT.md) — v0.5.4 최종 종합 판정 보고서

### 직전 활성 실험 (`current/v0.5.3/`)
- [RAG_V0_5_3_EXPERIMENT_PLAN_2026-11-28.md](current/v0.5.3/RAG_V0_5_3_EXPERIMENT_PLAN_2026-11-28.md) — v0.5.3 Advanced Retrieval 실험 계획 및 예산·채택 기준
- [RAG_V0_5_3_STAGE1_RESULTS_2026-11-28.md](current/v0.5.3/RAG_V0_5_3_STAGE1_RESULTS_2026-11-28.md) — 1단계 무비용 실험 결과 (EXP-01, EXP-04 BM25, EXP-05, EXP-06, EXP-07)
- [RAG_V0_5_3_STAGE2_PAID_RESULTS_2026-11-28.md](current/v0.5.3/RAG_V0_5_3_STAGE2_PAID_RESULTS_2026-11-28.md) — 2단계 유료 실험 결과 (EXP-02a/02b, EXP-03 Parent-Child, 누적 비용 `$0.220489`)
- [RAG_V0_5_3_EXP08_BLIND_RESULTS_2026-11-29.md](current/v0.5.3/RAG_V0_5_3_EXP08_BLIND_RESULTS_2026-11-29.md) — EXP-08 마감 비교 평가 결과 (누적 비용 `$0.220582`, 조건부 채택 · 발표 후 v0.5.4 보류)

### T5 Agent 인계 자료 (`handoff/`)
- [rag-agent-handoff.md](handoff/rag-agent-handoff.md) — T5 Agent 연동 함수 계약·인용·예외·안전 경계
- [RAG_AGENT_PREVIEW_HANDOFF.md](handoff/RAG_AGENT_PREVIEW_HANDOFF.md) — v0.4 Agent Preview 검증 인계서
- [RAG_FAST_HANDOFF_2026-11-28.md](handoff/RAG_FAST_HANDOFF_2026-11-28.md) — v0.5 빠른 연동 인계 요약

### 버전별 아카이브 (`archive/v0.2/` ~ `archive/v0.5.2.1/`)
과거 보고서는 `git mv`로 이동하여 Git 이력을 보존하였으며, **당시 실측 수치·커밋 SHA·실험 조건·비용 기록은 일절 수정하지 않았습니다.**

| 버전 | 기존 경로 (`docs/research/`) | 신규 경로 (`docs/research/rag/`) |
| --- | --- | --- |
| v0.2 | `RAG_EVALUATION_2026-11-28.md` | [archive/v0.2/RAG_EVALUATION_2026-11-28.md](archive/v0.2/RAG_EVALUATION_2026-11-28.md) |
| v0.2 | `RAG_LARGE_API_SMOKE_TEST_2026-11-28.md` | [archive/v0.2/RAG_LARGE_API_SMOKE_TEST_2026-11-28.md](archive/v0.2/RAG_LARGE_API_SMOKE_TEST_2026-11-28.md) |
| v0.2 | `RAG_PR18_REVIEW_VALIDATION_2026-11-28.md` | [archive/v0.2/RAG_PR18_REVIEW_VALIDATION_2026-11-28.md](archive/v0.2/RAG_PR18_REVIEW_VALIDATION_2026-11-28.md) |
| v0.2 | `rag-implementation-notes.md` | [archive/v0.2/rag-implementation-notes.md](archive/v0.2/rag-implementation-notes.md) |
| v0.3 | `RAG_V0_3_HARDENING_PROGRESS.md` | [archive/v0.3/RAG_V0_3_HARDENING_PROGRESS.md](archive/v0.3/RAG_V0_3_HARDENING_PROGRESS.md) |
| v0.4 | `RAG_RETRIEVAL_QUALITY_UPGRADE_2026-11-28.md` | [archive/v0.4/RAG_RETRIEVAL_QUALITY_UPGRADE_2026-11-28.md](archive/v0.4/RAG_RETRIEVAL_QUALITY_UPGRADE_2026-11-28.md) |
| v0.4 | `RAG_V0_4_AGENT_PREVIEW_VERIFICATION_2026-11-28.md` | [archive/v0.4/RAG_V0_4_AGENT_PREVIEW_VERIFICATION_2026-11-28.md](archive/v0.4/RAG_V0_4_AGENT_PREVIEW_VERIFICATION_2026-11-28.md) |
| v0.5 | `RAG_V0_5_INTEGRATION_2026-11-28.md` | [archive/v0.5/RAG_V0_5_INTEGRATION_2026-11-28.md](archive/v0.5/RAG_V0_5_INTEGRATION_2026-11-28.md) |
| v0.5 | `RAG_FINAL_INTEGRATION_2026-11-28.md` | [archive/v0.5/RAG_FINAL_INTEGRATION_2026-11-28.md](archive/v0.5/RAG_FINAL_INTEGRATION_2026-11-28.md) |
| v0.5.1 | `RAG_V0_5_1_TEAM_INTEGRATION_2026-11-28.md` | [archive/v0.5.1/RAG_V0_5_1_TEAM_INTEGRATION_2026-11-28.md](archive/v0.5.1/RAG_V0_5_1_TEAM_INTEGRATION_2026-11-28.md) |
| v0.5.2 | `RAG_V0_5_2_EVIDENCE_SAFETY_2026-11-28.md` | [archive/v0.5.2/RAG_V0_5_2_EVIDENCE_SAFETY_2026-11-28.md](archive/v0.5.2/RAG_V0_5_2_EVIDENCE_SAFETY_2026-11-28.md) |
| v0.5.2.1 | `RAG_V0_5_2_1_T5_COMPATIBILITY_2026-11-28.md` | [archive/v0.5.2.1/RAG_V0_5_2_1_T5_COMPATIBILITY_2026-11-28.md](archive/v0.5.2.1/RAG_V0_5_2_1_T5_COMPATIBILITY_2026-11-28.md) |
| v0.5.3 | `RAG_V0_5_3_EXPERIMENT_PLAN_2026-11-28.md` | [current/v0.5.3/RAG_V0_5_3_EXPERIMENT_PLAN_2026-11-28.md](current/v0.5.3/RAG_V0_5_3_EXPERIMENT_PLAN_2026-11-28.md) |
| v0.5.3 | `RAG_V0_5_3_STAGE1_RESULTS_2026-11-28.md` | [current/v0.5.3/RAG_V0_5_3_STAGE1_RESULTS_2026-11-28.md](current/v0.5.3/RAG_V0_5_3_STAGE1_RESULTS_2026-11-28.md) |
| v0.5.3 | `RAG_V0_5_3_STAGE2_PAID_RESULTS_2026-11-28.md` | [current/v0.5.3/RAG_V0_5_3_STAGE2_PAID_RESULTS_2026-11-28.md](current/v0.5.3/RAG_V0_5_3_STAGE2_PAID_RESULTS_2026-11-28.md) |
| Handoff | `rag-agent-handoff.md` | [handoff/rag-agent-handoff.md](handoff/rag-agent-handoff.md) |
| Handoff | `RAG_AGENT_PREVIEW_HANDOFF.md` | [handoff/RAG_AGENT_PREVIEW_HANDOFF.md](handoff/RAG_AGENT_PREVIEW_HANDOFF.md) |
| Handoff | `RAG_FAST_HANDOFF_2026-11-28.md` | [handoff/RAG_FAST_HANDOFF_2026-11-28.md](handoff/RAG_FAST_HANDOFF_2026-11-28.md) |

> 기존 링크 호환: [`docs/research/RAG_PROGRESS_MASTER.md`](../RAG_PROGRESS_MASTER.md)는 삭제하지 않고 본 허브 및 [`CURRENT.md`](CURRENT.md)로의 안내 포인터로 유지합니다.

---

## 3. 문서 관리 표준 (완료 게이트 7대 규칙)

RAG 모듈의 모든 버전 마감 및 PR 제출 전 다음 규칙을 필수 완료 게이트로 적용합니다.

1. **현재 상태 단일 갱신**: 현재 상태·기준 SHA·누적 비용·미해결 항목은 [`CURRENT.md`](CURRENT.md) 한 곳에서만 최신화합니다.
2. **버전별 패치노트 기록**: 신규 버전이나 실험 단계가 종료되면 [`CHANGELOG.md`](CHANGELOG.md)에 변경·검증·결정 요약을 추가합니다.
3. **다음 계획 분리**: 미착수 작업과 v0.5.4 실제 모듈 구현 계획은 [`ROADMAP.md`](ROADMAP.md)에 기록하며, 확정된 사실과 계획을 혼동하지 않습니다.
4. **과거 보고서 불변 보관**: 이전 버전 보고서는 `archive/vX.Y/`로 `git mv` 이동하고, 당시 실측 수치·SHA·실험 조건·비용은 사후 수정하지 않습니다.
5. **실측치와 추정치 명확 구분**: 모든 수치에는 실측(`ACTUAL`)과 추정(`ESTIMATE`) 여부를 구분해 기록하며, 미실행 항목은 `NOT RUN`, 외부 차단은 `BLOCKED`로 정직하게 표기합니다.
6. **누적 API 비용 투명 기록**: 유료 임베딩·LLM 호출은 반드시 JSONL 로그에서 이전 누적치를 복원한 뒤 실행하며, 총 토큰·실제 누적 비용·잔여 예산을 [`CURRENT.md`](CURRENT.md)에 반영합니다.
7. **링크·이력·경계 보존**: 문서 이동 전후 Markdown 상대 링크 무결성을 검증하고, 원문 파일(`rag-sources/`)·팀 `AGENTS.md`·기존 브랜치 및 Git 이력은 임의로 수정·삭제·재작성하지 않습니다.
