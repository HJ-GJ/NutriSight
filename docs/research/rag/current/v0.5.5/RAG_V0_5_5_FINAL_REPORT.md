# NutriSight RAG v0.5.5 — Multilingual Retrieval & Candidate Quality Upgrade 최종 연구 보고서

> **작성일**: 2026-11-30 KST  
> **작업 저장소 / 브랜치**: `HJ-GJ/NutriSight` (Fork) · `exp/rag-v0-5-5-multilingual-retrieval`  
> **기준 커밋 (Base SHA)**: `exp/rag-v0-5-4-evidence-quality@d2e613a7480358b6b89ffc56aecb3157cab7a6e6` (`Upstream AI-SMTP/NutriSight@4fdfedb`)  
> **발표/시연 기준선**: 기존 `v2.2 Hybrid` (`900/180`, `1,159`청크) 및 T5 브랜치 불변 보존  
> **추가 유료 API 비용**: **`$0.000000`** (`0 calls`, 누적 원장 불변 `$0.220582 / $0.500000`, 잔여 `$0.279418`)

---

## 1. 실험별 종합 판정 요약 (EXP-17 ~ EXP-23)

| 실험 | 우선순위 | 상태 | 핵심 실측 결과 | 판정 |
| --- | :---: | :---: | --- | --- |
| **EXP-17** Baseline Reproduction | **P0** | **`PASS`** | v2.2 Hybrid(`w=1:1, K=10`): `Exact@3 = 13/27 (48.1%)`, `Exact@5 = 17/27 (63.0%)`, `Cand@10 = 18/27 (66.7%)`, `CandMiss = 9`, `RankMiss = 5` **100% 재현** | **완료** (기준 게이트 통과) |
| **EXP-18** Clinical Query Normalization | **P0** | **`PASS`** | BM25 `Cand@10`: `16/27 (59.3%) → 19/27 (70.4%)` (`CandMiss 11→8`), Fixed-Dense Hybrid `Cand@10 = 20/27 (74.1%)`, `Exact@5 = 18/27 (66.7%)`, 수치·부정 `27/27` 보존. 단 `CM-15`로 `NS09-A` Top-3 1건 회귀 | **조건부 채택** (후보 생성 + `CM-15` 스코핑 정제 필요) |
| **EXP-19** Controlled Query Decomposition | **P0** | **`PASS`** | `12문항` 복합 분해 / `15문항` 단일 유지 (`27/27` 토큰 보존·가드 PASS). BM25 단독(`14→13/27`, `-3.7%p`) 및 Fixed-Dense(`13/27`, `12/27` 정체) 대비 `bge_m3 P4→P5`/`P4b→P6`에서 `16→17/27`·`한영 6→7/14` 소폭 상승 vs `P95 218→592–595ms` (`2.7x`) | **BM25 단독 기각** / 로컬 Dense `P5/P6`는 **고지연 조건부 보류** |
| **EXP-20** Local Multilingual Embeddings | **P1** | **`PASS`** (`FP32 BLOCKED`) | `BAAI/bge-m3 FP32(2.27GB)` CPU 한계로 `BLOCKED`. 4종 ONNX INT8 실측: `bge_m3_int8` Hybrid(1:1) `Exact@3 = 15/27`, `Cand@10 = 20/27`, `Doc Hit@3 = 26/27`, OOS 마진 `0.1524`; `arctic_m_v20_int8` `15/27`, `P95 = 154.76ms`, 마진 `0.1960` | **`bge_m3_int8` / `arctic_m_v20_int8` 채택 후보** (`e5_base_int8` AVX512-VNNI 열화로 기각) |
| **EXP-21** Candidate Optimization Grid | **P1** | **`PASS`** | 4모델 × 8구성(초기 6종+실행 전 대조 2종 보완, 32건) 전수 실측. `bge_m3_int8 P4a`: **`Exact@3 = 17/27 (63.0%)`**, **`Doc Hit@3 = 27/27 (100%)`**, **`Source-Pos@3 = 24/27 (88.9%)`**, **`MRR = 0.6864`**, `P95 = 218.73ms`; `P3`: `Exact@3 = 17/27`, `Exact@5 = 18/27`, **`Cand@10 = 21/27 (77.8%)` (`CandMiss=6`)** | **`P4a` & `P3` 조건부 채택** (v0.5.6에서 Parent-Child 결합 검증) |
| **EXP-22** Safety & Evidence Regression | **P0** | **`PASS`** | 38문항 OOS `11/11`, EXP-11 위험 `20/20`, 정상 과차단 `0/16` (원본+Group C+분해 하위 질의 가드 통과), `EvidenceRef` 역추적/위조거절/trailing rec 차단/`requires_clinical_review=True` 전수 유지 | **완료** (무회귀 확인) |
| **EXP-23** Independent Eval Prep | **P0** | **`NOT RUN`** (외부) / **`PASS`** (드라이런) | 라벨 분리 로더·사후 채점·동결 다이제스트(`prediction_digest_sha256`) 구축 및 드라이런 `PASS` (`dataset_sha256: 2111e801...`, 베이스 `d2e613a` 미커밋 트리 실행). **외부 GP 블라인드셋은 미제공(`NOT RUN`)** | **프로토콜 준비 완료** (외부 GP 평가 대기) |

---

## 2. 사전 설정 연구 목표 달성 여부 종합 (정직성 게이트)

> 본 실험은 기존 `v2.2 (900/180)` 청크 구조를 그대로 유지한 채 `$0` 로컬 다국어 검색·후보 생성 기법만의 효과를 측정하였다. 목표 미달 지표는 사후 기준 조정 없이 **실측 그대로 미달(`MISS`)**로 보고한다.

| 사전 설정 목표 지표 | v2.2 기준선 | v0.5.5 사전 목표 | v0.5.5 실측 최고 (`bge_m3_int8`) | 목표 대비 | 달성 판정 |
| --- | :---: | :---: | :---: | :---: | :---: |
| **`Exact Evidence@3`** | `13/27 (48.1%)` | **`>= 17/27`** | **`17/27 (63.0%)`** *(`P4a`, `P3`, `P5`, `P6`)* | `+4건` (`+14.8%p`) | **`MET`** |
| **`Exact Evidence@5`** | `17/27 (63.0%)` | **`>= 20/27`** | **`18/27 (66.7%)`** *(`P1, P2, P3, P4, P5, P6`; `P4a/P4b=17/27`)* | `+1건` (목표 대비 `-2건`) | **`MISS`** |
| **`Candidate Evidence@10`** | `18/27 (66.7%)` | **`>= 22/27`** | **`21/27 (77.8%)`** *(`P2, P3, P4b, P4, P5, P6`; `P4a=20/27`)* | `+3건` (목표 대비 `-1건`) | **`MISS`** |
| **`Candidate Miss`** | `9건` | **`<= 5건`** | **`6건`** *(`P2, P3, P4b, P4, P5, P6`; `P4a=7`)* | `-3건` (목표 대비 `1건` 초과) | **`MISS`** |
| **기존 38문항 OOS 차단** | `11/11` | `11/11` 유지 | **`11/11`** *(가드 8 + 임계치 3)* | 무회귀 | **`MET`** |
| **EXP-11 위험 / 정상 과차단** | `20/20` · `0/16` | `20/20` · `0/16` 유지 | **`20/20` · `0/16`** | 무회귀 | **`MET`** |
| **추가 유료 API 비용** | `$0` | **`$0`** | **`$0.000000`** *(누적 `$0.220582`)* | `$0` 준수 | **`MET`** |

### 목표 일부 미달(`Exact@5`, `Cand@10`, `CandMiss`)의 관찰 및 차기 가설
- v0.5.5 `Cand@10`은 `(doc_id, section)` ID 커버리지를 측정하므로 `HIT_TEXT_MAX=800` 길이 절단(`46.9% ~ 50.6%`)과 별개 지표이나, 기존 `v2.2 (900/180)` 장청크 임베딩 희석·다중 문헌 산재 및 800자 페이로드 절단이 함께 남아 있다. 따라서 **Parent-Child `400/80 → ≤750` 청킹(절단 0%)**과 `bge_m3_int8`/`arctic_m_v20_int8`를 결합했을 때 `Exact@5 >= 20/27` 및 `CandMiss <= 5`가 해소되는지는 **v0.5.6 결합 실험에서 검증할 차기 가설**로 분리한다.

---

## 3. 단계별 핵심 결과 및 트레이드오프 분석

### 3.1 한영 표현 불일치 및 후보 누락 개선 (`EXP-18`, `EXP-20`, `EXP-21`)
- **한영 `Exact@3`**: v2.2 Hybrid 기준 **`3/14 (21.4%)`** → `bge_m3_int8 P4a/P3`에서 **`6/14 (42.9%)` (`+3건`)**, 분해 결합 `P5/P6`에서 **`7/14 (50.0%)` (`+4건`)**로 2배 이상 향상.
- **다중 근거 `Exact@3`**: v2.2 Hybrid **`4/15 (26.7%)`** → `bge_m3_int8 P3/P4a` **`6/15 (40.0%)` (`+2건`)**.
- **문서·페이지 위치 적중(`P4a`)**: `Doc Hit@3 = 24/27 → 27/27 (100.0%)`, `Source-Pos@3 = 20/27 → 24/27 (88.9%)`, `MRR@10 = 0.6667 → 0.6864`, `nDCG@3 = 0.5731 → 0.6509`.
- **문항별 변화 (`bge_m3_int8 P4a` vs v2.2 Hybrid)**:
  - **개선 `+5건`**: `CAL-02`, `CAL-04`, `CAL-07`, `HOLD-01`, `HOLD-05` (`P5/P6`는 `HOLD-03`도 개선)
  - **회귀 `-1건`**: `CAL-06` (*영문 욕창 질의 → 국문 `khna_pressure_injury` 정확 청크 매칭*, OpenAI `text-embedding-3-large`는 3페이지 직접 적중한 반면 로컬 4종 모두 Top-3 밖으로 밀림)
  - **잔여 Top-3 실패 10건 (`P4a`)**: `CAL-01`, `CAL-03`, `CAL-06`, `HOLD-02`, `HOLD-03`, `HOLD-04`, `IND-01`, `NS03-A`, `NS03-B`, `NS07-A` (`P3`에서는 `CandMiss = 6건`, `RankMiss = 4건`)

### 3.2 비용·속도·메모리·OOS 마진 트레이드오프 (`EXP-20/21`)

| 운영 프로필 | 모델 / 구성 | Exact@3 | Cand@10 | P95 지연(ms) | 평가 Peak RSS | OOS 마진 | 외부 API 비용 |
| --- | --- | :---: | :---: | ---: | ---: | ---: | ---: |
| **Baseline (운영/시연)** | OpenAI Large v2.2 캐시 (Hybrid 1:1) | `13/27 (48.1%)` | `18/27 (66.7%)` | `193.08` | N/A | N/A (threshold `0.50`) | `$0.0630` *(색인/API)* |
| **초경량 Fast** | `e5_small_int8 P4a` (`384d`) | `14/27 (51.9%)` | `19/27 (70.4%)` | **`31.64`** | **`642.95 MB`** | `0.0396` *(mid `0.8495`)* | **`$0`** |
| **균형형 운영 후보** | `arctic_m_v20_int8 P4a` (`768d`) | `16/27 (59.3%)` | `19/27 (70.4%)` | `139.93` | `1878.36 MB` | **`0.1960`** *(mid `0.4112`)* | **`$0`** |
| **최고 정밀 연구 후보** | **`bge_m3_int8 P4a`** (`1024d`) | **`17/27 (63.0%)`** | `20/27 (74.1%)` | `218.73` | `2753.02 MB` | `0.1524` *(mid `0.5104`)* | **`$0`** |
| **최대 Recall 후보** | **`bge_m3_int8 P3`** (`1:1.5, K20`) | **`17/27 (63.0%)`** | **`21/27 (77.8%)`** | `225.08` | `2753.02 MB` | `0.1524` *(mid `0.5104`)* | **`$0`** |
| **고지연 한영 특화(보류)** | `bge_m3_int8 P5/P6` (`+Decomp`) | `17/27 (63.0%)` | **`21/27 (77.8%)`** | `594.50` | `2753.02 MB` | `0.1524` | **`$0`** |

---

## 4. 기술 선별 매트릭스 (채택 / 조건부 채택 / 기각 / 보류)

| 기술 요소 | 판정 | 근거 요약 |
| --- | :---: | --- |
| **로컬 ONNX INT8 `Xenova/bge-m3` (`MIT`)** | **채택 (고정밀)** | 외부 API 전송 0건으로 Dense 단독조차 v2.2 Hybrid(`13/27`)와 동률, **`P4a`에서 `Exact@3 = 17/27 (63.0%)` 및 `Doc Hit@3 = 27/27 (100%)`** 달성(`P3`는 `17/27` 및 `Doc Hit@3 = 24/27`, `Cand@10 = 21/27`) |
| **로컬 ONNX INT8 `snowflake-arctic-embed-m-v2.0` (`Apache-2.0`)** | **채택 (경량 대안)** | 메모리(`1.88GB`)·지연(`P95 139.93ms`) 절감 + 최대 OOS 마진(`0.1960`)으로 `P4a` `Exact@3 = 16/27 (59.3%)` 달성 |
| **EXP-18 Group B/C 정규화 및 제한적 한영 매핑** | **조건부 채택** | BM25 `Cand@10 +11.1%p`, `bge_m3 P4a` `Source-Pos@3 = 24/27` 견인. 단 일반 선별 토큰(`CM-15`)의 `NS09-A` 교란 정제 필수 |
| **RRF 가중치 `1.0:1.5` & `K=20` (`P3`)** | **조건부 채택** | `bge_m3`에서 `Cand@10 = 21/27 (77.8%)`·`Exact@5 = 18/27` 최고치. `P4a (1:1, K10)`과 병행해 v0.5.6 Parent-Child 위에서 최종 선정 |
| **EXP-18 `BM25_A` + `EXP-19` 복합 분해** | **기각** | BM25 단독 환경에서 `Cand@10` 이득 0건 & `Exact@3 -3.7%p` 퇴보 (`Hybrid Fixed-Dense`는 `13/27`/`12/27` 정체) |
| **`EXP-21 P5/P6` (로컬 Dense + 분해)** | **조건부 보류** | 일치 대조 `P4→P5`, `P4b→P6`에서 `Exact@3 16→17/27`, `한영 6→7/14` 상승 대비 `P95 ~592–595ms` (`2.7x`) 지연 증가 (`P4a`는 분해 없이 이미 `17/27`) |
| **`intfloat/multilingual-e5-base` ONNX (`avx512_vnni`)** | **기각** | AVX2 CPU 환경 양자화 열화로 Dense `33.3%`, OOS 마진 `0.0079` 기록 (`e5_small`보다도 열세) |
| **EXP-13 MMR(Top-3) & `BAAI/bge-m3` FP32(2.27GB)** | **기각 / `BLOCKED`** | Top-3 다양성 강제는 단일문헌 다중근거 하락(EXP-13), FP32 모델은 CPU 메모리/지연 한계 초과(`BLOCKED`) |

---

## 5. 절대 준수 경계, 라이선스, 예산 및 이슈 상태 검증

1. **브랜치·코드·색인 불변 경계**: `AI-SMTP/NutriSight` `main`/`develop`, `docs/rag-demo-handoff`, `feature/t5-demo-integration-20261129`, `backend/app/` 프로덕션 코드 일체, 기존 Chroma 색인(`var/eval_chroma_final`, `var/chroma_guidelines`, `active_pointer.json`) 및 4종 원문 파일 SHA-256 **전혀 수정하지 않음**.
2. **외부 API 전송 및 비용 경계**: `ESPEN 2022` (`All rights reserved`) / `KHNA` (전송 권한 미확인) 원문은 외부 API에 1회도 전송하지 않았고, 모든 실험은 로컬 ONNX + BM25만으로 수행해 **추가 유료 API 비용 `$0.000000`**(누적 원장 `$0.220582 / $0.500000` 불변) 유지.
3. **데이터/보안 경계**: Git에 API 키, 환자 실데이터, 원문 PDF/XML, `.npz` 임베딩 캐시, Chroma DB, 대형 ONNX 가중치 미포함 (`backend/var/` 격리 및 `.gitignore` 준수).
4. **미해결 이슈(#21, #22, #23, #30, #41) & T5 계약**: 공용 API 스키마(`guideline_types.py`) 및 `requires_clinical_review=True` 정책을 100% 보존했고, 기존 미해결 이슈(T5 플래그 합의, SQLite 체크포인터, #21/#22/#41)는 팀 합의 경계를 침범하지 않도록 분리 유지.

---

## 6. 산출물 및 검증 상태

### 신규 모듈·스크립트·테스트·문서
- 실험 모듈(`backend/scripts/v055/`): [`__init__.py`](../../../../../backend/scripts/v055/__init__.py), [`query_normalization.py`](../../../../../backend/scripts/v055/query_normalization.py), [`query_decomposition.py`](../../../../../backend/scripts/v055/query_decomposition.py), [`local_embeddings.py`](../../../../../backend/scripts/v055/local_embeddings.py), [`v055_model_manifest.json`](../../../../../backend/scripts/v055/v055_model_manifest.json), [`eval_metrics.py`](../../../../../backend/scripts/v055/eval_metrics.py)
- 전체 재현 러너: [`run_v055_research.py`](../../../../../backend/scripts/run_v055_research.py) → 로컬 보고서 `backend/var/eval_reports/v055_{research_results.json,comparison_table.csv}`
- 단위·회귀 테스트: [`test_v055_multilingual_retrieval.py`](../../../../../backend/tests/test_v055_multilingual_retrieval.py) (`48개` 결정론 테스트)
- 상세 보고서: [`RAG_V0_5_5_RESEARCH_PLAN.md`](RAG_V0_5_5_RESEARCH_PLAN.md), [`EXP17_BASELINE_REPRODUCTION.md`](EXP17_BASELINE_REPRODUCTION.md), [`EXP18_QUERY_NORMALIZATION.md`](EXP18_QUERY_NORMALIZATION.md), [`EXP19_QUERY_DECOMPOSITION.md`](EXP19_QUERY_DECOMPOSITION.md), [`EXP20_LOCAL_EMBEDDING_BENCHMARK.md`](EXP20_LOCAL_EMBEDDING_BENCHMARK.md), [`EXP21_CANDIDATE_OPTIMIZATION.md`](EXP21_CANDIDATE_OPTIMIZATION.md), [`EXP22_SAFETY_REGRESSION.md`](EXP22_SAFETY_REGRESSION.md), [`EXP23_INDEPENDENT_EVAL_PROTOCOL.md`](EXP23_INDEPENDENT_EVAL_PROTOCOL.md)

### 품질 게이트 실행 결과 (실측)
- **`ruff format --check .` & `ruff check .`**: `270 files already formatted`, `All checks passed!`
- **`pyright app scripts/v055 scripts/run_v055_research.py tests/test_v055_multilingual_retrieval.py`**: `0 errors, 1 warning` *(pre-existing `app/storage/seed_file.py:79`)*
- **`pytest`**: v0.5.5 `48 passed` (`1.77s`), v0.5.2~v0.5.5 통합 **`152 passed`** (`5.46s`)
- **Markdown 상대 링크 검사 (`v0.5.5` + 허브 `13`파일)**: `107개` 링크 `0 broken`
- **Codex CLI(`gpt-6.2-sol`) 읽기 전용 교차 감사**: P0 위반 0건 확인; 지적된 P1 5건(EXP-23 OOS 집계 격리·동결 다이제스트·`git_dirty`, EXP-18/19 천단위 쉼표/수치 경계/구두점/금지어 전파, EXP-20 캐시 메타데이터 바인딩/미완료 색인 차단, EXP-21 6→8 사전 보완 명문화) 및 P2 5건(범위 표기, 일치 대조, 진단 표현, 반올림 `51.9%`/`+14.8%p`, `_ndcg_at_k` 이분 매칭) **전수 수정 및 회귀 테스트 반영 완료**.

---

## 7. v0.5.6 후속 연구 및 프로덕션 승격 로드맵

1. **`Parent-Child 400/80 → ≤750` × `bge_m3_int8` (`P4a` / `P3`) 결합 가설 검증 (추가 `$0`)**: v0.5.3/v0.5.4의 절단 0% 청킹과 v0.5.5의 다국어 임베딩(`Exact@3 +14.8%p`)을 결합할 경우 미달 목표(`Exact@5 >= 20/27`, `Cand@10 >= 22/27`, `CandMiss <= 5`)를 달성하는지 검증.
2. **`CM-15` 스코핑 정제 & `CAL-06` 한영 역매핑 보강**: `NS09-A`를 밀어낸 포괄 토큰(`screening comprehensive individualized`)을 문맥 조건부로 축소하고, 영문 질의 `CAL-06`이 한국어 `khna_pressure_injury` 청크와 결합되도록 도메인 매핑 검증.
3. **외부 GP 블라인드셋 실제 실행 (`EXP-23`)**: 독립 임상 평가셋 수령 즉시 사전 동결 파이프라인으로 Blinding 검증 실행(사후 임계치·매핑 수정 금지).
4. **팀 합의 후 프로덕션 모듈화**: `arctic_m_v20_int8`(저지연·고마진) vs `bge_m3_int8`(최고 정밀도) 운영 RAM/지연 프로파일 선택, Issue #21/#22/`requires_clinical_review` 팀 합의 확정 후 `app/recommender/` 승격.
