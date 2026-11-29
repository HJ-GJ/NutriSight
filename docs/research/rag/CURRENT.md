# NutriSight RAG — 현재 상태 (CURRENT)

> 마지막 갱신: **2026-11-28 KST**  
> 대상 저장소: `HJ-GJ/NutriSight` (개인 Fork) · 공식 Upstream: `AI-SMTP/NutriSight`  
> 활성 작업 브랜치: `exp/rag-v0-5-3-advanced-retrieval`

---

## 1. 기준선 (Baseline)

| 항목 | 값 (실측) | 비고 |
| --- | --- | --- |
| 공식 Upstream `develop` | `4fdfedba` (`4fdfedba097e341dced405902c033107fc712251`) | PR #44 (T5 Agent 기본 구조) 반영 기준 |
| v0.5.2.1 T5 호환 브랜치 | `sync/rag-v0-5-2-1-t5` (`444a994`) | PR #44 무충돌 병합 및 호환성 검증 완료 |
| v0.5.3 실험 결과 기준 SHA | `3da9880` (`3da98801bbc666c3704ec178fe0f5e1b5f0f8f84`) | 1·2단계 실험 완료 커밋 (본 문서화·EXP-08 러너 커밋 직전) |
| 프로덕션 코퍼스 (활성 색인) | 7종 공식 가이드라인, `v2.2` (`900/180`, 1,159청크) | 기존 `var/chroma_guidelines`, `var/eval_chroma_final` 미변경 보존 |
| v0.5.3 격리 실험 색인 | `var/exp_v053/{exp02a_750, exp02b_structured_750, exp03_parent_child}` | 로컬 격리 디렉터리, Git 미추적 |

---

## 2. v0.5.3 핵심 실험 결과 (실측)

자세한 표와 질의별 분석은 [1단계 보고서](current/v0.5.3/RAG_V0_5_3_STAGE1_RESULTS_2026-11-28.md) 및 [2단계 보고서](current/v0.5.3/RAG_V0_5_3_STAGE2_PAID_RESULTS_2026-11-28.md)를 참고합니다.

### 채택 후보 (EXP-08 블라인드 평가 대상)
- **우승 후보**: **EXP-03 Parent-Child Hybrid** (`Child 400/80` 색인 → `Parent ≤750` 반환, `w_bm25=1.0, w_dense=1.5, K=10, rrf_k=60`)
- **비교 기준선**: **v2.2 Hybrid** (`900/180` 청킹, 동일 RRF 가중치 `w_bm25=1.0, w_dense=1.5, K=10, rrf_k=60`)

| 지표 (27개 Positive 내부 질의, 실측) | v2.2 Baseline (`900/180`) | EXP-03 Parent-Child (`400/80→750`) | 변화 |
| --- | --- | --- | --- |
| Dense 단독 Source-Pos@3 | `15/27 (55.6%)` | **`18/27 (66.7%)`** | **`+11.1%p`** |
| Hybrid Doc Hit@3 | `24/27 (88.9%)` | **`26/27 (96.3%)`** | **`+7.4%p`** |
| Hybrid Source-Pos@3 | `20/27 (74.1%)` | `20/27 (74.1%)` | 동률 (`0.0%p`) |
| Top-3 800자 초과 절단률 (`HIT_TEXT_MAX=800`) | `47/81 (58.0%)` | **`0/81 (0.0%)`** | **`-58.0%p` (완전 해소)** |
| 800자 절단으로 인한 필수 키워드 손실 | `2/27` | **`0/27`** | **완전 해소** |
| Hybrid 검색 지연 P95 (임베딩 제외 로컬) | `4.79 ms` | `6.90 ms` | `+2.11 ms` |

### 기각 / 보류 결정 (1·2단계 실측 근거)
- **EXP-04 (BM25 추가 동의어 확장)**: Source-Pos@3 `66.7% → 63.0%` (`-3.7%p`) 하락으로 **기각**.
- **EXP-07 (ONNX BGE Reranker `max_tokens=384`)**: `74.1% → 66.7%` (`-7.4%p`) 하락으로 **기각**. (`max_tokens=512`는 `P95=13.82s`로 CPU 운영 부적합 → GPU 환경 확보 시 재검토 보류)
- **EXP-02b (구조 청킹 750/120)**: Dense 단독은 `59.3%`로 소폭 개선되었으나 EXP-03(`66.7%`)에 열세 → EXP-03 단독 후보로 압축.

---

## 3. 누적 API 비용 및 예산 상태 (실측)

근거 로그: `backend/var/eval_reports/v053_stage2_budget.jsonl` (로컬 생성, Git 미추적)

| 항목 | 수치 (실측) |
| --- | --- |
| 모델 / 단가 | OpenAI `text-embedding-3-large` (`$0.13 / 1M input tokens`) |
| 승인 예산 상한 | **`$0.500000`** |
| 누적 API 호출 수 | **`106 calls`** (v0.5.3 2단계 실측) |
| 누적 입력 토큰 | **`1,696,073 prompt_tokens`** |
| **누적 실사용 비용** | **`$0.220489`** |
| **잔여 승인 예산** | **`$0.279511`** |
| 이번 Finalization 단계 추가 API 호출 | **`0 calls` (`$0.000000`)** |

> 예산 가드 강화: [`BudgetState.from_jsonl()`](../../../backend/scripts/run_v053_experiments.py)을 통해 재실행 시 기존 JSONL 누적치(`$0.220489`)를 자동 복원하므로, 재실행으로 예산이 `$0`으로 초기화되지 않습니다.

---

## 4. 미해결 항목 및 팀 합의 대기 목록

| 항목 | 상태 | 상세 및 책임 경계 |
| --- | --- | --- |
| **EXP-08 독립 블라인드 평가** | **준비 완료 (데이터셋 대기)** | 실행기 [`run_v053_exp08_blind.py`](../../../backend/scripts/run_v053_exp08_blind.py) 준비 완료. 외부 블라인드 데이터셋(GP/독립 리뷰어 제공) 투입 전까지 튜닝 환경에서 임의 생성·열람 금지. |
| **T5 `requires_clinical_review` 플래그 충돌** | **팀 합의 대기 (미수정)** | `tests/agent/test_tools.py:318`은 `FOUND` 시 `requires_clinical_review=False` 기대 vs v0.5.2 Issue #30 정책은 고위험/일반 근거 반환 시 `True` 기본값. 팀 합의 전 T5 코드 임의 수정 금지. |
| **SQLite Checkpointer 타임아웃 2건** | **외부 기존 이슈 (순수 develop 재현 확인)** | `tests/agent/test_history.py` (`sqlite_async`/`sqlite_sync`) — 순수 `upstream/develop@4fdfedb` 단독 worktree에서도 동일 2건 타임아웃(`205.06s`) 확인. |
| **Issue #32 Lock 테스트 간헐 타임아웃** | **외부 기존 이슈 (모니터링)** | `tests/api/test_recommendation_writes.py::test_shutdown_waits_running_patch_before_releasing_lock` 간헐 타임아웃. |
| **Issue #21 / #22** | **설계 완료 · 팀 합의 대기** | #21(카드 저장 시 `verify_evidence_refs` 검증 연동), #22(`Settings`/`var_dir` 경로 통일) — v0.5.4 통합 시 팀 합의 후 반영. |
| **Issue #41 (보안 취약점)** | **완화 및 추적 중** | 완전 종결 아님. 업스트림 의존성 패치 및 팀 보안 정책과 연계해 지속 추적. |
| **Issue #23 구 Chroma 색인 보호** | **가드 적용 · v0.5.4 재색인 예정** | `R34` stale 색인 인용 차단 가드 적용 완료. 정식 프로덕션 재색인은 EXP-08 통과 후 v0.5.4에서 `SECTION_ID_VERSION` 갱신과 함께 수행. |

---

## 5. 다음 게이트

1. **GP / 독립 리뷰어 블라인드 데이터셋 투입 → EXP-08 실행** (`run_v053_exp08_blind.py`, 잔여 예산 `$0.279511` 이내 — 질의 임베딩만 수행 시 추정 `$0.0005` 미만).
2. **EXP-08 채택 기준 통과 판정** → 승인 시 **v0.5.4 실제 RAG 모듈 구현** 착수 ([`ROADMAP.md`](ROADMAP.md) 참고).
