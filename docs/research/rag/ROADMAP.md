# NutriSight RAG — 개발 로드맵 (ROADMAP)

> 기준일: **2026-11-28 KST**  
> 원칙: 새로운 검색 기법 추가보다 **독립 블라인드 검증 → 실제 서비스 모듈화 → T5 Agent 안전 연동**을 우선합니다.

---

## 1. 단계별 마일스톤

| 단계 | 목표 | 선행 조건 | 상태 |
| --- | --- | --- | --- |
| **v0.5.3 Finalization** | 문서 허브 정립, EXP-08 블라인드 러너, JSONL 누적 예산 가드 | v0.5.3 1·2단계 실험 완료 | **완료 (본 PR/커밋)** |
| **EXP-08 독립 블라인드 평가** | 외부 블라인드 질의셋으로 `v2.2 Hybrid` vs `EXP-03 Parent-Child Hybrid` 공정 비교 | GP/독립 리뷰어 블라인드 데이터셋 제공 | **대기 (즉시 실행 가능)** |
| **v0.5.4 실제 RAG 모듈 구현** | EXP-08 우승 구조의 프로덕션 모듈화, 색인 버전 업그레이드, T5 실서비스 연동 | EXP-08 채택 기준 통과 + 팀 합의(#21, #22, T5 플래그) | **계획 확정** |
| **v0.6+ (선택/장기)** | GPU 환경 확보 시 Reranker(`tok512`) 재평가, 임상 피드백 루프 | 프로덕션 연동 안정화 후 | 백로그 |

---

## 2. EXP-08 독립 블라인드 평가 채택 게이트

실행 스크립트: [`backend/scripts/run_v053_exp08_blind.py`](../../../backend/scripts/run_v053_exp08_blind.py)

1. **고정 비교 조건**: `v2.2 Hybrid (900/180)` vs `EXP-03 Parent-Child Hybrid (Child 400/80 → Parent ≤750)`, 동일 RRF(`w_bm25=1.0, w_dense=1.5, K=10, rrf_k=60`).
2. **필수 검증 항목**:
   - 원문 페이지/표 위치 적중률과 **필수 근거 스팬(span) 충족률** 분리 측정
   - **Top-3 및 Top-5** 동시 비교
   - 실제 Agent 전달 페이로드(`HIT_TEXT_MAX=800` 절단 적용) 기준 절단률 및 단위/예외 문구 손실률
   - Issue #30 위험 질의 차단률 및 일반 질의 오탐(과차단)률
   - 전체 종단 지연 시간 분해(`embed_ms` + `bm25_ms` + `dense_ms` + `rrf_ms` = `total_ms`)
3. **예산 보호**: 기존 누적 사용액 `$0.220489`를 자동 복원하여 승인 상한 `$0.50` 초과 전 호출 차단.

---

## 3. v0.5.4 실제 RAG 모듈 구현 계획 (EXP-08 통과 후)

> 아래 계획은 EXP-08 블라인드 평가에서 **EXP-03 Parent-Child Hybrid**가 채택 기준을 통과하고, 관련 팀 합의가 완료된 뒤 별도 브랜치(`feature/rag-v0-5-4-production-retrieval`)에서 착수합니다.

### 3.1 검색·색인 프로덕션 모듈화
- **Parent-Child 색인 빌더 통합** (`backend/app/recommender/rag_sources.py`, `chroma_search.py`):
  - `Child 400/80` 임베딩 색인 + `Parent ≤750` 본문 반환 구조를 실험 스크립트에서 정식 `recommender` 모듈로 승격.
  - `SECTION_ID_VERSION`을 차기 버전(예: `"v2.1"`)으로 상향하고, 구 색인(`v2.0`/Issue #23 수정 이전)과의 혼용을 기동 시 차단.
- **Weighted RRF 정식 반영** (`backend/app/recommender/hybrid_search.py`):
  - EXP-06/EXP-08에서 검증된 기본 가중치(`w_bm25=1.0, w_dense=1.5, candidate_k=10, rrf_k=60`)를 설정 가능 파라미터로 반영.
  - 기존 Fake 기본 실행 경로(`REQ-01`) 및 공통 계약(`guideline_types.py`) 100% 보존.

### 3.2 T5 Agent 실서비스 연동 (팀 합의 후)
- **`requires_clinical_review` 플래그 단일화**:
  - PR #44(`test_tools.py:318`)와 Issue #30 정책 간 충돌을 팀 합의로 확정하고, `safe_search_guidelines` ↔ `tools.py` ↔ `card_schema.py` 계약을 일관화.
- **Issue #21 (근거 참조 검증 연동)**:
  - 추천 카드 저장/응답 파이프라인에 `verify_evidence_refs`를 연결해 미확인 인용·stale 색인 인용 차단.
- **Issue #22 (`Settings`/`var_dir` 경로 통일)**:
  - Chroma·BM25·매니페스트 경로를 `config.py` 단일 설정 체계로 통일.

### 3.3 운영·보안 안정화
- **Issue #41**: 업스트림 의존성 취약점 패치 추적 및 회귀 검증.
- **프로덕션 재색인 1회 실행**: 신규 `SECTION_ID_VERSION` 기준으로 활성 색인 재구축(예산 사전 승인 및 JSONL 로그 기록 필수).
- **전체 회귀 게이트**: Ruff, Pyright, RAG + T5 통합 테스트 및 독립 코드 리뷰 통과 후 팀 `develop` PR 상정.
