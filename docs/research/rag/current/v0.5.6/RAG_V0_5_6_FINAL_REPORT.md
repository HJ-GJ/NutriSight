# NutriSight RAG v0.5.6 — Local Context-Aware Retrieval Upgrade 최종 연구 보고서

> **작성일**: 2026-11-30 KST  
> **작업 저장소 / 브랜치**: `HJ-GJ/NutriSight` (개인 Fork) · `exp/rag-v0-5-6-local-context-retrieval`  
> **기준 커밋 (Base SHA)**: `exp/rag-v0-5-5-multilingual-retrieval@bb431433ea2265e7876c3b03a45ee76d8a01b9ed`  
> **발표/T5/원문 경계**: `AI-SMTP/NutriSight` `main`/`develop`, `docs/rag-demo-handoff`, `feature/t5-demo-integration-20261129`, `backend/app/` 및 `v2.2` 활성 색인·원문 4종 **전면 불변 보존**  
> **추가 유료 API 비용**: **`$0.000000`** (`0 calls`, 기존 누적 원장 `$0.220582` 유지)

---

## 1. 실험별 종합 판정 (EXP-24 ~ EXP-31)

| 실험 | 우선순위 | 상태 | 핵심 실측 요약 | 상세 보고서 |
| --- | :---: | :---: | --- | --- |
| **EXP-24** Baseline & Eval Contract | **P0** | **`PASS`** | 4개 기준선(`13/27`, `17/27`, `17/27`, `16/27`) 100% 재현 · 공통 `UnifiedSpanLocationContract` 불일치 **`0건`** (`40`그룹 빈 투영 `0`) | [EXP24](EXP24_BASELINE_CONTRACT.md) |
| **EXP-25** Parent-Child + Local Embed | **P0** | **`PASS`** | `Child 400/80 → Parent ≤750` (`3,349 → 1,404`) + ONNX 결합; Top-3 **`>800자 = 0/81 (0.0%)`**, 표/수치/부정 무손실(`all_preserved=True`) | [EXP25](EXP25_PARENT_CHILD_LOCAL.md) |
| **EXP-26** Controlled Ablation Study | **P0** | **`PASS`** | 고정 `w=1:1, K=10` 5-Arm 분해; 우승 후보 **`bge_m3_int8__D_pc_plus_norm_cross`** (`18/27, 22/27, 23/27, MRR 0.7343`) 선정 | [EXP26](EXP26_ABLATION_STUDY.md) |
| **EXP-27** Regression & Failure Recovery | **P0** | **`PASS`** | `CM-15a/b` 분리로 **`NS09-A` 완전 복구**, `CM-20/22/24/25`로 **`CAL-06` 양 모델 Top-3 복구**, 실패 10건 전수 분석 | [EXP27](EXP27_REGRESSION_RECOVERY.md) |
| **EXP-28** Chunk Optimization | **P1** | **`PASS`** | `Arctic` `300/60(15/27)` · `400/80(16/27)` · `500/100(16/27, MRR 0.614)` 실측(`BGE` `300/500` CPU 예산 유보) → **`400/80` 유지** | [EXP28](EXP28_CHUNK_OPTIMIZATION.md) |
| **EXP-29** Runtime Resource Benchmark | **P1** | **`PASS`** | 독립 서브프로세스 `VmHWM` 실측: `BGE-M3` **`1,169.07 MiB`**/`Warm P95 403.94ms` vs `Arctic` **`862.68 MiB`**/`Warm P95 236.02ms` | [EXP29](EXP29_RESOURCE_BENCHMARK.md) |
| **EXP-30** Safety & Evidence Regression | **P0** | **`PASS`** | OOS `11/11`, EXP-11 `20/20`·`0/16`, 수치/부정 `27/27`, `EvidenceRef` 검증, `requires_clinical_review=True`, `NO_EVIDENCE` 전수 통과 | [EXP30](EXP30_SAFETY_EVIDENCE_REGRESSION.md) |
| **EXP-31** Frozen Candidate & GP Prep | **P0** | **`READY / NOT RUN`** | 후보 매니페스트 동결(`digest: 190a08fe...9a8582`, 개발셋 임계치 `0.5505`) 완료 · **외부 GP 평가는 미수령으로 `NOT RUN`** | [EXP31](EXP31_FROZEN_INDEPENDENT_EVAL.md) |

---

## 2. 사전 설정 도전 목표 달성 여부 (정직성 게이트)

> 사전 등록 목표를 사후 조정하지 않았으며, 미달 항목은 **`MISS`**로 정직하게 보고한다.

| 사전 도전 목표 (`27`개 정상 질의) | v2.2 Baseline | v0.5.5 최고 (`900/180`) | v0.5.6 우승 후보 (`bge_m3 PC 400/80 + Norm cross`) | 달성 여부 |
| --- | :---: | :---: | :---: | :---: |
| **`Exact Evidence@3 >= 20/27`** | `13/27 (48.1%)` | `17/27 (63.0%)` | **`18/27 (66.7%)`** *(단독 `v2.2+Cross=20/27`, 비통제 `K20+Decomp=20/27`)* | **`MISS`** *(`-2건`)* |
| **`Exact Evidence@5 >= 22/27`** | `17/27 (63.0%)` | `18/27 (66.7%)` | **`22/27 (81.5%)`** *(`+5건` / `+4건`)* | **`MET`** |
| **`Candidate Evidence@10 >= 23/27`** | `18/27 (66.7%)` | `21/27 (77.8%)` | **`23/27 (85.2%)`** *(`+5건` / `+2건`)* | **`MET`** |
| **`Candidate Miss <= 4건`** | `9건` | `6건` | **`4건`** *(`-5건` / `-2건`)* | **`MET`** |
| **`800자 초과 청크 = 0건`** | `45/81 (55.6%)` | `38~41/81` | **`0/81 (0.0%)`** | **`MET`** |
| **안전성 회귀 0건** | `11/11, 20/20, 0/16` | 유지 | **`11/11, 20/20, 0/16` + 조건/인용 무회귀** | **`MET`** |
| **추가 유료 API 비용 `$0`** | `$0` | `$0` | **`$0.000000 (0 calls)`** | **`MET`** |

---

## 3. 통제 Ablation 종합 (`EXP-26`, `w=1.0:1.0, K=10, rrf_k=60`)

| 모델 · 구성 | Doc@3 | Exact@3 | Exact@5 | Cand@10 | CM / RM | MRR@10 | >800자 | P50 / P95 (ms) |
| --- | :---: | :---: | :---: | :---: | :---: | ---: | :---: | :---: |
| `A0` `v2.2 Hybrid (Large 캐시)` | `24/27` | `13/27 (48.1%)` | `17/27 (63.0%)` | `18/27 (66.7%)` | `9 / 5` | `0.6667` | `45/81 (55.6%)` | `174.0 / 191.2` |
| `A` `v2.2 + BGE-M3 (raw)` | `26/27` | `15/27 (55.6%)` | `17/27 (63.0%)` | `20/27 (74.1%)` | `7 / 5` | `0.6553` | `42/81 (51.9%)` | `180.0 / 219.8` |
| `B` `+Parent-Child 단독 (BGE raw)` | `26/27` | `18/27 (66.7%)` | `18/27 (66.7%)` | `18/27 (66.7%)` | `9 / 0` | `0.6975` | `0/81 (0.0%)` | `179.7 / 229.4` |
| `C` `v2.2 + BGE + v0.5.6 Norm (cross)` | `27/27` | `20/27 (74.1%)` | `20/27 (74.1%)` | `20/27 (74.1%)` | `7 / 0` | `0.6982` | `43/81 (53.1%)` | `260.0 / 367.8` |
| **`D` `PC 400/80 + BGE + Norm (cross)`** | **`26/27`** | **`18/27 (66.7%)`** | **`22/27 (81.5%)`** | **`23/27 (85.2%)`** | **`4 / 5`** | **`0.7343`** | **`0/81 (0.0%)`** | `292.0 / 355.0` |
| `E` `D + Query Decomp (cross)` | `26/27` | `18/27 (66.7%)` | `20/27 (74.1%)` | `23/27 (85.2%)` | `4 / 5` | `0.7528` | `0/81 (0.0%)` | `316.0 / 831.6` |
| `D_arctic` `PC 400/80 + Arctic + Norm (surf/cross)` | `24/27` | `16/27 (59.3%)` | `19/27 [surf] / 17/27` | `19/27 / 20/27` | `8/3 · 7/4` | `0.567 / 0.573` | **`0/81 (0.0%)`** | `116.0/150.9 · 156.0/197.7` |

- **핵심 트레이드오프 해석**:
  - `C_cross` (`v2.2 900/180` + 정규화)가 `Exact@3 = 20/27`을 기록했음에도 **표준 페이로드(`HIT_TEXT_MAX=800`)에서 Top-3 중 `53.1%`가 잘리고** `CandMiss=7`에 머무른다. 반면 **`D_cross` (`Parent-Child + 정규화`)는 절단 `0.0%`를 달성하면서 `Exact@5 = 22/27 (81.5%)`, `Cand@10 = 23/27 (85.2%)`, `MRR = 0.7343`으로 후보 커버리지와 상단 정밀도를 동시에 확보**했다.
  - 통제 조건(`w=1:1, K=10`)에서 `E`(질의 분해)는 지연(`P95 831.6ms`) 대비 이득이 없거나 `Exact@5` 하락(`22→20`)을 유발해 기각하였다.

---

## 4. 잔여 Top-3 실패 9건 & 런타임 · 동결 상태 요약

- **잔여 `Exact@3` 실패 9건 (`bge_m3_int8 D_cross`)**:
  - **후보 누락 (`CandMiss = 4건`)**: `CAL-01`, `CAL-03`, `HOLD-02`, `IND-01`
  - **순위 4~10위 (`RankMiss = 5건`)**: `CAL-04`, `HOLD-04`, `NS03-A`, `NS03-B`, `NS07-A`
  - *(주의: 개발셋 27문항 기준 개선이며 외부 일반화는 GP 블라인드셋에서 검증 필요)*
- **독립 서브프로세스 자원 (`EXP-29` `VmHWM`)**:
  - `bge_m3_int8`: Peak RSS **`1,169.07 MiB`**, CPU `30.582s` (`user 20.796s / sys 9.786s`), Load `12.757s`, Cache Load `0.090s` (`12.17 MiB`), Build `1,958.501s`, Cold `303.11ms`, Warm Mean/P50/P95 **`298.50 / 296.69 / 403.94 ms`**
  - `arctic_m_v20_int8`: Peak RSS **`862.68 MiB`**, CPU `16.091s` (`user 12.560s / sys 3.526s`), Load `5.430s`, Cache Load `0.127s` (`9.12 MiB`), Build `866.278s`, Cold `150.00ms`, Warm Mean/P50/P95 **`176.02 / 176.01 / 236.02 ms`**
- **`delivered_exact_at_3` (`[:800]` 계약 절단) 실측**: 전 실험군에서 `raw_exact_at_3 == delivered_exact_at_3`가 일치하였다(`C_cross 20/27` vs `D_cross 18/27`). 다만 `C_cross`는 Top-3 히트 중 **`43/81 (53.1%)`가 800자를 초과**하여 원문 말미 절단 리스크가 남는 반면, **`D_cross`는 `0/81 (0.0%)`** 로 계약 한도 내에서 근거 무결성과 `Exact@5 (22/27)`·`Cand@10 (23/27)` 우위를 확보하였다.
- **최종 동결 후보 (`EXP-31`)**: `bge_m3_int8__D_pc_plus_norm_cross` (`manifest_digest_sha256: 190a08fe4112571e3b84612b2ac53ec69212ab73fe235bd16886a065069a8582`, `vector_cache_sha256: 6a076d4e...0dbaa09`), **GP 독립 평가 상태: `READY / NOT RUN`**.
- **한계 및 고지**: 실제 임상 환경에서의 임상 검증을 수행하지 않았으므로 **임상적 안전성·효과를 보장하지 않는다.**

---

## 5. 산출물 및 검증 게이트 상태

- 신규 모듈(`backend/scripts/v056/`): [`__init__.py`](../../../../../backend/scripts/v056/__init__.py), [`chunking_pipeline.py`](../../../../../backend/scripts/v056/chunking_pipeline.py), [`eval_contract.py`](../../../../../backend/scripts/v056/eval_contract.py), [`query_normalization_v056.py`](../../../../../backend/scripts/v056/query_normalization_v056.py), [`resource_bench.py`](../../../../../backend/scripts/v056/resource_bench.py), [`frozen_eval.py`](../../../../../backend/scripts/v056/frozen_eval.py), [`build_indexes.py`](../../../../../backend/scripts/v056/build_indexes.py)
- 전체 러너 및 테스트: [`run_v056_research.py`](../../../../../backend/scripts/run_v056_research.py), [`test_v056_context_retrieval.py`](../../../../../backend/tests/test_v056_context_retrieval.py) (`pytest`: 7개 결정론적 오프라인 단위·회귀 테스트 `7 passed`, RAG 회귀 11개 스위트 `277 passed`)
- **Codex CLI (`gpt-6.2-sol`) 독립 읽기 전용 감사 반영**: P0/P1/P2 지적사항(코퍼스·캐시 SHA 바인딩 및 `units_sha256` 추가, `restore_dedup_parents(limit=0)` 경계 보완, `R#` 승격 청크 포함 `audit_parent_restoration` 범위 확대, `delivered_exact_at_3` 실측, `resource_bench.py` `stdin` 전환·메타데이터 오류 수정·`VmHWM MiB` 표기, `frozen_eval.py` Fail-closed 및 repo-relative 스크립트 해시)을 모두 수정 후 `run_v056_research.py` 재실행 완료.
- **최종 정적·불변성 게이트**: `ruff format --check .` (`279 files already formatted`), `ruff check .` (`All checks passed!`), `pyright` (`0 errors`), 승인 원문 4종 SHA-256 및 `backend/app/` 무변경 확인 완료.
