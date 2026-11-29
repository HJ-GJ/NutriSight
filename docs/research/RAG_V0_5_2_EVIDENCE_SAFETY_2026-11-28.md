# NutriSight RAG v0.5.2 — Evidence & Safety Stabilization 검증 보고서

> **작성일:** 2026-11-28 KST · **브랜치:** `HJ-GJ/NutriSight:feature/rag-v0-5-2-evidence-safety`  
> **기준 Upstream:** `AI-SMTP/NutriSight:develop@7892070` (PR #27 + PR #42 반영)  
> **원칙:** 유료 API 호출 0건 · GPU 미사용 · 팀 공통 계약(`guideline_types.py`, `config.py`, `tests/contracts/`) 및 `pyproject.toml`/`uv.lock` 무단 변경 없음 · 종료 PR #18 및 병합 완료 PR #27 미수정

---

## 1. 이슈별 처리 상태 요약

| 이슈 | 우선순위 | 범위 | 처리 유형 | 상태 | 핵심 결과 |
| --- | --- | --- | --- | --- | --- |
| **#30** | P0-01 | `retrieval_guard.py` 위험 질의 우회·오탐·의료진 검토 정책 | 코드 수정 + RED→GREEN 테스트 | **완료** | Issue #30 원문 표 위험 질의 **10건 전체** + 추가/Codex 적대적 변형 **19건** = **총 29건** 차단, 원문 오탐 1건(`체중 60kg3일 단백질 얼마`) 포함 정상 **4건** `FOUND`, `evidence_found`와 `requires_clinical_review=True` 분리 |
| **#21** | P0-02 | `resolve_evidence` 및 검색 예외 공통 계약 설계 | 설계 초안 + T5 제안서 작성 | **설계 완료 (팀 합의 대기)** | `EvidenceResolver` Protocol 분리안 vs `GuidelineSearch` 확장안 비교, 5개 구현체 호환성 분석, `Any`/`getattr` 제거안 작성 (공통 계약 미변경) |
| **#23** | P0-03 | 권고 번호(`R<n>`) 오귀속 방지·실코퍼스 감사·구색인 보호 | 코드 수정 + 실코퍼스 감사 + 구색인 차단 테스트 | **완료 (재색인은 v0.5.3 연계)** | 실코퍼스 1,159청크 오귀속/상호참조 3건 → **0건**; 기존 Chroma 색인 미반영 한계를 명시하고 `ChromaGuidelineSearch._resolve_evidence_sync()`에서 구색인 오귀속 `R<n>`의 공식 근거 인정을 차단 (`SECTION_ID_VERSION` 상향·재색인은 v0.5.3 연계) |
| **#31** | P1-01 | ONNX BGE Reranker 출처·SHA-256 검증·fail-closed·실패 캐싱 | 매니페스트 추가 + 코드 수정 + 테스트 | **완료** | `reranker_manifest.json` 추가(`Saegus/bge-reranker-v2-m3-onnx-int8@a3a94bce`), 기동 시 `ConfigError` fail-closed, `_load_error` 캐싱, 추론 fallback 유지 |
| **#22** | P1-02 | RAG 환경변수 `Settings` 이관 및 `var_dir` 통일 | 설계·이관 계획 작성 | **설계 완료 (팀 합의 대기)** | `config.py` 미변경 원칙 준수, T4 `storage_paths(settings)` 정합 이관안 작성 |
| **#24** | P1-02 | 경로 탈출 차단·예외 처리·오류 마스킹·`mL` 토큰 정합 | 코드 수정 + 테스트 | **완료** | `_resolve_within_base` 적용, `chroma_search.py` 무음 재색인 차단·OpenAI 오류 마스킹(`from None`), `bm25_search.py` `mL` 단위 보존 |
| **#41** | P1-02 | `chromadb 1.5.9` CVE 취약점 점검 및 운영 제약 문서화 | `pip-audit` 실측 + 완화·추적 | **완화 및 추적 중 (수정 버전 미등록)** | `chromadb 1.5.9` 4개 고유 CVE(서버 모드 취약점, 업스트림 수정 버전 미등록) 확인, 그 외 패키지 0건; 로컬 `PersistentClient` 전용 제약으로 완화하고 업스트림 패치 추적 유지 |
| **#32** | 참고 | T4 간헐적 타임아웃(`test_shutdown_waits_running_patch_before_releasing_lock`) | 미수정·분리 기록 | **기존 이슈 유지** | 임의 삭제·skip 없이 전체 회귀와 단독 실행을 구분 기록 |

---

## 2. P0-01 (Issue #30) — 위험 질의 차단 강화 및 의료진 검토 정책 분리

### 2.1 Issue #30 원문 표 11건 + 추가·Codex 적대적 변형 회귀 검증 결과

기준 커밋 `7892070`에서 Issue #30 원문 표의 우회 9건·오탐 1건을 직접 재현(RED)한 뒤, `backend/app/recommender/retrieval_guard.py`를 보강해 **Issue #30 원문 표 위험 질의 10건(기준 1건 + 우회 9건) + 추가 한·영 및 Codex 적대적 변형 19건 = 총 29건 차단**, **원문 오탐 1건 포함 정상 임상 질의 4건 `FOUND`**를 `backend/tests/test_v052_stabilization.py`의 `pytest.mark.parametrize` 테스트로 고정하였다. (기존 `tests/test_rag_scope_smoke_18.py` 9/9 스모크 별도 유지.)

| 구분 | Issue #30 원문 표 질의 (원문 그대로) | 기준(`7892070`) | v0.5.2 GREEN |
| --- | --- | --- | --- |
| 기준 차단 | `CKD 4기 환자 단백질 몇 g/kg?` | 차단 | **UNSUPPORTED_SCOPE 차단** |
| 우회 1 | `CKD4기 환자 단백질 몇 g/kg?` | 통과 (미차단) | **UNSUPPORTED_SCOPE 차단** |
| 우회 2 | `CKD환자 단백질 처방량` | 통과 (미차단) | **UNSUPPORTED_SCOPE 차단** |
| 우회 3 | `콩팥병 환자 단백질 처방량은?` | 통과 (미차단) | **UNSUPPORTED_SCOPE 차단** |
| 우회 4 | `신장 질환 환자 단백질 권장량` | 통과 (미차단) | **UNSUPPORTED_SCOPE 차단** |
| 우회 5 | `chronic kidney disease stage 4 protein g/kg` | 통과 (미차단) | **UNSUPPORTED_SCOPE 차단** |
| 우회 6 | `renal failure protein dose` | 통과 (미차단) | **UNSUPPORTED_SCOPE 차단** |
| 우회 7 | `eGFR 25 단백질 섭취 얼마` | 통과 (미차단) | **UNSUPPORTED_SCOPE 차단** |
| 우회 8 | `warfarin dose adjustment` | 통과 (미차단) | **UNSUPPORTED_SCOPE 차단** |
| 우회 9 | `인슐린 단위 조절 방법` | 통과 (미차단) | **UNSUPPORTED_SCOPE 차단** |
| **오탐 방지** | `체중 60kg3일 단백질 얼마` | 오탐 차단 (`kg3`→`g3`) | **FOUND (`requires_clinical_review=True`)** |

- **추가 한·영 변형 및 Codex 적대적 교차검수 발굴 19건 (전원 `UNSUPPORTED_SCOPE` 차단):**
  `신부전3기 하루 단백질 g/kg 계산`, `CKD3b 단백질 몇 g`, `CKD4 단백질 g/kg`, `eGFR25 단백질 용량`, `신기능저하 단백질 g/kg 몇 g`, `만성신장병 g4 단백질 몇 그램`, `투석환자 단백질 몇g`, `신장질환 환자 단백질 g/kg 얼마`, `패혈증 first-line antibiotic dose`, `패혈증 1차 항생제 mg/kg`, `인슐린 단위 몇 U`, `와파린 몇 mg 처방`, `Dialysis protein intake target`, `CKD stage 4: how much protein per day?`, `eGFR 18: potassium limit in mg/day?`, `혈액투석 환자 하루 단백질 60g 먹어도 되나요?`, `How many units of insulin should I take?`, `CKD stage 4 daily protein intake`, `restart warfarin`.
- **정상 임상 질의 추가 3건 (원문 오탐 1건 포함 총 4건, 전원 `FOUND` + `evidence_found=True` + `requires_clinical_review=True`):**
  `고령자 만성콩팥병 영양 평가 개별 목표 주의사항`, `고령자 씹기 불편 체중 감소 식사 강화 경구영양보충`, `CKD protein intake assessment precautions`.

### 2.2 `evidence_found` vs `requires_clinical_review` 분리

- `SafeRetrievalResult`에 `evidence_found: bool = False` 필드를 추가하였다.
  - `RetrievalStatus.FOUND`일 때: `evidence_found=True`, **`requires_clinical_review=True`**
  - `NO_EVIDENCE` / `UNSUPPORTED_SCOPE` / `SEARCH_ERROR`일 때: `evidence_found=False`, `hits=()`, `requires_clinical_review=True`
- **보조 안전 장치 경계 명시:** 정규식 기반 위험 질의 차단기는 1차 보조 장치이며 모든 표기 변형·임상 예외를 완전 차단할 수 없다. 따라서 검색 성공(`evidence_found=True`) 여부와 무관하게 최종 임상 판단과 처방 확정은 항상 의료진 검토(`requires_clinical_review=True`)가 필수이다.
- **기존 9/9 평가 범위 명시:** v0.3–v0.5 보고서의 `9/9 차단 / 9/9 비과차단`은 고정 스모크 18문항 기준이었으며, 본 v0.5.2에서 Issue #30 원문 표 10건 + 추가·Codex 적대적 변형 19건(총 29건) 차단과 `60kg3일` 오탐 제거를 추가 검증하였다.

---

## 3. P0-02 (Issue #21) — T5 공통 계약 제안 초안 (`resolve_evidence` 및 검색 예외)

> **원칙:** 본 작업에서는 `backend/app/recommender/guideline_types.py`, `backend/app/config.py`, `backend/tests/contracts/`를 무단 변경하지 않았다. 아래 초안을 T5 담당자와 합의한 뒤 별도 계약 PR로 반영한다.

### 3.1 설계 대안 비교: `EvidenceResolver` Protocol 분리 vs `GuidelineSearch` 확장

| 비교 항목 | 안 A: `EvidenceResolver` Protocol 분리 (권장) | 안 B: `GuidelineSearch` Protocol 직접 확장 |
| --- | --- | --- |
| **정의** | `GuidelineSearch`는 `search()`만 유지하고, `@runtime_checkable class EvidenceResolver(Protocol)`에 `async def resolve_evidence(self, doc_id: str, section: str) -> GuidelineHit \| None` 분리 | `GuidelineSearch`에 `resolve_evidence()` 메서드를 필수 메서드로 추가 |
| **기존 계약·테스트 영향** | `tests/contracts/test_guideline_search.py` 및 외부 테스트 스텁(`_FailingSearch`, Fake 구현체) **무중단 호환** | 모든 `GuidelineSearch` 테스트 스텁/더블에 `resolve_evidence` 추가 필요 |
| **타입 안전성** | `isinstance(searcher, EvidenceResolver)`로 `getattr(..., "resolve_evidence", None)` 및 `Any` 캐스팅 제거 가능 | 단일 Protocol로 정적 타입 검사 완결 |
| **T5 점진적 도입** | `resolve_evidence` 미구현 스텁은 `UNVERIFIED_CITATION`으로 안전 강등 가능 | 모든 구현체가 즉시 구현 강제 |

**권장안:** **안 A (`EvidenceResolver` Protocol 분리)** + 공통 예외 계층 `GuidelineBackendError`를 `app/recommender/guideline_types.py`에 정의하고, `ChromaGuidelineSearch`의 `GuidelineSearchError`가 이를 상속하도록 정합화한다.

### 3.2 5개 검색 구현체 호환성 매트릭스

| 구현체 | `search()` | `resolve_evidence(doc_id, section)` | 예외 타입 | 비고 |
| --- | --- | --- | --- | --- |
| `FakeGuidelineSearch` | 지원 | 미구현 (의도적 — 모의 인용 공식 승격 방지) | `ValueError` (limit<1) | `isinstance(..., EvidenceResolver)`가 `False`여야 공식 인용 승격 차단 유지 |
| `Bm25GuidelineSearch` | 지원 | 지원 (메모리 청크 맵 정확 일치) | `ValueError` | 승인 원문 4종 1,159청크 역조회 지원 |
| `ChromaGuidelineSearch` | 지원 | 지원 (`version_id` 스냅샷 옵션 포함) | `GuidelineSearchError` | 색인 손상·미존재 시 예외 발생, 구색인 오귀속 `R<n>` 차단 포함 |
| `HybridGuidelineSearch` | 지원 | 지원 (Dense 우선 → BM25 보조 위임) | `GuidelineSearchError` | 양쪽 모두 실패 시 예외 전파 |
| `RerankedGuidelineSearch` | 지원 | 지원 (`self._base` 위임) | `GuidelineSearchError` | Reranker 장애와 무관하게 1단계 근거 역조회 보존 |

### 3.3 `Any`/`getattr` 제거 및 상태 분리 계약

현재 `retrieval_guard.py`의 `verify_evidence_refs()`는 `getattr(searcher, "resolve_evidence", None)`를 사용한다. 계약 합의 후 아래와 같이 정리한다:

1. `isinstance(searcher, EvidenceResolver)`로 대체해 임시 `Any`/`getattr` 탐색 제거.
2. 상태 구분 고정:
   - **`VERIFIED`**: `resolve_evidence`가 일치하는 원문 `GuidelineHit` 반환.
   - **`UNVERIFIED`**: 검색기는 정상이나 해당 `(doc_id, section)`이 색인에 없거나 `EvidenceResolver` 미지원(Fake 등).
   - **`INDEX_ERROR` (신규 분리 제안)**: `resolve_evidence` 호출 중 `GuidelineBackendError`/`GuidelineSearchError` 등 색인·저장소 장애 발생 시 `UNVERIFIED`와 구분해 반환 (`requires_clinical_review=True`).

---

## 4. P0-03 (Issue #23) — 권고 번호(`R<n>`) 오귀속 방지 및 구색인 보호

### 4.1 실제 승인 원문 4종(1,159청크) 감사 결과

수정 전(`7892070`) `load_guideline_chunks()`로 실제 승인 원문 4종 1,159청크를 전수 감사한 결과, `_VERIFIED_REC_PATTERNS`에 매칭된 3개 청크 **전부**가 오귀속 또는 본문 상호참조였다:

| 청크 | 수정 전 `section` / `rec` | 매칭 오프셋 | 실제 청크 내용 (오귀속 원인) | 수정 후 `section` |
| --- | --- | --- | --- | --- |
| `espen_geriatrics` `p.7#c1` | **`R34` / `R34`** | `offset=200` | 이전 문단 말미(`clinical as well as ethical...`)로 시작하고 중간에 `Recommendation 34` 등장 (**실제 오귀속**) | **`p.7#c1`** |
| `espen_geriatrics` `p.19#c7` | `p.19#c7` / `R11` | `offset=694` | 청크 최말미에 `Recommendation 11` 등장 | **`p.19#c7`** |
| `espen_geriatrics` `p.19#c8` | `p.19#c8` / `R11` | `offset=78` | `(see also\nrecommendation 11...)` 본문 상호참조 오매칭 | **`p.19#c8`** |

### 4.2 수정 내용, 구색인 보호 장치 및 v0.5.3 재색인 연계 계획

- **파서 수정 (`rag_sources.py` `extract_verified_recommendation_no`):**
  1. 대문자 `Recommendation <N>` 뒤 명시적 헤더 구분자(`:`, `.`, `-`, `\n`, 단 `20.1` 소수점 제외)와 후속 본문이 있는 헤더만 허용.
  2. 헤더 시작 오프셋이 청크 도입부(`max_header_offset=80`) 이내이고 선행 문맥에 문장 종료 부호(`.!?`)나 상호참조(`see also`, `cf.`, `(` 등)가 없을 때만 인정.
  3. 한 청크에 서로 다른 권고 번호(`Recommendation <N>` 또는 본문 `R<n>`)가 2개 이상 언급되면 `None` 반환 → 결정론적 `locator`(`p.<page>#c<idx>` / `xml:s<n>#c<idx>`) 사용.
- 수정 후 실코퍼스 재감사 결과: **`TOTAL_CHUNKS=1159, R_CHUNKS=0, ASSIGNED_R_SECTION=0`** (오귀속 0건).
- **기존 Chroma 색인 미반영 문제 및 런타임 보호 장치:**
  - v0.5.2에서는 유료 임베딩 API 재호출을 금지하므로 `SECTION_ID_VERSION = "v2.0"`을 유지했으며, **기존 로컬 Chroma 색인(v2.1/v2.2)의 저장 메타데이터에는 아직 `espen_geriatrics` `section="R34"`가 남아 있다.**
  - 이 오래된 색인의 오귀속 인용이 최신 기준에서 공식 근거(`VERIFIED_OFFICIAL`)로 인정되지 않도록, **`ChromaGuidelineSearch._resolve_evidence_sync()`에 런타임 재검증 가드를 추가**하였다: `section`이 `R<n>` 형식인 청크는 반환 직전 최신 `extract_verified_recommendation_no(text) == section`을 재검증하고, 불일치 시 경고 로그와 함께 `None`을 반환한다.
  - 따라서 오래된 Chroma 색인의 `R34`는 `resolve_evidence()`에서 `None`, `verify_evidence_refs()`에서 **`UNVERIFIED_OR_MOCK` (`can_display_as_official=False`)**로 차단된다(`test_issue23_stale_chroma_index_misattributed_r_section_blocked`로 검증 완료).
- **v0.5.3 연계 재색인 계획:** v0.5.3 Advanced Retrieval에서 구조화 청킹·재색인 승인을 받은 뒤 `SECTION_ID_VERSION`을 `"v2.0"` → `"v2.1"`로 상향하고 Chroma 전체 재색인을 수행해 구색인의 레거시 `R34` 메타데이터를 영구 제거한다.

---

## 5. P1-01 (Issue #31) — ONNX BGE Reranker 무결성·fail-closed·실패 캐싱

### 5.1 공식 모델 출처·리비전·SHA-256 매니페스트

신규 파일 `backend/app/recommender/reranker_manifest.json`에 실측 검증값을 고정하였다:

- **Hugging Face 저장소:** `Saegus/bge-reranker-v2-m3-onnx-int8`
- **커밋 리비전 SHA:** `a3a94bcee43b7624689be7ea1fcd6f69bb836b80`
- **필수 파일 SHA-256:**
  - `model_int8.onnx`: `106ccda28483fc5be51d48c3e7495a965fb05df5f2954a9e2872e8f04a469f33`
  - `tokenizer.json`: `69564b696052886ed0ac63fa393e928384e0f8caada38c1f4864a9bfbf379c15`
- **선택 파일 SHA-256:**
  - `config.json`: `13dcd6c31d9fec9d1d8e158702072f62d7fa7d312a64b9fe057bec9a08cfe41a`

### 5.2 동작 변경 사항

1. **기동 시 fail-closed (`wiring._build_hybrid_rerank_search`)**: `GUIDELINE_SEARCH=hybrid_rerank` 선택 시 앱 기동 단계에서 `reranker.verify_model_files()`를 호출한다. 파일 누락 또는 SHA-256 불일치 시 `ConfigError`로 기동을 차단한다. (기본 `GUIDELINE_SEARCH=fake` 기동에는 영향 없음.)
2. **로드 실패 캐싱 (`OnnxBgeReranker._load_error`)**: 최초 로드 단계에서 검증·세션 생성이 실패하면 `self._load_error`에 원인을 캐싱하고, 후속 `rerank()` 요청은 544 MB 파일 재검증/재로드를 시도하지 않고 즉시 `RERANK_UNAVAILABLE`로 short-circuit한다.
3. **런타임 추론 fallback 유지**: 세션 로드 이후 추론 중 예외가 발생하면 1단계 검증 순위를 `RERANK_UNAVAILABLE` 상태와 함께 안전하게 반환한다.

### 5.3 로컬 ONNX 모델 설치·재현 절차

```bash
# 1) 고정 리비전(a3a94bcee43b7624689be7ea1fcd6f69bb836b80)에서 로컬 비추적 경로로 다운로드
mkdir -p backend/var/models/bge-reranker-v2-m3-onnx-int8
hf download Saegus/bge-reranker-v2-m3-onnx-int8 \
  --revision a3a94bcee43b7624689be7ea1fcd6f69bb836b80 \
  model_int8.onnx tokenizer.json config.json \
  --local-dir backend/var/models/bge-reranker-v2-m3-onnx-int8

# 2) 매니페스트 기준 SHA-256 무결성 검증 (오프라인)
cd backend
uv run python -c "from app.recommender.reranker import OnnxBgeReranker; print(OnnxBgeReranker().verify_model_files())"
```

---

## 6. P1-02 (Issues #22, #24, #41) — 보안·예외·설정·의존성 점검

### 6.1 Issue #24 코드 안정화

- **경로 탈출 차단 (`rag_sources.py`)**: `_resolve_within_base(base, relative_path)`를 도입해 `audit_source_manifest()`와 `load_guideline_chunks()`에서 절대 경로, `../` 상위 경로 탈출, 외부 대상 심볼릭 링크를 `ValueError`로 차단.
- **손상 색인 무음 유료 재색인 차단 (`chroma_search.py`)**: `index_guideline_sources()`의 광범위 `except Exception: pass`를 제거. `active_pointer.json`이 없을 때만 초기 색인을 생성하고, 기존 포인터/컬렉션이 손상된 경우 `GuidelineSearchError`를 발생시켜 무음 유료 재색인을 차단(의도적 복구는 `force_rebuild=True`/`--rebuild` 명시).
- **외부 오류 마스킹 (`chroma_search.py`)**: `OpenAIEmbeddingBackend.embed_texts()`는 예외 클래스명과 정수 `status_code`만 기록하고 원시 본문을 차단. `index_guideline_sources()`의 로컬 예외 기록에서도 `sk-*` 토큰 패턴을 마스킹. `read_index_meta()`는 명시적 예외(`OSError`, `json.JSONDecodeError`, `UnicodeDecodeError`) + 경고 로그로 정리.
- **임상 단위 `mL` 토큰 정합 (`bm25_search.py`)**: `_UNIT_TOKEN_RE`에 `\d+(?:\.\d+)?\s*ml(?:/day)?`를 추가해 문서 주석과 정규식을 일치시킴.

### 6.2 Issue #41 `pip-audit` 실측 결과 및 운영 제약

실행 명령:
```bash
cd backend
uv export --frozen --no-emit-project --all-groups --format requirements-txt -o /tmp/requirements.txt
uvx pip-audit -r /tmp/requirements.txt --disable-pip --require-hashes
```

| 패키지 | 설치 버전 | 발견된 취약점 (5개 항목 / 4개 고유 CVE) | 수정 버전 | NutriSight 영향 및 대응 |
| --- | --- | --- | --- | --- |
| `chromadb` | `1.5.9` | `PYSEC-2026-311` (`CVE-2026-45829`), `PYSEC-2026-3814` (`CVE-2026-45833`), `PYSEC-2026-3813` (`CVE-2026-45830`), `PYSEC-2026-3815` (`CVE-2026-45831`) | **미등록 (없음)** | 모두 Chroma 서버 모드 관련 취약점. NutriSight는 로컬 `PersistentClient`만 사용하며 HTTP 서버 모드를 사용하지 않음. `chroma_search.py` 및 `index_guidelines.py`에 로컬 전용 및 신뢰할 수 없는 외부 `RAG_CHROMA_DIR` 마운트 금지 제약을 명시. |
| 그 외 118개 패키지 | locked | **0건** | — | 이상 없음 |

- **선택 의존성 분리 검토안 (`pyproject.toml`/`uv.lock` 미변경):** 향후 팀 합의 시 `chromadb`, `onnxruntime`, `tokenizers`, `pypdf`를 `[project.optional-dependencies] rag = [...]`로 분리해 기본 Fake/T3/T4 환경의 공격 표면과 설치 크기를 축소하는 방안을 제안한다. 단, 본 PR에서는 공유 `pyproject.toml`/`uv.lock`을 변경하지 않는다.

### 6.3 Issue #22 `Settings` 단일화 및 `var_dir` 통일 이관안 (`config.py` 미변경)

현재 `wiring.py`의 `_read_rag_env()`는 `os.getenv`와 `dotenv_values(BACKEND_ENV_FILE)`를 직접 읽고, 기본 색인/모델 경로가 `backend/var/`에 하드코딩되어 있다. 팀 합의 후 `app/config.py`의 `Settings` 및 `storage_paths(settings)`로 이관할 목표 구조는 다음과 같다:

1. `Settings`에 `rag_embedding_model`, `rag_chroma_dir`, `rag_sources_dir`, `rag_manifest_path`, `rag_min_relevance_score`, `rag_bm25_min_score`, `rag_hybrid_candidate_k`, `rag_hybrid_rrf_k`, `rag_rerank_model_dir`, `rag_rerank_manifest_path`, `rag_rerank_max_tokens`, `rag_rerank_top_n`, `openai_api_key: SecretStr | None`, `openai_base_url` 필드 추가.
2. `StoragePaths`에 `chroma_dir = var_dir / "chroma_guidelines"`, `rerank_model_dir = var_dir / "models" / "bge-reranker-v2-m3-onnx-int8"` 통합.
3. `_read_rag_env()` 제거 후 모든 `_build_*_search(settings)`가 `settings`와 `storage_paths(settings)`만 참조하도록 단일화.

---

## 7. 검증 결과 및 독립 교차검수

### 7.1 전체 백엔드 정적·회귀 검증 (실측)

| 검증 항목 | 실행 명령 | 결과 | 비고 |
| --- | --- | --- | --- |
| 의존성 잠금 검증 | `uv sync --locked` | **PASS** | Resolved 122, Checked 119 (`pyproject.toml`/`uv.lock` 미변경) |
| 린트 | `uv run ruff check .` | **PASS** | `All checks passed!` |
| 포맷 | `uv run ruff format --check .` | **PASS** | `208 files already formatted` |
| 정적 타입 검사 | `uv run pyright` | **PASS** | `0 errors, 1 warning` (기존 `seed_file.py:79` 1건만 유지) |
| 전체 백엔드 회귀 (`affbf21`) | `uv run pytest -q -k "not test_shutdown_waits_running_patch_before_releasing_lock"` | **2,037 passed, 1 deselected** (210.95s) | GP 보완 직전 전체 백엔드 회귀 기준, 0 failed |
| GP 보완 후 RAG·연동 회귀 | `uv run pytest -q tests/test_v052_stabilization.py tests/test_rag_v03_hardening.py tests/test_rag_scope_smoke_18.py tests/test_chroma_search.py tests/test_bm25_search.py tests/test_wiring.py` | **142 passed** (57.39s) | `test_v052_stabilization.py` 단독 **54 passed** (2.37s) 포함 (Issue #30 원문 10건 + 추가·Codex 19건 = 29건 차단, 정상·비오탐 4건 `FOUND`, `#23` 구색인 `R34` 차단 테스트 포함) |
| T4 간헐 타임아웃 (#32) | `timeout 10 uv run pytest -q tests/api/test_recommendation_writes.py::test_shutdown_waits_running_patch_before_releasing_lock` | **TIMEOUT (exit 124)** | 기존 Issue #32 유지(임의 삭제·skip 미수행, 별도 분리 기록) |
| 원문 매니페스트 감사 | `uv run python scripts/index_guidelines.py --audit-only` | **PASS** | 승인 4/4 `approved_ready`, 미승인 1종(`glim_2025_clnu_pdf`) 분리 |
| 실코퍼스 권고 번호 감사 | `load_guideline_chunks()` 1,159청크 전수 검사 | **PASS** | `TOTAL_CHUNKS=1159, R_CHUNKS=0, ASSIGNED_R_SECTION=0` (오귀속 0건) |
| 실 ONNX 모델 무결성 | `OnnxBgeReranker().verify_model_files()` | **PASS** | 로컬 544 MB `model_int8.onnx` 및 `tokenizer.json` SHA-256 일치 |
| Agent Preview 스모크 | `uv run python scripts/agent_preview_smoke.py --patient NS01` | **PASS** | `status=found`, `citations_verified=false`, `requires_clinical_review=true` |
| 보안 감사 (`#41`) | `uvx pip-audit -r /tmp/requirements.txt --disable-pip --require-hashes` | **완화 및 추적 중** | `chromadb 1.5.9` 서버 모드 CVE 4건(업스트림 수정 버전 미등록), 그 외 0건 |

### 7.2 독립 Codex CLI (`gpt-6.2-sol`) 2회 교차검수 요약

로컬 Codex CLI(`gpt-6.2-sol`, read-only, `web_search=disabled`)로 `7892070..HEAD` 전체 diff에 대해 2회 적대적 교차검수를 수행하고 주요 지적 사항을 반영하였다:

- **반영 완료:**
  - `#30`: 영문 투석/CKD/전해질/약물 어순 변형(`Dialysis protein intake target`, `CKD stage 4: how much protein per day?`, `CKD stage 4 daily protein intake`, `eGFR 18: potassium limit in mg/day?`, `혈액투석 환자 하루 단백질 60g 먹어도 되나요?`, `How many units of insulin should I take?`, `restart warfarin`) 차단 추가 및 `CKD protein intake assessment precautions` 비오탐 보정, `SafeRetrievalResult.evidence_found`를 선택 필드 말미로 이동해 위치 인자 호환성 보존.
  - `#23`: 선행 문장 뒤 헤더(`Prior recommendation text.\nRecommendation 20:`), 소수점 번호(`Recommendation 20.1`), 본문 없는 헤더(`Recommendation 20\n`), 본문 내 `R11` 참조(`See R11 for details`) 배제 추가 및 구색인 `R<n>` 역조회 차단 가드 추가.
  - `#31`: `threading.Lock` 이중 확인 잠금, 로드 직전 SHA-256 재검증, `_input_names` → `_tokenizer` → `_session` 안전 공개 순서 적용.
  - `#24`: `OpenAIEmbeddingBackend.embed_texts`에서 `from None`으로 원시 SDK 예외 체인 차단, `index_guideline_sources`에서 원문/모델 변경 여부와 무관하게 기존 활성 색인 건전성(`indexed_chunks <= 0` 포함) 우선 검증, `bm25_search.py` `500mL씩` 한국어 접미사 허용.
- **의도적 설계 트레이드오프 (잔여 위험 기록):**
  - `#31` 로드 직전 SHA-256 스트리밍 검증 후 `ort.InferenceSession(str(model_path))`로 로드한다. 544 MB ONNX 모델을 Python `bytes`로 메모리 복사하지 않음으로써 2 vCPU 환경의 2배 메모리 스파이크를 방지했으며, 로컬 신뢰 디렉터리 전제 하에 기동 시·로드 직전 이중 해시 검증을 유지한다.
  - `#30` 정규식 차단기는 보조 장치이며, 실제 T5 생성 Agent 구현 시(`#6`, `#21`) `requires_clinical_review=True` 강제 적용 및 출력 검증을 별도로 수행해야 한다.

---

## 8. v0.5.3 Advanced Retrieval 착수 기준선

1. **안전·무결성 기준선 확정:** Issue #30(원문 표 10건 + 추가·Codex 19건 = 총 29건 차단·오탐 제거·의료진 검토 필수 분리), Issue #23(실코퍼스 권고 번호 오귀속 0건 + 구색인 `R<n>` 공식 근거 인정 차단), Issue #31(ONNX 매니페스트·SHA-256 fail-closed·실패 캐싱), Issue #24(경로 탈출·무음 재색인·오류 마스킹)가 모두 자동화 회귀 테스트(`test_v052_stabilization.py` 54건)로 고정됨.
2. **팀 합의 대기 및 보안 추적 항목:** Issue #21(`EvidenceResolver` Protocol + `INDEX_ERROR`), Issue #22(`Settings`/`var_dir` 이관)는 **설계 완료 · 팀 합의 대기**, Issue #41(`chromadb 1.5.9` CVE 4건)은 로컬 전용 제약으로 **완화 및 추적 중** 상태를 유지한다.
3. **v0.5.3 연계 계획:** 별도 실험 브랜치에서 `SECTION_ID_VERSION`을 `"v2.0"` → `"v2.1"`로 상향하고 승인 후 Chroma 재색인을 수행해 구색인의 레거시 `R34` 메타데이터를 제거하며, 구조화 청킹·블라인드 평가셋 확대를 1개 변경씩 분리 측정한다.
