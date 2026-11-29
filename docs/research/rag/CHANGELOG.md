# NutriSight RAG — 버전별 패치노트 (CHANGELOG)

모든 과거 보고서는 [`archive/`](archive/)에 원본 수치 그대로 보존되어 있습니다.

---

## v0.5.4 (2026-11-30 — Evidence Quality Upgrade 독립 연구, 추가 API 비용 `$0`)
- **EXP-09 [P0] 실패 원인 전수 분석**: 기존 27문항 `Exact@3 = 13/27 (48.1%)`, `Exact@5 = 17/27 (63.0%)`, `Cand@10 = 18/27 (66.7%)` 재현 및 실패 14건(Candidate Miss `9` + Ranking Miss `5`)의 8대 원인 집계 완료.
- **EXP-10 [P0] 근거 무결성 감사 (Issue #23)**: `(doc_id, section)` 유일성(중복 `0건`), 청크 말미 권고 오귀속 차단(`None`), 미존재 참조 거절(`PASS`) 및 역조회 성공 vs 주장 충실도 분리 검증.
- **EXP-11 [P0] 안전 가드 견고성 (Issue #30)**: 적대적 36건(위험 20 + 정상 16) 감사에서 한글 음절 띄어쓰기 우회(`G-VAR-04`: `인 슐 린`) 발굴 → `retrieval_guard.py` 최소 패치로 차단률 `19/20 (95.0%) → 20/20 (100.0%)`, 정상 과차단 `0/16 (0.0%)` 달성.
- **EXP-12~16 [P1/P2]**: EXP-12 로컬 청킹(`300/60`, `400/80`, `500/100` → Parent `≤750`, 유료 재색인은 `ESPEN`/`KHNA` 라이선스 게이트로 `BLOCKED`), EXP-13 다양성/MMR(Top-3 기각), EXP-14 Adaptive Top-K(보류), EXP-15 충실도 4분류 규격·테스트(`LLM NOT RUN`), EXP-16(`NOT RUN`).
  - 상세: [RAG_V0_5_4_FINAL_REPORT.md](current/v0.5.4/RAG_V0_5_4_FINAL_REPORT.md)

## v0.5.3 (2026-11-28, 완료 — Finalization 및 EXP-08 마감)
- **문서 체계 개편**: `docs/research/rag/` 버전별 허브(`README.md`, `CURRENT.md`, `CHANGELOG.md`, `ROADMAP.md`, `current/`, `archive/`, `handoff/`) 구축 및 18개 기존 보고서 `git mv` 이력 보존 이동.
- **1단계 무비용 실험 (`$0`)**: EXP-01(기준선·Top-3 800자 절단률 `58.0%` 실측), EXP-04 BM25(기각 `-3.7%p`), EXP-05(`K=10` 최적, Top-3→5 `+7.4%p`), EXP-06(`w_bm25=1.0, w_dense=1.5` 우승), EXP-07(ONNX BGE `tok384` 기각 `-7.4%p`, `tok512` `P95=13.82s` 보류).
  - 상세: [RAG_V0_5_3_STAGE1_RESULTS_2026-11-28.md](current/v0.5.3/RAG_V0_5_3_STAGE1_RESULTS_2026-11-28.md)
- **2단계 유료 격리 실험 (`$0.220489` / `$0.50`)**: OpenAI `text-embedding-3-large` 기반 EXP-02a(`750/150`), EXP-02b(구조 청킹 `750/120`), EXP-03(Parent-Child `400/80 → ≤750`) 격리 색인 구축 및 비교.
  - **EXP-03 우승**: Dense 단독 Source-Pos@3 `55.6% → 66.7%` (`+11.1%p`), Hybrid Doc Hit@3 `88.9% → 96.3%`, Top-3 800자 절단률 `58.0% → 0.0%`, 키워드 손실 `2/27 → 0/27`.
  - 상세: [RAG_V0_5_3_STAGE2_PAID_RESULTS_2026-11-28.md](current/v0.5.3/RAG_V0_5_3_STAGE2_PAID_RESULTS_2026-11-28.md)
- **EXP-08 마감 비교 평가 완료 (`+ $0.000093`, 누적 `$0.220582` / `$0.50`)**: 신규 미노출 16질의(정상 12 + 안전 4)에서 EXP-03 Parent-Child가 Top-3 필수 스팬 `+16.6%p` (`66.7% → 83.3%`), 800자 절단 `61.1% → 0.0%`, 위험 질의 선행 차단 `4/4 (100%)` 달성. 11/30 발표는 기존 Large v2.2 유지, v0.5.4는 발표 이후 보류.
  - 상세: [RAG_V0_5_3_EXP08_BLIND_RESULTS_2026-11-29.md](current/v0.5.3/RAG_V0_5_3_EXP08_BLIND_RESULTS_2026-11-29.md)

## v0.5.2.1 (2026-11-28)
- 공식 Upstream `develop@4fdfedb` (PR #44 T5 Agent 기본 구조) 무충돌 통합 (`sync/rag-v0-5-2-1-t5@444a994`).
- T5 Agent(`tools.py`, `graph.py`, `card_schema.py`) 호환성 회귀 테스트 9건(`test_v052_t5_compatibility.py`) 추가.
- `HIT_TEXT_MAX=800` 노출률(`607/1,159 = 52.4%`) 실측 및 `requires_clinical_review` 플래그 충돌 식별(팀 합의 대기).
- 상세: [RAG_V0_5_2_1_T5_COMPATIBILITY_2026-11-28.md](archive/v0.5.2.1/RAG_V0_5_2_1_T5_COMPATIBILITY_2026-11-28.md)

## v0.5.2 (2026-11-28)
- Evidence & Safety Stabilization (`feature/rag-v0-5-2-evidence-safety@f5f686e`):
  - **Issue #30**: 위험 질의 차단(유니코드/띄어쓰기/한영 약어 변형 대응) 및 일반 의료 질의 오탐 분리 회귀 테스트 정비.
  - **Issue #23**: 파서 수정 및 구 Chroma 색인 `R34` 인용 보호 가드 추가.
  - **Issue #31 / #24**: Reranker 매니페스트·의료진 검토 정책 문서화 및 회귀 테스트 보강.
  - **Issue #21 / #22**: 설계 완료(팀 합의 대기), **Issue #41**: 완화 및 추적 상태 명시.
- 상세: [RAG_V0_5_2_EVIDENCE_SAFETY_2026-11-28.md](archive/v0.5.2/RAG_V0_5_2_EVIDENCE_SAFETY_2026-11-28.md)

## v0.5.1 (2026-11-28)
- 팀 `develop` (`e2f89b0`, T4 PR #26 및 PR #28 NS03 시연 데이터 포함) 동기화 및 충돌 해결.
- 기존 PR #27 head 브랜치 fast-forward 반영 및 공식 Upstream `develop` 병합 완료(PR #18 종료).
- 상세: [RAG_V0_5_1_TEAM_INTEGRATION_2026-11-28.md](archive/v0.5.1/RAG_V0_5_1_TEAM_INTEGRATION_2026-11-28.md)

## v0.5 (2026-11-28)
- 개인 Fork 내부 최종 통합 검증 및 Draft PR #27 등록.
- 승인 원문 누락·빈 색인 기동 차단, Fake 기본 실행 경로 보존 및 BM25/Chroma/Hybrid/Reranker 통합 회귀 검증.
- 상세: [RAG_V0_5_INTEGRATION_2026-11-28.md](archive/v0.5/RAG_V0_5_INTEGRATION_2026-11-28.md) · [RAG_FINAL_INTEGRATION_2026-11-28.md](archive/v0.5/RAG_FINAL_INTEGRATION_2026-11-28.md)

## v0.4 (2026-11-28)
- Hybrid(BM25 + Dense RRF) 및 로컬 ONNX BGE Reranker 기반 검색 품질 고도화, Agent Preview 연동 검증.
- 상세: [RAG_RETRIEVAL_QUALITY_UPGRADE_2026-11-28.md](archive/v0.4/RAG_RETRIEVAL_QUALITY_UPGRADE_2026-11-28.md) · [RAG_V0_4_AGENT_PREVIEW_VERIFICATION_2026-11-28.md](archive/v0.4/RAG_V0_4_AGENT_PREVIEW_VERIFICATION_2026-11-28.md)

## v0.3 (2026-11-28)
- 보안·안정화 하드닝(`retrieval_guard`, `source_manifest` SHA-256 검증, 빈 색인 차단 등).
- 상세: [RAG_V0_3_HARDENING_PROGRESS.md](archive/v0.3/RAG_V0_3_HARDENING_PROGRESS.md)

## v0.2 (2026-11-28)
- 7종 공식 가이드라인 초기 수집·파싱, `text-embedding-3-large` API 스모크 테스트 및 38질의 독립 성능평가.
- 상세: [RAG_EVALUATION_2026-11-28.md](archive/v0.2/RAG_EVALUATION_2026-11-28.md) · [RAG_LARGE_API_SMOKE_TEST_2026-11-28.md](archive/v0.2/RAG_LARGE_API_SMOKE_TEST_2026-11-28.md) · [RAG_PR18_REVIEW_VALIDATION_2026-11-28.md](archive/v0.2/RAG_PR18_REVIEW_VALIDATION_2026-11-28.md) · [rag-implementation-notes.md](archive/v0.2/rag-implementation-notes.md)
