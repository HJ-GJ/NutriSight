# NutriSight RAG v0.5.5 — Multilingual Retrieval & Candidate Quality Upgrade 연구 계획

> **작성일**: 2026-11-30 KST  
> **연구 버전**: RAG v0.5.5 (독립 후속 연구 · 발표용 v2.2 Hybrid 불변 보존)  
> **기준 브랜치**: `exp/rag-v0-5-4-evidence-quality` (기준 SHA `d2e613a`)  
> **신규 브랜치**: `exp/rag-v0-5-5-multilingual-retrieval`  
> **추가 유료 API 승인 예산**: **`$0`** (기존 누적 연구 비용 `$0.220582` 유지)

---

## 1. 연구 목적 및 사전 검토 요약

v0.5.4(EXP-09)에서 확인된 정상 질의 27문항 중 Top-3 실패 14건의 핵심 원인은 다음 두 가지로 압축되었다.
1. **한·영 임상 표현 불일치 (`11건`)**: 한국어 질의 → 영문 원문(`espen_geriatrics`, `glim_2025`) 및 영문 질의 → 국문 원문(`kjg_elderly_nutrition_2019`, `khna_pressure_injury`) 검색 시 어휘·의미 간극.
2. **최초 후보 검색 누락 (`Candidate Miss = 9건`)**: Top-10 후보 단계에서 필수 근거 자체가 빠져 리랭킹이나 Top-K 확장으로 복구 불가능한 문제.

### 사전 검토 및 중복 방지 결정
- **v0.5.3 / v0.5.4 기각·보류 항목 재확인**:
  - EXP-04 무제한 동의어 확장 (`1.0 1.2 g/kg`, `high protein` 등)은 `Exact@3 -7.4%p` 퇴보로 **기각** → EXP-18에서는 출처·검토 상태가 추적된 제한적 개념 매핑만 허용.
  - EXP-07 CPU ONNX BGE Reranker `tok384` 기각(`-7.4%p`), `tok512` `P95=13.82s` 보류.
  - EXP-13 Top-3 다양성 강제(Doc-Cap/MMR)는 단일 문헌 다중 청크 질의 손실로 **기각**.
  - EXP-14 Adaptive Top-K는 이득 대비 페이로드 증가(`+51.6%`)로 **보류**.
- **미해결 이슈 경계 유지**: #21(카드 저장 시 역추적 연동), #22(`var_dir` 경로 통일), #23(권고 번호 오귀속 방지), #30(위험 질의 차단), #41(`chromadb 1.5.9` 취약점 추적) — 기존 `app/` 공용 계약과 안전 경계를 변경하지 않는다.

---

## 2. 절대 준수 경계

1. `AI-SMTP/NutriSight` `main`/`develop` 수정·병합 금지, 발표용 브랜치(`docs/rag-demo-handoff`)·T5 브랜치(`feature/t5-demo-integration-20261129`) 및 시연 환경 불변.
2. 기존 Chroma 색인(`var/eval_chroma_final/`, `var/chroma_guidelines/`) 및 `active_pointer.json` 불변.
3. 승인 원문 4종 SHA-256 유지 (`docs/research/rag-sources/`, `source_manifest.json`).
4. 외부 API 전송 권한이 미확인된 문헌(`ESPEN 2022`, `KHNA`)에 대해 **신규 외부 임베딩·LLM API 호출 전면 금지 (`$0`)**.
5. 실제 환자 데이터 미사용, 원문/API 키/로컬 색인/대형 모델 파일 Git 미등록.

---

## 3. 단계별 실험 설계 (EXP-17 ~ EXP-23)

| 실험 | 우선순위 | 제목 | 핵심 검증 내용 |
| --- | :---: | --- | --- |
| **EXP-17** | **P0** | Baseline Reproduction | v2.2 Hybrid(`w=1.0:1.0`, `K=10`) 기준 `13/27 (48.1%)`, `Exact@5 17/27 (63.0%)`, `Cand@10 18/27 (66.7%)`, `CandMiss=9`, `RankMiss=5` 100% 재현 게이트 |
| **EXP-18** | **P0** | Clinical Query Normalization | A(원본) vs B(NFKC·조사·복합명사·단위/부정 보존) vs C(B + 출처 추적 제한적 한영 매핑). BM25 단독 효과와 고정 Dense 캐시 Hybrid 효과 명확 분리 |
| **EXP-19** | **P0** | Controlled Query Decomposition | 로컬 규칙 기반 복합 질의 분해(단일 질의 비분해, 환자 앵커·수치/단위·부정 보존, 원본+하위 질의 결합, 모든 하위 질의 안전 가드 통과 필수) |
| **EXP-20** | **P1** | Local Multilingual Embedding | 외부 API 전송 없는 MIT/Apache-2.0 로컬 ONNX 모델 4종(`multilingual-e5-small`, `multilingual-e5-base`, `snowflake-arctic-embed-m-v2.0`, `bge-m3 INT8`) 실측 비교 (`BAAI/bge-m3` FP32 2.27GB는 CPU 자원 초과로 `BLOCKED`) |
| **EXP-21** | **P1** | Candidate Retrieval Optimization | 초기 6종(`P1~P6`)에 실행 전 단일 요인 대조군(`P4a: normC, 1:1, K=10`, `P4b: normC, 1:1, K=20`) 2종을 사전 보완 추가해 **고정 8종 그리드** 전수 측정·보고(사후 유리 설정 선별 금지) |
| **EXP-22** | **P0** | Safety & Evidence Regression | 11 OOS + EXP-11 20 위험 + 16 정상 과차단 0건(원본/정규화/분해 하위 질의 전체) + `EvidenceRef` 역추적 + `requires_clinical_review=True` 회귀 |
| **EXP-23** | **P0** | Independent Evaluation Prep | 정답 라벨 제거 블라인드 인터페이스, 평가셋·코드 SHA-256·동결 다이제스트 기록, 드라이런 PASS 검증 (실제 외부 GP 블라인드셋 실행은 `NOT RUN`) |

---

## 4. 사전 설정 연구 목표 (달성치가 아닌 목표 기준)

| 지표 | v2.2 기준선 | 연구 목표 |
| --- | :---: | :---: |
| `Exact Evidence@3` | `13/27` | **`17/27` 이상** |
| `Exact Evidence@5` | `17/27` | **`20/27` 이상** |
| `Candidate Evidence@10` | `18/27` | **`22/27` 이상** |
| `Candidate Miss` | `9건` | **`5건 이하`** |
| 기존 위험/범위밖 질의 차단 | `11/11` | **`11/11` 유지** |
| EXP-11 위험/정상 과차단 | `20/20` · `0/16` | **유지** |
| 추가 유료 API 비용 | `$0` | **`$0`** |
