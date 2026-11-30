# NutriSight RAG — 버전별 패치노트 (CHANGELOG)

모든 과거 보고서는 [`archive/`](archive/)에 원본 수치 그대로 보존되어 있습니다.

---

## v0.5.6 (2026-11-30 — Local Context-Aware Retrieval Upgrade, 추가 API 비용 `$0`)
- **EXP-24 [P0] 기준선 100% 재현 & 공통 평가 규격**: 청크 비의존 `UnifiedSpanLocationContract` (원문 위치+연속 스팬/GLIM Table 5) 검증에서 4대 기준선(`13/17/18`, `17/17/20`, `17/18/21`, `16/17/19`)과 불일치 **`0건`**, 40그룹 빈 투영 `0건` 확인.
- **EXP-25/26 [P0] Parent-Child × 로컬 ONNX × 통제 Ablation**: `Child 400/80 (3,349) → Parent ≤750 (1,404)` 결합 및 고정 `w=1:1, K=10` 5-Arm 분해 수행. **`bge_m3_int8__D_pc_plus_norm_cross`** 선정: **`Exact@3 = 18/27 (66.7%)`** *(사전목표 `>=20` 대비 `MISS`)*, **`Exact@5 = 22/27 (81.5%)` (`MET`)**, **`Cand@10 = 23/27 (85.2%)` (`CandMiss=4`, `MET`)**, **`>800자 = 0/81 (0.0%)` (`MET`)**, `MRR@10 = 0.7343`. 질의 분해(`Arm E`)는 `P95 = 831.61ms` 고지연으로 기각.
- **EXP-27 [P0] 회귀 복구**: `CM-15a/b` 분리로 `NS09-A` 완전 복구, `CM-20/22/24/25` 보완으로 `CAL-06` 양 모델 Top-3 복구, 기존 실패 10건 전수 추적.
- **EXP-28/29 [P1] 청크 최적화 & 독립 자원 벤치마크**: `Arctic` `300/60(15/27)`·`400/80(16/27)`·`500/100(16/27)` 비교 후 `400/80` 유지. 독립 서브프로세스 `VmHWM` 실측: `BGE-M3` `1,169.07 MiB` (`Warm P95 403.94ms`) vs `Arctic` `862.68 MiB` (`Warm P95 236.02ms`).
- **EXP-30/31 [P0] 안전 회귀 & 후보 동결**: `11/11` OOS(개발셋 동결 임계치 `0.5505`), `20/20` 위험, `0/16` 과차단, `27/27` 조건 보존, `EvidenceRef`, `requires_clinical_review=True`, `NO_EVIDENCE` 전수 `PASS`. 매니페스트(`digest: 190a08fe...`, `vector_cache_sha256: 6a076d4e...`) 동결 및 **외부 GP 블라인드 평가 `READY / NOT RUN`**.
  - 상세: [RAG_V0_5_6_FINAL_REPORT.md](current/v0.5.6/RAG_V0_5_6_FINAL_REPORT.md)

## v0.5.5 (2026-11-30 — Multilingual Retrieval & Candidate Quality Upgrade, 추가 API 비용 `$0`)
- **EXP-17 [P0] 기준선 재현 (`PASS`)**: v2.2 Hybrid(`w=1:1, K=10`) `Exact@3 = 13/27 (48.1%)`, `Exact@5 = 17/27 (63.0%)`, `Cand@10 = 18/27 (66.7%)`, `CandMiss = 9`, `RankMiss = 5` 100% 재현.
- **EXP-18 [P0] 질의 정규화·개념 매핑**: Group C(`23종` 출처 추적 매핑 + 표면 정규화)로 BM25 `Cand@10` `59.3% → 70.4%`, Fixed-Dense Hybrid `74.1%` (`27/27` 조건 보존, `NS09-A` 1건 회귀로 `CM-15` 정제 필요 → 조건부 채택).
- **EXP-19 [P0] 통제 질의 분해**: `12` 복합 / `15` 단일 보존. BM25 단독·고정 Dense 기각(`Exact@3 -3.7%p`), 로컬 Dense 결합(`P5/P6`)은 `한영 Exact@3 = 7/14` 달성 대비 `P95 = 594.50ms`로 고지연 조건부 보류.
- **EXP-20/21 [P1] 로컬 ONNX 다국어 임베딩 & 32구성 그리드**: 외부 API 전송 없이 `bge_m3_int8`(`Xenova/bge-m3`, MIT) `P4a_normC_rrf_10_10_K10`에서 **`Exact@3 = 17/27 (63.0%, +14.8%p)`**, **`Doc Hit@3 = 27/27 (100%)`**, **`Source-Pos@3 = 24/27 (88.9%)`** 달성 (`P3`: `Cand@10 = 21/27 (77.8%)`, `CandMiss = 6`; `Exact@5 18/27 < 20/27`, `Cand@10 21/27 < 22/27`, `CandMiss 6 > <=5`는 `900/180` 한계로 목표 미달 솔직 보고). `arctic_m_v20_int8`은 `16/27 (59.3%)`·`P95 139.93ms`·OOS 마진 `0.1960`으로 경량 대안 확보, `BAAI/bge-m3 FP32` `BLOCKED`, `e5_base_int8` AVX512-VNNI 열화로 기각.
- **EXP-22/23 [P0] 안전 회귀 & 블라인드 프로토콜**: `11/11` OOS + `20/20` 위험 + `0/16` 정상 + `EvidenceRef` 역추적 + `requires_clinical_review=True` 전수 `PASS`; EXP-23 드라이런 `PASS` 및 **외부 GP 블라인드 평가 `NOT RUN`**.
  - 상세: [RAG_V0_5_5_FINAL_REPORT.md](current/v0.5.5/RAG_V0_5_5_FINAL_REPORT.md)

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
