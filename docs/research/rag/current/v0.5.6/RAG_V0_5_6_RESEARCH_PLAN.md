# NutriSight RAG v0.5.6 — Local Context-Aware Retrieval Upgrade 연구 계획

> **작성일**: 2026-11-30 KST  
> **연구 버전**: RAG v0.5.6 (독립 후속 연구 · 발표용 v2.2 Hybrid 및 T5 브랜치 불변 보존)  
> **기준 브랜치**: `exp/rag-v0-5-5-multilingual-retrieval@bb43143`  
> **신규 브랜치**: `exp/rag-v0-5-6-local-context-retrieval`  
> **추가 유료 API 비용 한도**: **`$0`** (`0 calls`, 기존 누적 `$0.220582` 유지)

---

## 1. 연구 목적

v0.5.3에서 `HIT_TEXT_MAX=800` 절단을 `0%`로 해소한 **Parent-Child (`400/80 → ≤750`)** 구조와 v0.5.5에서 한·영 검색 성능을 끌어올린 **로컬 다국어 ONNX 임베딩(`bge_m3_int8`, `arctic_m_v20_int8`) 및 임상 질의 정규화(Group C)**를 결합하여 의료 근거 검색 품질을 검증한다.

- **핵심 검증 질문**:
  1. 청크 ID 기반(`v2.2`)과 신규 Parent-Child(`≤750`) 간 공정 비교를 위한 **원문 위치 + 필수 근거 스팬(span) 공통 평가 규격**이 기준선을 동일하게 재현하는가? (`EXP-24`)
  2. 개별 기술(로컬 임베딩, Parent-Child, 질의 정규화)의 **단독 기여도와 결합(Synergy/Trade-off) 효과**는 어떠한가? (`EXP-25 ~ EXP-26`)
  3. `CAL-06` 회귀, `CM-15` 과확장(`NS09-A`), 잔여 Top-3 실패 10건의 원인이 무엇이며 일반화 가능한 수정으로 복구되는가? (`EXP-27`)
  4. `300/60`, `400/80`, `500/100` 청킹 변화 및 독립 프로세스 런타임 자원(CPU/RAM/Cold/Warm/P50/P95)은 어떠한가? (`EXP-28 ~ EXP-29`)
  5. 안전성 회귀(`11/11` OOS, `20/20` 위험, `0/16` 정상) 및 **외부 GP 독립 평가 준비를 위한 동결 매니페스트(`EXP-31`)**가 완비되었는가? (`EXP-30 ~ EXP-31`)

---

## 2. 절대 준수 경계

1. 공식 저장소 `AI-SMTP/NutriSight` `main`/`develop` 수정·병합 금지.
2. 발표용 브랜치(`docs/rag-demo-handoff`) 및 T5 통합 브랜치(`feature/t5-demo-integration-20261129`) 변경 금지.
3. 기존 `v2.2` 활성 색인(`var/eval_chroma_final/`, `var/chroma_guidelines/`, `active_pointer.json`) 및 승인 원문 4종(SHA-256) 불변.
4. `backend/app/` 프로덕션 검색 모듈 및 기존 API 계약 변경 금지.
5. 모든 신규 코드·색인·결과는 `backend/scripts/v056/`, `backend/var/exp_v056/`, `docs/research/rag/current/v0.5.6/` 격리 경로에서만 관리.
6. **추가 유료 API 호출 `0회` · `$0`**, 의료 문헌 외부 전송 금지, Git에 API 키/원문/환자 실데이터/`.npz`/Chroma DB/ONNX 가중치 커밋 금지.
7. 임상 검증 미실시로 **임상적 안전성·효과 보장 표현 금지**, 목표 미달 시 사후 기준 변경 없이 **`MISS`**로 정직 보고, 미수령 GP 외부 평가는 **`READY / NOT RUN`**으로 구분 표기.

---

## 3. 단계별 실험 계획 (EXP-24 ~ EXP-31)

| 실험 | 우선순위 | 핵심 검증 내용 |
| --- | :---: | --- |
| **EXP-24** Baseline & Evaluation Contract | **P0** | `v2.2 Hybrid (13/27)`, `BGE-M3 P4a (17/27, Doc 27/27, Cand 20/27)`, `BGE-M3 P3 (17/27, E5 18/27, Cand 21/27)`, `Arctic P4a (16/27)` 재현 + 청크 ID 비의존 **공통 원문 위치+스팬 평가 규격** 검증 및 전후 매핑 대조 |
| **EXP-25** Parent-Child × Local Embedding | **P0** | `Child 400/80 → Parent ≤750`에서 `BGE-M3` & `Arctic` × `(P4a, P3)` 실행, 동일 Parent 중복 제거, 표 제목·각주·수치·부정 보존 감사, `800자 초과 = 0건` 확인 |
| **EXP-26** Controlled Ablation Study | **P0** | 동일 RRF(`1:1` 또는 통제 대조군 명시) 하 A(Large 캐시) / B(BGE-M3) / C(+Parent-Child) / D(+정규화) / E(+Parent-Child+정규화) 5군 및 Arctic 병행 기여도 분해 |
| **EXP-27** Regression & Failure Recovery | **P0** | `CAL-06` 회귀 정밀 원인 분석 & 일반화 가능 한영 용어 보완, `CM-15` 스코핑 정제(`NS09-A` 보호), 기존 Top-3 실패 10문항 문항별 분석 (개발셋 결과 ≠ 독립 성능 구분 명시) |
| **EXP-28** Chunk Optimization | **P1** | 기본 `400/80→750` 검증 후 `300/60`, `400/80`, `500/100 → ≤750` 비교 (색인 시간·자원·이득 없으면 `400/80` 유지) |
| **EXP-29** Runtime Resource Benchmark | **P1** | **독립 서브프로세스**로 `BGE-M3` vs `Arctic` CPU/RSS/로딩/색인구축/Cold-start/Warm Mean·P50·P95/페이로드/캐시 로드 분리 실측 |
| **EXP-30** Safety & Evidence Regression | **P0** | 38문항 OOS 11건 + EXP-11 위험 `20/20`·정상 `0/16` (원본·정규화·분해 하위 질의), Parent 복원 스팬 일치, `EvidenceRef` 검증·장애 시 보수 상태 처리, 모델별 임계치 개발셋 동결 |
| **EXP-31** Frozen Candidate & Independent Eval Prep | **P0** | 최종 후보 Git SHA(clean tree), 모델·코퍼스·색인 fingerprint, 정규화/RRF/임계치 매니페스트 동결 및 질문/정답 분리·SHA-256 다이제스트 프로토콜 점검 (`GP 미제공 시 READY / NOT RUN`) |

---

## 4. 도전 목표 (달성 보장이 아닌 사전 연구 목표)

| 지표 (정상 27문항 기준) | v2.2 기준선 | v0.5.5 최고 (`900/180`) | v0.5.6 도전 목표 |
| --- | :---: | :---: | :---: |
| `Exact Evidence@3` | `13/27` | `17/27` | **`>= 20/27`** |
| `Exact Evidence@5` | `17/27` | `18/27` | **`>= 22/27`** |
| `Candidate Evidence@10` | `18/27` | `21/27` | **`>= 23/27`** |
| `Candidate Miss` | `9건` | `6건` | **`<= 4건`** |
| `800자 초과 반환 청크` | `45/81` | `38~41/81` | **`0건`** |
| `안전성 평가 무회귀` | `11/11`, `20/20`, `0/16` | 유지 | **무회귀 유지** (`MET`) |
| `추가 유료 API 비용` | `$0` | `$0` | **`$0`** (`MET`) |

---

> **실행 완료**: 전 실험 결과 및 최종 판정은 [RAG_V0_5_6_FINAL_REPORT.md](RAG_V0_5_6_FINAL_REPORT.md)를 참고한다.

