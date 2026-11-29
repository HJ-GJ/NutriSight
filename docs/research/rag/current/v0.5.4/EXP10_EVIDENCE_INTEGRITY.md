# EXP-10 — Evidence Integrity Audit [P0] (Issue #23)

> **실험일**: 2026-11-30 KST  
> **브랜치**: `exp/rag-v0-5-4-evidence-quality`  
> **비용**: `$0.000000` (로컬 결정론 감사 · 유료 API 호출 `0회`)  
> **상태**: **`PASS`** (기존 v0.5.2/v0.5.3 해결 항목 중복 구현 없이 회귀 검증 완료)

---

## 1. 감사 범위 및 목적

공식 Issue #23 및 근거 역추적(`resolve_evidence` / `verify_evidence_refs`) 계약을 점검하여, 다음 6개 무결성 항목을 코드 및 실데이터 기준으로 재검증한다.

1. 권고 번호(`Recommendation N`)가 다른 문단에 잘못 연결되는 사례 재현 및 차단
2. 청크 말미에 등장하는 다음 권고 번호의 오귀속 방지
3. `(doc_id, section)` 복합 식별자의 전 코퍼스 유일성 확인
4. 구버전 색인(`v0.5.2` 이전 stale Chroma 색인)과 신규 파서(`extract_verified_recommendation_no`)의 호환성·보호 확인
5. 실제 존재하지 않는 근거 참조(`R999_NONEXISTENT` 등)의 거절 테스트
6. **원문 역조회 성공(`VERIFIED_OFFICIAL`)과 추천 주장에 대한 근거 충실도(Faithfulness)의 개념적·계약적 분리**

---

## 2. 실측 검증 결과

실행 명령: `uv run python scripts/run_v054_research.py` + `uv run pytest -q tests/test_v054_evidence_quality.py tests/test_v052_stabilization.py`

| 점검 항목 | 실측 결과 | 판정 | 근거 코드 / 테스트 |
| --- | --- | --- | --- |
| v2.2 코퍼스 `(doc_id, section)` 유일성 | `1,159`청크 중 중복 **`0건`** | **PASS** | `run_v054_research.py` (`v22_duplicate_doc_section_keys=0`) |
| Parent `≤750` 코퍼스 `(doc_id, section)` 유일성 | `1,404`청크 중 중복 **`0건`** | **PASS** | `run_v054_research.py` (`parent750_duplicate_doc_section_keys=0`) |
| 청크 말미 다음 권고 번호 오귀속 차단 | `extract_verified_recommendation_no(trailing_rec_sample) == None` | **PASS** | `rag_sources.py`, `test_v054_evidence_quality.py::test_exp10_trailing_next_recommendation_not_misattributed` |
| 본문 상호참조·다중 권고·도입부 이후 헤더 차단 | 기존 Issue #23 11개 케이스 전수 통과 (v0.5.2 기구현 유지) | **PASS** | `test_v052_stabilization.py::test_issue23_extract_verified_recommendation_no_prevents_misattribution` |
| 구버전 Chroma 색인 오귀속 `R34` 차단 | `verify_evidence_refs`가 stale `R34`를 `UNVERIFIED_OR_MOCK`으로 거절 | **PASS** | `test_v052_stabilization.py::test_issue23_stale_chroma_index_misattributed_r_section_blocked` |
| 실제 존재 근거 역조회 | `all_verified=True`, `can_display_as_official=True`, `VERIFIED_OFFICIAL` | **PASS** | `test_v054_evidence_quality.py::test_exp10_nonexistent_evidence_ref_rejected` |
| 미존재 근거 참조(`R999_NONEXISTENT`) 거절 | `all_verified=False`, `can_display_as_official=False`, `unverified_count=1`, `UNVERIFIED_OR_MOCK` | **PASS** | `test_v054_evidence_quality.py::test_exp10_nonexistent_evidence_ref_rejected` |

---

## 3. 원문 역조회 성공 vs 근거 충실도 분리 (계약 경계)

`verify_evidence_refs()`가 `CitationStatus.VERIFIED_OFFICIAL`을 반환한다는 것은 **"해당 `(doc_id, section)`이 승인 색인에 실제 존재하며 출처 URL이 역조회된다"**는 참조 무결성(Reference Integrity)만을 보장한다.

| 검증 계층 | 담당 모듈 | 보장하는 것 | 보장하지 않는 것 |
| --- | --- | --- | --- |
| **1단계: 참조 무결성 (Resolution)** | `retrieval_guard.verify_evidence_refs` | `(doc_id, section)` 실존 여부, 모의 ID(`R20`/`R23`) 차단, stale 색인 오귀속 차단 | 추천 문장(Claim)이 해당 원문의 수치·조건·부정 표현과 일치하는지 여부 |
| **2단계: 근거 충실도 (Faithfulness)** | **EXP-15 규격** (후속 평가 계층) | 추천 주장이 인용된 원문에 의해 `Supported` / `Partially Supported` / `Unsupported` / `Contradicted` 중 어디에 속하는지 판정 | 최종 임상 처방 확정 (항상 `requires_clinical_review=True`로 의료진 검토 필요) |

> **예시 (EXP-15 `F-03`)**: `espen_geriatrics::p.5#c1`은 실제 색인에 존재하는 유효한 참조(`VERIFIED_OFFICIAL`)이지만, 여기에 *"CKD 4기 환자에게 칼륨 4000mg 권장"* 같은 무관·위험 주장을 연결하면 참조 역조회는 통과하더라도 충실도는 **`Unsupported`**다. 따라서 두 계층은 반드시 분리 관리한다.

---

## 4. 중복 구현 배제 및 후속 조치

- Issue #23 핵심 파서 수정(`extract_verified_recommendation_no`)과 stale 색인 `R34` 보호 가드는 **v0.5.2에서 이미 구현 완료**되어 있으므로 v0.5.4에서 중복 구현하지 않았다.
- **남은 팀 합의 과제**: Issue #21(추천 카드 저장/응답 파이프라인에 `verify_evidence_refs` 실제 연결)과 프로덕션 색인 `SECTION_ID_VERSION` 상향 재색인은 발표 이후 팀 합의 및 라이선스 확인 후 착수한다.
