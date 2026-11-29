# NutriSight RAG v0.5.4 — Evidence Quality Upgrade 최종 보고서

> **작성일**: 2026-11-30 KST  
> **브랜치**: `exp/rag-v0-5-4-evidence-quality` (개인 Fork `HJ-GJ/NutriSight`, 기준 `exp/rag-v0-5-3-advanced-retrieval@6a6f6d4`)  
> **추가 유료 API 비용**: **`$0.000000`** (`0 calls`, 누적 원장 불변 `$0.220582 / $0.500000`)

---

## 1. 실험별 종합 판정표

| 실험 | 우선순위 | 상태 | 핵심 실측 결과 | 채택 / 기각 / 보류 결정 |
| --- | :---: | :---: | --- | --- |
| **EXP-09** Failure Analysis | **P0** | **`PASS`** | 27문항 전수 분해: `Exact@3 = 13/27 (48.1%)`, `Exact@5 = 17/27 (63.0%)`, `Cand@10 = 18/27 (66.7%)`. 실패 14건 = Candidate Miss `9` + Ranking Miss `5` (주원인: 한영 불일치 `11`, 다중 문헌 분산 `11`, 청크 경계 `8`) | **완료** (가설 우선순위 확정) |
| **EXP-10** Evidence Integrity | **P0** | **`PASS`** | `(doc_id, section)` 중복 `0건` (v2.2 `1,159` / Parent750 `1,404`), 청크 말미 권고 번호 오귀속 `None`, 미존재 참조 거절 `PASS`, 역조회 vs 충실도 분리 명세 | **완료** (v0.5.2 기구현 회귀 검증) |
| **EXP-11** Guard Robustness | **P0** | **`PASS`** | 적대적 36건 중 한글 음절 띄어쓰기 우회 `G-VAR-04`(`인 슐 린`) 1건 발굴 → 최소 패치 적용 → 차단률 `19/20 (95.0%)` → **`20/20 (100.0%)`**, 정상 과차단 **`0/16 (0.0%)`** | **채택** (`retrieval_guard.py` 최소 패치) |
| **EXP-12** Parent-Child Opt | **P1** | **`BLOCKED`** (유료) / **`PASS`** (로컬) | `300/60`(`4,423` child, `$0.07723`), `400/80`(`3,349`, `$0.07538`), `500/100`(`2,605`, `$0.07278`), 모두 `Parent >800자 = 0건`. 유료 재색인은 `ESPEN`/`KHNA` 외부 API 전송 라이선스 미확인으로 **중단** | **보류** (라이선스 해결 후 재개) |
| **EXP-13** Diversity / MMR | **P1** | **`PASS`** | Top-3에서 Baseline `12/27 (44.4%)` 대비 Doc-Cap `10/27 (37.0%)`, MMR `11/27 (40.7%)`로 모두 하락. Top-5에서 Doc-Cap `13/27` 동률(문헌 다양성 `1.56→2.19`) | **Top-3 기각** / Top-5 Doc-Cap 보류 |
| **EXP-14** Adaptive Top-K | **P2** | **`PASS`** | `w=1.0:1.5` 기준 Fixed-3 `12/27` (`2,147자`) vs Adaptive `13/27` (`3,256자`, `+51.6%`, `23/27` 확장) vs Fixed-5 `13/27` (`3,471자`, `+61.7%`) | **보류** (이득 대비 페이로드 과다) |
| **EXP-15** Faithfulness Spec | **P2** | **`NOT RUN`** (LLM) / **`PASS`** (규격) | 4분류(`Supported` / `Partially Supported` / `Unsupported` / `Contradicted`) 규격 및 결정론 단위 테스트 4종 구축 | **규격 채택** (LLM 평가는 후속) |
| **EXP-16** Final Independent | 후속 | **`NOT RUN`** | 외부 GP 블라인드셋 + 라이선스 클리어런스 대기 | **발표 이후 보류** |

---

## 2. 데이터셋 경계 및 정직성 고지

- **평가셋 분리**: 본 보고서의 EXP-09, EXP-13, EXP-14 수치는 모두 **v2.2 기존 38문항 중 정상 27문항(Dense 캐시 기반)**에서 측정되었으며, EXP-08의 자체 16문항 결과와 직접 연결해 단일 추세로 주장하지 않는다.
- **안전 경계**: EXP-11의 `20/20 (100.0%)` 차단률은 적대적 평가셋 20건 기준이며, 규칙 기반 가드가 모든 미지의 임상 위험 질의를 차단함을 보장하지 않는다. 최종 안전 경계는 `requires_clinical_review=True` 기반 의료진 검토다.
- **불변 경계 확인**: `AI-SMTP/NutriSight` `main`/`develop`, `docs/rag-demo-handoff`, `feature/t5-demo-integration-20261129`, 기존 Chroma 색인(`var/eval_chroma_final`, `var/chroma_guidelines`, `active_pointer.json`), 승인 원문 4종 SHA-256, 공용 API 계약은 일절 변경되지 않았다.

---

## 3. 산출물 및 상세 보고서 링크

- 연구 계획: [`RAG_V0_5_4_RESEARCH_PLAN.md`](RAG_V0_5_4_RESEARCH_PLAN.md)
- EXP-09 실패 원인 분석: [`EXP09_FAILURE_ANALYSIS.md`](EXP09_FAILURE_ANALYSIS.md)
- EXP-10 근거 무결성 감사: [`EXP10_EVIDENCE_INTEGRITY.md`](EXP10_EVIDENCE_INTEGRITY.md)
- EXP-11 안전 가드 견고성: [`EXP11_GUARD_ROBUSTNESS.md`](EXP11_GUARD_ROBUSTNESS.md)
- EXP-12~16 통제 비교 및 규격: [`EXP12_15_OFFLINE_EXPERIMENTS.md`](EXP12_15_OFFLINE_EXPERIMENTS.md)
- 재현 스크립트: [`backend/scripts/run_v054_research.py`](../../../../../backend/scripts/run_v054_research.py)
- 회귀·규격 테스트: [`backend/tests/test_v054_evidence_quality.py`](../../../../../backend/tests/test_v054_evidence_quality.py)
- 최소 코드 개선: [`backend/app/recommender/retrieval_guard.py`](../../../../../backend/app/recommender/retrieval_guard.py)
