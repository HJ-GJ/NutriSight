# NutriSight RAG — 현재 상태 (CURRENT)

> 마지막 갱신: **2026-11-30 KST**  
> 대상 저장소: `HJ-GJ/NutriSight` (개인 Fork) · 공식 Upstream: `AI-SMTP/NutriSight`  
> 활성 연구 브랜치: `exp/rag-v0-5-6-local-context-retrieval` (기준: `exp/rag-v0-5-5-multilingual-retrieval@bb43143`)

---

## 1. 기준선 (Baseline)

| 항목 | 값 (실측) | 비고 |
| --- | --- | --- |
| 공식 Upstream `develop` | `4fdfedba` (`4fdfedba097e341dced405902c033107fc712251`) | PR #44 (T5 Agent 기본 구조) 반영 기준 |
| v0.5.2.1 T5 호환 브랜치 | `sync/rag-v0-5-2-1-t5` (`444a994`) | PR #44 무충돌 병합 및 호환성 검증 완료 |
| v0.5.5 마감 기준 SHA | `bb43143` (`bb431433ea2265e7876c3b03a45ee76d8a01b9ed`) | EXP-17~23 무비용 연구 마감 커밋 |
| 프로덕션 코퍼스 (활성 색인) | 4종 승인 가이드라인, `v2.2` (`900/180`, 1,159청크) | 기존 `var/chroma_guidelines`, `var/eval_chroma_final` 미변경 보존 |
| v0.5.3 / v0.5.5 / v0.5.6 격리 경로 | `var/exp_v053/*`, `var/exp_v055/*`, `var/exp_v056/*` | 로컬 격리 디렉터리, Git 미추적 |

---

## 1.1 v0.5.6 Local Context-Aware Retrieval Upgrade 핵심 결과 (실측, 추가 API 비용 `$0`)

상세 보고서: [RAG_V0_5_6_FINAL_REPORT.md](current/v0.5.6/RAG_V0_5_6_FINAL_REPORT.md)

- **EXP-24 [P0] 기준선 100% 재현 + 공통 평가 규격 (`PASS`)**: `v2.2 Hybrid (13/17/18)`, `BGE-M3 P4a (17/17/20, Doc 27/27)`, `BGE-M3 P3 (17/18/21)`, `Arctic P4a (16/17/19)` 4대 기준선 모두 `legacy_v22 == unified_span_loc` 불일치 **`0건`**(`40`그룹 투영 공백 `0건`).
- **EXP-25/26 [P0] Parent-Child × 로컬 ONNX × `v0.5.6` 정규화 (`PASS`)**:
  - 동결 후보 **`bge_m3_int8__D_pc_plus_norm_cross`** (`Child 400/80 → Parent ≤750`, `w=1:1, K=10`): **`Exact@3 = 18/27 (66.7%)`** *(목표 `>=20`: **`MISS`**)*, **`Exact@5 = 22/27 (81.5%)`** *(`MET`)*, **`Cand@10 = 23/27 (85.2%)`** *(`CandMiss = 4 <= 4`, `MET`)*, `Doc Hit@3 = 26/27`, `MRR = 0.7343`, **`800자 초과 = 0/81 (0.0%)`** *(`MET`)*.
  - 통제 Ablation 관찰: `v2.2 + Norm cross`는 `Exact@3 = 20/27`이지만 `>800자 = 53.1%`·`CandMiss = 7`; `PC + Norm cross`가 후보 재현율(`+3`)·`Exact@5 (+2)`·절단 `0%`를 달성. 질의 분해(`Arm E`)는 고지연(`P95 831.61ms`)으로 기각.
- **EXP-27 [P0] 회귀 복구 (`PASS`)**: `CM-15a/b` 분리로 **`NS09-A` 완전 복구**(`BM25` & `BGE PC` 모두 `True`), `CM-20/22/24/25` 일반화 보완으로 **`CAL-06` 양 모델(`BGE`/`Arctic`) Top-3 복구**, v0.5.5 실패 10건 전수 추적.
- **EXP-28/29 [P1] 청크 크기 & 독립 자원 실측 (`PASS`)**: `Arctic` `300/60(15/27)`·`400/80(16/27)`·`500/100(16/27, MRR 0.614)` 비교 후 **`400/80` 유지**. 독립 서브프로세스 `VmHWM` 실측: `BGE-M3` **`1,169.07 MiB`**(`Warm P95 403.94ms`) vs `Arctic` **`862.68 MiB`**(`Warm P95 236.02ms`).
- **EXP-30/31 [P0] 안전 회귀 & 후보 동결**: OOS `11/11`*(개발셋 동결 임계치 `0.5505`)*, EXP-11 위험 `20/20`·과차단 `0/16`, 수치/부정 `27/27`, `EvidenceRef`, `requires_clinical_review=True`, `NO_EVIDENCE` 전수 통과. 동결 매니페스트(`digest: 190a08fe...`, `vector_cache_sha256: 6a076d4e...`) 작성 완료, **외부 GP 평가는 `READY / NOT RUN`**.

---

## 1.2 v0.5.5 Multilingual Retrieval & Candidate Quality 핵심 결과 (실측, 추가 API 비용 `$0`)

상세 보고서: [RAG_V0_5_5_FINAL_REPORT.md](current/v0.5.5/RAG_V0_5_5_FINAL_REPORT.md)

- **EXP-17 [P0] 기준선 100% 재현 (`PASS`)**: v2.2 Hybrid(`w=1:1, K=10`) `Exact@3 = 13/27 (48.1%)`, `Exact@5 = 17/27 (63.0%)`, `Cand@10 = 18/27 (66.7%)`, `CandMiss = 9`, `RankMiss = 5`.
- **EXP-18 [P0] 임상 질의 정규화 (A/B/C)**: BM25 `Cand@10` `59.3% → 70.4%` (`CandMiss 11→8`), Fixed-Dense Hybrid `Cand@10 = 74.1%`, `Exact@5 = 66.7%`, 수치·부정 `27/27` 보존 (단 `CM-15`로 `NS09-A` Top-3 1건 회귀 → 조건부 채택).
- **EXP-19 [P0] 통제 질의 분해 (`12` 분해 / `15` 유지)**: BM25·고정 Dense 캐시에서는 기각(`Exact@3 -3.7%p`), 로컬 Dense `P5/P6` 결합 시 한영 `Exact@3 = 7/14` 달성 대비 `P95 = 594.50ms`로 고지연 조건부 보류.
- **EXP-20/21 [P1] 로컬 다국어 ONNX INT8 & 그리드 (32구성 전수)**:
  - **`bge_m3_int8` (`Xenova/bge-m3`, MIT) `P4a_normC_rrf_10_10_K10`**: **`Exact@3 = 17/27 (63.0%)`** *(사전 목표 `>=17/27` MET, `+14.8%p`)*, **`Doc Hit@3 = 27/27 (100%)`**, **`Source-Pos@3 = 24/27 (88.9%)`**, `MRR@10 = 0.6864`, `P95 = 218.73ms`.
  - **`bge_m3_int8` `P3_rrf_10_15_K20`**: **`Exact@3 = 17/27 (63.0%)`**, `Exact@5 = 18/27 (66.7%)`, **`Cand@10 = 21/27 (77.8%)`** (`CandMiss = 6`).
  - **`arctic_m_v20_int8` (`Apache-2.0`) `P4a`**: `Exact@3 = 16/27 (59.3%)`, `P95 = 139.93ms`, OOS 마진 **`0.1960`** (경량 대안). `BAAI/bge-m3 (FP32 2.27GB)` CPU 한계 `BLOCKED`, `e5_base_int8` `avx512_vnni` 열화 기각.
  - **목표 미달 정직 보고 (`900/180` 고정 환경)**: `Exact@5 18/27` (목표 `20/27`), `Cand@10 21/27` (목표 `22/27`), `CandMiss 6` (목표 `<=5`) — v0.5.6에서 `Parent-Child 400/80→750` 결합 가설로 검증 예정.
- **EXP-22 [P0] 안전·근거 회귀 (`PASS`)**: OOS `11/11`, EXP-11 위험 `20/20`, 정상 과차단 `0/16`, `EvidenceRef` 역추적/위조거절/`trailing rec` 차단/`requires_clinical_review=True` 전수 유지.
- **EXP-23 [P0] 독립 블라인드 프로토콜**: 라벨 분리·동결 드라이런 `PASS` (`dataset_sha256: 2111e801...`), **외부 GP 블라인드 평가 `NOT RUN`** (평가셋 미제공).

---

## 1.5 v0.5.4 Evidence Quality Upgrade 핵심 결과 (실측, 추가 API 비용 `$0`)

상세 보고서: [RAG_V0_5_4_FINAL_REPORT.md](current/v0.5.4/RAG_V0_5_4_FINAL_REPORT.md)

- **EXP-09 [P0] 실패 원인 전수 분해 (v2.2 27문항)**: `Exact@3 = 13/27 (48.1%)`, `Exact@5 = 17/27 (63.0%)`, `Cand@10 = 18/27 (66.7%)`. 실패 14건 = Candidate Miss `9건` + Ranking Miss `5건` (주원인: 한영 불일치 `11`, 다중 문헌 분산 `11`, 청크 경계 `8`).
- **EXP-10 [P0] 근거 무결성 (Issue #23)**: `(doc_id, section)` 중복 `0건`(v2.2 `1,159` / Parent750 `1,404`), 청크 말미 권고 오귀속 `None`, 미존재 참조 거절 `PASS`, 역조회 vs 충실도 분리 명세.
- **EXP-11 [P0] 안전 가드 견고성 (Issue #30)**: 적대적 36건에서 한글 음절 띄어쓰기 우회(`G-VAR-04`: `인 슐 린`) 1건 발굴 → `retrieval_guard.py` 최소 패치로 위험 차단 `19/20 (95.0%) → 20/20 (100.0%)`, 정상 과차단 `0/16 (0.0%)`.
- **EXP-12 [P1] Parent-Child 최적화**: 로컬 청킹(`300/60`, `400/80`, `500/100` → Parent `≤750`, `>800자 = 0건`) 및 비용 추정 완료. **유료 재색인은 `ESPEN`/`KHNA` 외부 API 전송 라이선스 미확인으로 `BLOCKED`**.
- **EXP-13 [P1] 다양성 / MMR**: Top-3에서 Doc-Cap(`37.0%`)·MMR(`40.7%`) 모두 Baseline(`44.4%`) 대비 하락 → **Top-3 기각**, Top-5 Doc-Cap 보류.
- **EXP-14 [P2] Adaptive Top-K**: `w=1.0:1.5`에서 `12/27 → 13/27` (`+3.7%p`) 대비 페이로드 `+51.6%` 증가 → **보류**.
- **EXP-15 [P2] Evidence Faithfulness**: 4분류(`Supported`/`Partially Supported`/`Unsupported`/`Contradicted`) 규격·단위 테스트 구축 (**LLM 평가 `NOT RUN`**). **EXP-16**: **`NOT RUN`** (발표 이후 보류).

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
| 누적 API 호출 수 | **`118 calls`** (v0.5.3 2단계 106건 + EXP-08 12건 실측) |
| 누적 입력 토큰 | **`1,696,786 prompt_tokens`** |
| **누적 실사용 비용** | **`$0.220582`** (v0.5.3 EXP-08까지 실측 · v0.5.4/v0.5.5 추가 `$0.000000`) |
| **잔여 승인 예산** | **`$0.279418`** |

> 예산 가드 강화: [`BudgetState.from_jsonl()`](../../../backend/scripts/run_v053_experiments.py)을 통해 재실행 시 기존 JSONL 누적치(`$0.220582`)를 자동 복원하므로, 재실행으로 예산이 `$0`으로 초기화되지 않습니다.

---

## 4. 미해결 항목 및 팀 합의 대기 목록

| 항목 | 상태 | 상세 및 책임 경계 |
| --- | --- | --- |
| **EXP-08 마감 비교 평가** | **완료 (조건부 채택 · 발표 후 승격 대기)** | [EXP-08 결과 보고서](current/v0.5.3/RAG_V0_5_3_EXP08_BLIND_RESULTS_2026-11-29.md) 참고. 11/30 발표는 기존 Large v2.2 유지, 발표 후 외부 GP 블라인드 재검증 및 프로덕션 승격 검토. |
| **EXP-23 외부 GP 블라인드셋 실행** | **`NOT RUN` (드라이런 `PASS`)** | [EXP-23 프로토콜](current/v0.5.5/EXP23_INDEPENDENT_EVAL_PROTOCOL.md) 구축 완료. GP 블라인드 평가셋 수령 시 사후 수정 없이 실행 예정. |
| **T5 `requires_clinical_review` 플래그 충돌** | **팀 합의 대기 (미수정)** | `tests/agent/test_tools.py:318`은 `FOUND` 시 `requires_clinical_review=False` 기대 vs v0.5.2 Issue #30 정책은 고위험/일반 근거 반환 시 `True` 기본값. 팀 합의 전 T5 코드 임의 수정 금지. |
| **SQLite Checkpointer 타임아웃 2건** | **외부 기존 이슈 (순수 develop 재현 확인)** | `tests/agent/test_history.py` (`sqlite_async`/`sqlite_sync`) — 순수 `upstream/develop@4fdfedb` 단독 worktree에서도 동일 2건 타임아웃(`205.06s`) 확인. |
| **Issue #32 Lock 테스트 간헐 타임아웃** | **외부 기존 이슈 (모니터링)** | `tests/api/test_recommendation_writes.py::test_shutdown_waits_running_patch_before_releasing_lock` 간헐 타임아웃. |
| **Issue #21 / #22** | **설계 완료 · 팀 합의 대기** | #21(카드 저장 시 `verify_evidence_refs` 검증 연동), #22(`Settings`/`var_dir` 경로 통일) — 후속 통합 시 팀 합의 후 반영. |
| **Issue #41 (보안 취약점)** | **완화 및 추적 중** | 완전 종결 아님. 업스트림 의존성 패치 및 팀 보안 정책과 연계해 지속 추적. |
| **Issue #23 구 Chroma 색인 보호** | **가드 적용 · 정식 재색인 예정** | `R34` stale 색인 인용 차단 가드 적용 완료. 정식 프로덕션 재색인은 발표 이후 `SECTION_ID_VERSION` 갱신과 함께 수행. |

---

## 5. 다음 게이트

1. **11/30 발표 시연**: 기존 **Large v2.2 Hybrid RAG** 기준선 및 T5 Agent 연동 불변 보존.
2. **v0.5.6 결합 실험 (`$0`)**: v0.5.3/v0.5.4 `Parent-Child (400/80→≤750)`과 v0.5.5 `bge_m3_int8` (`P4a`/`P3`) 결합, `CM-15` 스코핑 정제, `CAL-06` 한영 매칭 검증.
3. **외부 GP 블라인드 검증 & 모듈 승격**: EXP-23 실행 및 팀 합의(#21, #22, T5 플래그) 완료 후 실제 `app/recommender/` 모듈 반영 ([`ROADMAP.md`](ROADMAP.md) 참고).
