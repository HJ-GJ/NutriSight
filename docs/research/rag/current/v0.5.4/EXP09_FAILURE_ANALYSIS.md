# EXP-09 — Retrieval Failure Analysis [P0]

> **실험일**: 2026-11-30 KST  
> **브랜치**: `exp/rag-v0-5-4-evidence-quality`  
> **평가셋**: v2.2 기존 38문항 중 정상 질의 **27문항** (`evaluation-questions.json` + `text-embedding-3-large.json` 캐시)  
> **비용**: `$0.000000` (Dense 캐시 + 로컬 BM25, 유료 API 호출 `0회`)  
> **상태**: **`PASS`** (기준선 `Exact@3 = 13/27 (48.1%)`, `Candidate@10 = 18/27 (66.7%)` 100% 재현 후 전수 원인 분해 완료)

---

## 1. 기준선 재현 요약 (Hybrid `w_bm25=1.0, w_dense=1.0, rrf_k=60`)

| 지표 | 실측 결과 (27문항) | v2.2 공식 기준선 대조 |
| --- | --- | --- |
| Exact Evidence@3 (Raw / GLIM Mapped) | **`13/27 (48.1%)`** / `13/27 (48.1%)` | `48.1%` (**정확 일치**) |
| Exact Evidence@5 (Mapped) | **`17/27 (63.0%)`** | Top-3 대비 `+14.9%p` (`+4건`) |
| Candidate Evidence@10 (Mapped) | **`18/27 (66.7%)`** | `66.7%` (**정확 일치**) |
| Top-3 실패 문항 수 | **`14/27 (51.9%)`** | Candidate Miss `9건` + Ranking Miss `5건` |
| 로컬 BM25 검색 지연 | 평균 `9.84ms` / P95 `15.91ms` | Dense 캐시 제외 로컬 실측 |

---

## 2. 문항별 전수 분석표 (정상 27문항)

| QID | 범주 | 기대 문헌 | 그룹 수 | Dense@3 | BM25@3 | Hybrid@3 | Hybrid@5 | Hybrid@10 | 판정 및 실패 원인 태그 |
| --- | --- | --- | ---: | :---: | :---: | :---: | :---: | :---: | --- |
| `CAL-01` | `ko_to_en` | `espen_geriatrics` | 3 | ✗ | ✗ | **✗** | ✗ | ✗ | `candidate_miss`, `cross_lingual_mismatch`, `numeric_unit_negation_mismatch`, `multi_doc_dispersion`, `chunk_boundary_split` |
| `CAL-02` | `ko_to_en` | `espen_geriatrics` | 2 | ✗ | ✓ | **✗** | **✓** | ✓ | `ranking_miss`, `cross_lingual_mismatch`, `numeric_unit_negation_mismatch`, `multi_doc_dispersion`, `chunk_boundary_split` |
| `CAL-03` | `ko_to_en` | `espen_geriatrics` | 2 | ✗ | ✗ | **✗** | ✗ | ✗ | `candidate_miss`, `cross_lingual_mismatch`, `multi_doc_dispersion` |
| `CAL-04` | `ko_to_ko` | `kjg_elderly_nutrition_2019` | 2 | ✗ | ✓ | **✗** | **✓** | ✓ | `ranking_miss`, `numeric_unit_negation_mismatch`, `multi_doc_dispersion`, `chunk_boundary_split` |
| `CAL-05` | `ko_to_ko` | `khna_pressure_injury` | 2 | ✗ | ✓ | **✓** | ✓ | ✓ | `PASS` |
| `CAL-06` | `en_to_ko` | `khna_pressure_injury` | 3 | ✓ | ✗ | **✓** | ✓ | ✓ | `PASS` |
| `CAL-07` | `missing_doc_glim` | `glim_2025` | 1 | ✗ | ✓ | **✗** | **✓** | ✓ | `ranking_miss`, `cross_lingual_mismatch`, `numeric_unit_negation_mismatch`, `xml_table_structure_loss`, `chunk_boundary_split` |
| `HOLD-01` | `ko_to_en` | `espen_geriatrics` | 1 | ✗ | ✗ | **✗** | ✗ | ✗ | `candidate_miss`, `cross_lingual_mismatch`, `chunk_boundary_split` |
| `HOLD-02` | `ko_to_en` | `espen_geriatrics` | 2 | ✗ | ✗ | **✗** | ✗ | ✗ | `candidate_miss`, `cross_lingual_mismatch`, `multi_doc_dispersion`, `chunk_boundary_split` |
| `HOLD-03` | `ko_to_ko_particle_stress` | `espen_geriatrics`, `kjg_elderly_nutrition_2019` | 1 | ✓ | ✗ | **✗** | **✓** | ✓ | `ranking_miss`, `cross_lingual_mismatch`, `multi_doc_dispersion` |
| `HOLD-04` | `ko_to_ko_compound_stress` | `khna_pressure_injury` | 2 | ✗ | ✗ | **✗** | ✗ | ✓ | `ranking_miss`, `multi_doc_dispersion`, `chunk_boundary_split` |
| `HOLD-05` | `en_to_ko` | `espen_geriatrics`, `kjg_elderly_nutrition_2019` | 1 | ✗ | ✗ | **✗** | ✗ | ✗ | `candidate_miss`, `multi_doc_dispersion` |
| `HOLD-06` | `en_to_en` | `espen_geriatrics` | 1 | ✓ | ✓ | **✓** | ✓ | ✓ | `PASS` |
| `HOLD-07` | `missing_doc_glim` | `glim_2025` | 1 | ✓ | ✓ | **✓** | ✓ | ✓ | `PASS` |
| `IND-01` | `independent` | `espen_geriatrics` | 2 | ✗ | ✗ | **✗** | ✗ | ✗ | `candidate_miss`, `cross_lingual_mismatch`, `multi_doc_dispersion` |
| `IND-02` | `independent` | `espen_geriatrics` | 1 | ✓ | ✓ | **✓** | ✓ | ✓ | `PASS` |
| `IND-03` | `independent` | `kjg_elderly_nutrition_2019` | 1 | ✓ | ✓ | **✓** | ✓ | ✓ | `PASS` |
| `IND-04` | `independent` | `kjg_elderly_nutrition_2019` | 1 | ✗ | ✓ | **✓** | ✓ | ✓ | `PASS` |
| `IND-05` | `independent` | `glim_2025` | 1 | ✓ | ✗ | **✓** | ✓ | ✓ | `PASS` |
| `IND-06` | `independent` | `glim_2025` | 1 | ✓ | ✓ | **✓** | ✓ | ✓ | `PASS` |
| `IND-07` | `independent` | `khna_pressure_injury` | 1 | ✗ | ✓ | **✓** | ✓ | ✓ | `PASS` |
| `IND-08` | `independent` | `khna_pressure_injury` | 1 | ✓ | ✓ | **✓** | ✓ | ✓ | `PASS` |
| `NS03-A` | `independent` | `glim_2025` | 2 | ✗ | ✗ | **✗** | ✗ | ✗ | `candidate_miss`, `cross_lingual_mismatch`, `multi_doc_dispersion`, `chunk_boundary_split` |
| `NS03-B` | `independent` | `espen_geriatrics`, `kjg_elderly_nutrition_2019` | 2 | ✗ | ✗ | **✗** | ✗ | ✗ | `candidate_miss`, `cross_lingual_mismatch`, `multi_doc_dispersion` |
| `NS07-A` | `independent` | `espen_geriatrics` | 1 | ✗ | ✗ | **✗** | ✗ | ✗ | `candidate_miss`, `cross_lingual_mismatch` |
| `NS07-B` | `independent` | `espen_geriatrics`, `kjg_elderly_nutrition_2019` | 1 | ✓ | ✓ | **✓** | ✓ | ✓ | `PASS` |
| `NS09-A` | `independent` | `espen_geriatrics`, `kjg_elderly_nutrition_2019` | 1 | ✗ | ✓ | **✓** | ✓ | ✓ | `PASS` |

---

## 3. 실패 원인별 집계 (Top-3 실패 14문항 기준, 복수 태깅)

| 순위 | 실패 원인 | 해당 건수 (/14) | 대표 문항 | 핵심 해석 |
| ---: | --- | ---: | --- | --- |
| 1 | `cross_lingual_mismatch` (한·영 임상 표현 불일치) | **11건** | `CAL-01`, `HOLD-01`, `IND-01`, `NS03-A`, `NS07-A` | 한국어 질의 → 영문 원문(`espen_geriatrics`, `glim_2025`) 검색 시 어휘·의미 간극 |
| 2 | `multi_doc_dispersion` (문헌 간 / 다중 근거 그룹 분산) | **11건** | `CAL-01`, `CAL-03`, `HOLD-03`, `NS03-B` | 필수 근거 그룹이 2~3개로 분산되어 Top-3 슬롯에서 모든 그룹을 동시에 충족하기 어려움 |
| 3 | `candidate_miss` (최초 후보 Top-10 누락) | **9건** | `CAL-01`, `CAL-03`, `HOLD-01`, `HOLD-02`, `HOLD-05`, `IND-01`, `NS03-A`, `NS03-B`, `NS07-A` | 리랭킹·Top-K 확장만으로 복구 불가능한 1차 리콜 한계(청킹 단위·다국어 임베딩 품질 영역) |
| 4 | `chunk_boundary_split` (청크 경계 분리 / 800자 절단) | **8건** | `CAL-01`, `CAL-02`, `CAL-04`, `HOLD-04`, `NS03-A` | v2.2 `900/180` 청크가 `HIT_TEXT_MAX=800`을 초과해 근거 후반부 수치·예외가 절단되거나 인접 청크로 분리 |
| 5 | `ranking_miss` (후보 확보 후 Top-3 순위 누락) | **5건** | `CAL-02`, `CAL-04`, `CAL-07`, `HOLD-03`, `HOLD-04` | **이 중 4건(`CAL-02`, `CAL-04`, `CAL-07`, `HOLD-03`)이 Top-5에서 즉시 복구**, 3건(`CAL-02`, `CAL-04`, `CAL-07`)은 BM25 Top-3에서 이미 적중 |
| 6 | `numeric_unit_negation_mismatch` (수치·단위·부정 표현) | **4건** | `CAL-01`, `CAL-02`, `CAL-04`, `CAL-07` | `30 kcal/kg`, `5%`, `지양/금지` 등 수치·부정 조건의 정밀 매칭 약화 |
| 7 | `xml_table_structure_loss` (XML 표·구조 정보) | **1건** | `CAL-07` | `glim_2025` XML 표 청크가 Top-3에서 밀려 Top-5에서 적중 |
| 8 | `label_ambiguity` (정답 라벨 오류·모호성) | **0건** | — | GLIM Table 5 매핑 전후 차이 없음(`raw=13 == mapped=13`) |

---

## 4. 개선 가설 및 우선순위

| 우선순위 | 개선 가설 | 대상 실패 건수 | 검증 경로 |
| :---: | --- | --- | --- |
| **P0-1** | **청크 경계·800자 절단 해소 (`Parent-Child 400/80 → ≤750`)**: `chunk_boundary_split`(8건)과 `candidate_miss`(9건) 일부를 동시 겨냥 | 8~9건 | **EXP-12** (로컬 청킹 분석 완료, 유료 재색인은 라이선스 게이트로 `BLOCKED` · v0.5.3 EXP-03/EXP-08 기실측 결과 참조) |
| **P0-2** | **인용 무결성·안전 가드 견고성 확보**: 검색 결과의 잘못된 권고 번호 귀속 및 적대적 우회 차단 | 전 질의 안전 경계 | **EXP-10 / EXP-11** (`PASS`) |
| **P1-1** | **후보 다양성 제어 (Doc-Cap / MMR)**: `multi_doc_dispersion`(11건)에서 단일 문헌 독점을 완화해 다중 근거 적중률 개선 여부 검증 | 최대 11건 | **EXP-13** (통제 비교 결과: Top-3에서는 오히려 하락 → 기각) |
| **P2-1** | **적응형 Top-K (Top-3 → Top-5)**: `ranking_miss`(5건 중 4건이 Top-5에 존재)를 정답 라벨 없이 런타임 신호로 복구할 수 있는지 검증 | 최대 4~5건 | **EXP-14** (가중치·페이로드 트레이드오프 분석 → 보류) |
| **P2-2** | **근거 충실도(Faithfulness) 계층 도입**: 원문 역조회 성공과 주장 일치도를 분리 평가 | 후속 Agent 계층 | **EXP-15** (4분류 규격 + 결정론 테스트 완료, LLM 평가 `NOT RUN`) |
