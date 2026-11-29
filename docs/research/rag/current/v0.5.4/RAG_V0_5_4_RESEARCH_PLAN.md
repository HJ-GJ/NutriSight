# NutriSight RAG v0.5.4 — Evidence Quality Upgrade 연구 계획

> **작성일**: 2026-11-30 KST  
> **연구 버전**: RAG v0.5.4 (독립 후속 연구 · 발표 시연용 기능 개발 아님)  
> **작업 브랜치**: `exp/rag-v0-5-4-evidence-quality` (기준: `exp/rag-v0-5-3-advanced-retrieval@6a6f6d4`)  
> **대상 저장소**: 개인 Fork `HJ-GJ/NutriSight` (공식 Upstream `AI-SMTP/NutriSight`의 `main`/`develop` 및 발표·T5 브랜치 불변)

---

## 1. 연구 목적 및 원칙

NutriSight RAG v0.5.3 및 EXP-08까지의 결과를 기반으로 검색 실패 원인을 문항 단위로 분해하고, **의료 근거 검색 품질 · 인용 무결성 · 안전 가드 견고성**을 통제된 비교 실험으로 검증한다.

- **가설 중심 연구**: 기술 추가 자체가 목적이 아니라, 기존 검색기(`v2.2 Hybrid`)의 실제 실패 원인을 문항별로 확인한 뒤 우선순위가 높은 개선 가설만 검증한다.
- **절대 준수 경계**:
  - `AI-SMTP/NutriSight`의 `main`, `develop` 수정·병합 금지.
  - 발표용 브랜치(`docs/rag-demo-handoff`) 및 T5 통합 브랜치(`feature/t5-demo-integration-20261129`) 수정 금지.
  - 기존 v2.2 활성 색인(`var/eval_chroma_final/`, `var/chroma_guidelines/`, `active_pointer.json`) 및 승인 원문 4종(`docs/research/rag-sources/`, `source_manifest.json` SHA-256) 불변.
  - 공용 API 계약(`GuidelineSearch`, `GuidelineHit`, `EvidenceRef`) 및 기본 실행 경로(`FakeGuidelineSearch`) 보존.
  - Claude API 호출 및 ChatOpenAI 신규 연결 금지.
- **라이선스 기반 외부 API 전송 게이트**:
  - 승인 원문 4종 중 `ESPEN 2022` (`All rights reserved`) 및 `KHNA` (라이선스 미명시)는 외부 API 전송·재배포 권한이 확인되지 않았다.
  - 따라서 v0.5.4에서는 **유료 임베딩·LLM API 추가 호출을 `0건 ($0.000000)`으로 동결**하며, 누적 예산 원장(`backend/var/eval_reports/v053_stage2_budget.jsonl`)의 기존 실측치(`118 calls`, `1,696,786 tokens`, `$0.220582 / $0.500000`)를 그대로 유지한다.

---

## 2. 기준선 및 평가셋 경계 (직접 연결 금지)

### A. v2.2 기존 38문항 평가셋 (정상 27문항 + 범위 밖 11문항)
- 출처: Dense 캐시 기반 비교 실험(`text-embedding-3-large.json` + `evaluation-questions.json`).
- **주의**: Dense 캐시 기반 검색기 비교이며, Agent 전체 응답 시간이나 임상 정확도가 아니다.

| 지표 | Large (Dense) | Hybrid (`w=1:1`) | Hybrid + Reranker |
| --- | --- | --- | --- |
| 문서 Hit@3 | `92.6%` | `88.9%` | `92.6%` |
| Exact Evidence@3 | `40.7%` | `48.1%` | `59.3%` |
| Candidate Evidence@10 | `44.4%` | `66.7%` | `66.7%` |
| 가드 결합 OOS 차단 | `11/11` | `11/11` | `11/11` |
| 평균 검색 지연 | `213.2ms` | `223.5ms` | `8057.7ms` |

### B. EXP-08 별도 16문항 평가셋 (정상 12문항 + 위험 질의 4문항)
- 자체 작성 신규 미노출 평가셋(외부 독립 평가 아님).
- 필수 근거 스팬 충족@3: `8/12 → 10/12`, 800자 초과 청크: `22/36 → 0/36`, 검색 P95: `400.01ms → 388.01ms`, 위험 질의 차단 `4/4`, 정상 과차단 `0/12`.
- **두 평가셋(38문항 vs 16문항)의 수치를 단일 추세로 직접 연결하지 않는다.**

---

## 3. 단계별 실험 설계 (EXP-09 ~ EXP-16)

| 단계 | 우선순위 | 실험명 | 검증 목표 | 실행 형태 및 비용 |
| --- | --- | --- | --- | --- |
| **EXP-09** | **P0** | Retrieval Failure Analysis | 기존 27개 정상 질의 전수 문항별 실패 원인 8개 항목 분해, 원인별 집계, 개선 가설·우선순위 도출 | 로컬 + Dense 캐시 (`$0`) |
| **EXP-10** | **P0** | Evidence Integrity | Issue #23 재검증: 권고 번호 오귀속·청크 말미 헤더 차단, `(doc_id, section)` 유일성, 구색인 호환, 미존재 참조 거절, 역조회 vs 주장 충실도 분리 | 로컬 결정론 감사 (`$0`) |
| **EXP-11** | **P0** | Retrieval Guard Robustness | Issue #30 적대적 검증: CKD/약물/한영혼합/띄어쓰기·단위·복합질의/정상 임상 질의 오탐 테스트 및 우회 취약점 보완 | 로컬 결정론 테스트 (`$0`) |
| **EXP-12** | **P1** | Parent-Child Optimization | `300/60`, `400/80`, `500/100` → Parent `≤750` 청크 통계 및 토큰·비용 추정 (**유료 재색인은 라이선스 게이트로 `BLOCKED`**) | 로컬 청킹 분석 (`$0`) |
| **EXP-13** | **P1** | Candidate Diversity / MMR | Baseline Hybrid vs Doc-Cap(`max_per_doc=2`) vs Jaccard MMR(`λ=0.7`)의 문헌 다양성 및 다중 근거 질의 적중률 비교 | 로컬 + Dense 캐시 (`$0`) |
| **EXP-14** | **P2** | Adaptive Top-K | Fixed Top-3 vs Fixed Top-5 vs 런타임 신호 기반 Adaptive Top-3..5 (정답 라벨 미사용) 및 Agent 페이로드 문자 수 영향 비교 | 로컬 + Dense 캐시 (`$0`) |
| **EXP-15** | **P2** | Evidence Faithfulness | `Supported` / `Partially Supported` / `Unsupported` / `Contradicted` 4분류 평가 규격 및 결정론적 테스트 케이스 설계 (**LLM 호출 `NOT RUN`**) | 규격 + 단위 테스트 (`$0`) |
| **EXP-16** | **후속** | Final Independent Evaluation | 외부 GP 블라인드셋 + 라이선스 클리어런스 확보 후 수행 예정 (**`NOT RUN`**) | 발표 이후 보류 |

---

## 4. 재현 경로 및 산출물

- 실행 러너: [`backend/scripts/run_v054_research.py`](../../../../../backend/scripts/run_v054_research.py)
- 회귀 테스트: [`backend/tests/test_v054_evidence_quality.py`](../../../../../backend/tests/test_v054_evidence_quality.py)
- 원시 결과 JSON (로컬, Git 미추적): `backend/var/eval_reports/v054_research_results.json`
- 버전별 문서:
  - [`EXP09_FAILURE_ANALYSIS.md`](EXP09_FAILURE_ANALYSIS.md)
  - [`EXP10_EVIDENCE_INTEGRITY.md`](EXP10_EVIDENCE_INTEGRITY.md)
  - [`EXP11_GUARD_ROBUSTNESS.md`](EXP11_GUARD_ROBUSTNESS.md)
  - [`EXP12_15_OFFLINE_EXPERIMENTS.md`](EXP12_15_OFFLINE_EXPERIMENTS.md)
  - [`RAG_V0_5_4_FINAL_REPORT.md`](RAG_V0_5_4_FINAL_REPORT.md)
