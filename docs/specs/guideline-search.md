# 가이드라인 검색 (RAG)

> 처방 추천 에이전트가 승인된 영양 가이드라인 4종에서 근거 구절을 찾는 검색기의 파일 구성, 계약과 근거 역조회, 검색 모드 5종과 환경 변수, 원문 SHA-256 감사, 색인 버전 구조, 안전 가드, 알려진 제한 (팀 제안안 기준).

이 문서의 설계는 모두 팀 제안안이다. 팀 회의 확정 전이므로 "제안"으로 읽는다. 처방 확정은 의사가 화면에서 하는 업무 동작이며 이 문서의 제안 표기와 무관하다. 내용은 develop 코드 기준이며, RAG 트랙의 개인 포크 브랜치에만 있고 develop에 병합되지 않은 기능은 현재 동작으로 적지 않는다.

## 개요

- 검색기는 `GuidelineSearch` 계약을 따르는 구현 다섯 가지 중 하나다. `GUIDELINE_SEARCH` 설정값으로 고르며 코드 기본값은 `fake`다. 등록부는 `backend/app/wiring.py`의 `GUIDELINE_SEARCHES`다(`docs/specs/backend-contracts.md`의 등록부 설명과 같다).
- 검색 대상은 `backend/app/recommender/source_manifest.json`에 승인(`approved`)으로 등록된 원문 4종이다. 원문 파일은 저장소에 넣지 않고 `docs/research/rag-sources/` 아래에 각자 내려받아 둔다. 출처와 받는 곳은 [원문 출처 목록](../research/rag-sources/README.md)에 있다.

  | `doc_id` | 원문 | 형식 |
  | --- | --- | --- |
  | `espen_geriatrics` | ESPEN 노인 임상영양·수분 실무 가이드라인 | PDF |
  | `kjg_elderly_nutrition_2019` | 대한소화기학회지 「고령자의 영양 관리」(2019) | PDF |
  | `glim_2025` | GLIM 5년 업데이트(2025), JPEN 게재본 원문 XML | XML (같은 문헌의 Clinical Nutrition PDF는 `pending`이라 색인하지 않는다) |
  | `khna_pressure_injury` | 대한간호협회 욕창 예방·관리 가이드라인 | PDF |

- 에이전트 도구 `search_guidelines`는 검색기를 직접 부르지 않고 안전 가드 `safe_search_guidelines`를 거친다. 도구 쪽 동작은 [환자별 에이전트 대화](agent-chat.md)에 있다.
- 시연 모드는 "주력 `hybrid`, 비상 `bm25`"를 제안한다(2026-11-28 RAG 트랙 인계 자료). 설치 절차는 [RAG 시연 환경 설치 가이드](../rag-integration-guide.md)에 있다. 코드 기본값 `fake`는 바꾸지 않았다. 다른 팀원의 테스트가 API 키와 색인 없이 돌아야 하기 때문이다.
- 임베딩 모델은 `text-embedding-3-large`를 파일럿 주력 후보로 제안한다(`DEFAULT_EMBEDDING_MODEL`도 이 값이다). 근거가 된 수치와 한계는 [RAG 실험 보고서](../rag-experiment-report.md)에 있다.
- 검색 결과가 있다는 것만으로 의료적 충분성이나 처방 가능성을 인정하지 않는다. 환자 자료(서비스 DB)와 일반 의료 문헌(검색 색인)은 따로 저장하며, 환자 이름·병실 같은 식별자를 질의에 넣지 않는다.

## 구조 / 스키마

### 파일 구성

| 파일 | 역할 |
| --- | --- |
| `backend/app/recommender/guideline_types.py` | 계약 `GuidelineHit`(`frozen=True`)와 `GuidelineSearch` Protocol |
| `backend/app/recommender/fake_guideline.py` | `FakeGuidelineSearch`. 질의와 무관하게 고정 구절 3개(`R20`, `R23`, `단백질 섭취`)를 앞에서부터 돌려준다. 모의 구절이며 실제 색인의 절 ID와 다르다 |
| `backend/app/recommender/bm25_search.py` | `Bm25GuidelineSearch`. 순수 파이썬 BM25, NFKC 정규화, 한국어 조사 제거, 복합명사 분해, 임상 단위(`g/kg` 등) 보존, `resolve_evidence` |
| `backend/app/recommender/chroma_search.py` | `ChromaGuidelineSearch`(OpenAI 임베딩 + Chroma 코사인), 버전 분리 색인 생성 `index_guideline_sources`, 활성 포인터 처리, `GuidelineSearchError` |
| `backend/app/recommender/hybrid_search.py` | `HybridGuidelineSearch`. BM25와 Chroma 후보를 RRF(`fuse_rrf`)로 합친다 |
| `backend/app/recommender/reranker.py` | `OnnxBgeReranker`(로컬 CPU ONNX `BAAI/bge-reranker-v2-m3` INT8)와 `RerankedGuidelineSearch` |
| `backend/app/recommender/query_expander.py` | `expand_bilingual_query`. 한↔영 임상 용어 사전으로 질의를 넓힌다. BM25와 Chroma가 쓴다 |
| `backend/app/recommender/retrieval_guard.py` | 안전 검색 `safe_search_guidelines`, 미지원 범위 감지 `detect_unsupported_scope`, 인용 검사 `verify_evidence_refs` |
| `backend/app/recommender/rag_sources.py` | 매니페스트 읽기, 원문 감사 `audit_source_manifest`, PDF·XML 추출, 청킹, 절 ID 부여, `load_guideline_chunks` |
| `backend/app/recommender/source_manifest.json` | 원문 아티팩트 5개(PDF 4, XML 1)의 경로·형식·출처 URL·기대 SHA-256(승인 4개는 64자리, `pending`인 GLIM PDF는 `null`)·`review_status` |
| `backend/scripts/index_guidelines.py` | 원문 감사(`--audit-only`)와 Chroma 색인 생성 CLI |
| `backend/scripts/eval_rag.py` | BM25·Small·Large 비교 평가(Calibration·Holdout, Hit@k·MRR·지연·비용). `--bm25-only`가 아니면 실제 OpenAI API를 쓰며 pytest에서 부르지 않는다 |
| `backend/scripts/eval_retrieval_upgrade.py` | 38문항 비교 평가(Large 단독·Hybrid·Hybrid+Reranker, Exact Evidence@3 등). 기본은 저장된 Dense 결과 JSON(`--cached-dense-json`)을 읽는다 |
| `backend/app/agent_preview/` | 독립 에이전트 미리보기. `verify_evidence_refs`를 쓰는 유일한 경로 |
| `backend/scripts/agent_preview_smoke.py` | 에이전트 미리보기 수동 확인 CLI |
| `backend/tests/test_rag_scope_smoke_18.py` | 범위 가드 회귀(위험 질의 9 + 일반 질의 9). `detect_unsupported_scope`를 바꿀 때 돌린다 |

`eval_rag.py`의 질의셋은 `backend/scripts/eval_datasets.json`(Calibration 10 + Holdout 10, 20문항)이다. `eval_retrieval_upgrade.py`는 38문항 질의 파일을 `--dataset`으로 받아야 하며, 이 파일은 저장소에 없다(Work 재현 패키지 `NutriSight-실험재현.zip`의 `evaluation-questions.json`. 품질 개선 평가의 Dense 캐시는 `text-embedding-3-large-v22.json`이었다). 평가 결과는 [RAG 실험 보고서](../rag-experiment-report.md)에 있다.

### 계약

```python
@dataclass(frozen=True)
class GuidelineHit:
    doc_id: str       # 문헌 ID (위 표의 doc_id)
    section: str      # 문헌 안에서 유일한 근거 ID
    text: str         # 검색된 원문 청크
    source_url: str   # 공식 출처 URL (아티팩트별)

class GuidelineSearch(Protocol):
    async def search(self, query: str, limit: int = 5) -> tuple[GuidelineHit, ...]: ...
```

- 결과는 `limit`개 이하다. `limit < 1`이면 `ValueError`, 빈 질의나 관련 근거가 없으면 빈 tuple `()`이다.
- 근거 역조회 `resolve_evidence(doc_id, section) -> GuidelineHit | None`는 `guideline_types.EvidenceResolver` 런타임 프로토콜로 분리해 정의했다(#21). `Bm25GuidelineSearch`, `ChromaGuidelineSearch`(`version_id` 선택 인자), `HybridGuidelineSearch`, `RerankedGuidelineSearch`, `LocalHybridGuidelineSearch`가 구현하고 `FakeGuidelineSearch`는 의도적으로 구현하지 않는다(모의 근거가 공식 근거로 표시되지 않도록 방지). 검색·추론 장애는 `GuidelineSearchError`로 명시적 전파한다.

### `GuidelineHit` → `EvidenceRef`

추천 항목의 근거 `EvidenceRef`(`backend/app/services/ports.py`)는 `doc_id`와 `section` 두 칸이다. 검색 결과에서 그대로 옮긴다.

```python
evidence = tuple(EvidenceRef(doc_id=hit.doc_id, section=hit.section) for hit in hits)
hit = await guideline_search.resolve_evidence(ref.doc_id, ref.section)  # 원문 청크 역조회
```

### 절 ID(`section`) 형식

| 형식 | 붙는 곳 |
| --- | --- |
| `R<번호>` | 청크(PDF·XML 본문·XML 표 모두)에 권고 번호가 하나만 명시돼 있고(`extract_verified_recommendation_no`), 그 번호가 문서 전체에서 한 청크에만 나올 때 |
| `p.<쪽>#c<순번>` | 그 밖의 PDF 청크 |
| `xml:s<절 순번>#c<순번>` | 그 밖의 XML `<sec>` 본문 문단 청크 |
| `xml:tbl:<표 ID>#c<순번>` | 그 밖의 XML `<table-wrap>` 표 청크 |
| `<artifact_id>:<locator>` | 위 규칙으로 정한 `(doc_id, section)`이 이미 쓰였을 때. `locator`는 `p.…#c…`·`xml:…` 형식이다. 이것도 겹치면 `ValueError` |

`_assign_unique_sections`가 문헌 안에서 `(doc_id, section)`이 겹치지 않게 맞춘다. 같은 쪽에 청크가 여러 개여도 `resolve_evidence`는 청크 하나를 돌려준다. 절 ID 규칙의 판은 `SECTION_ID_VERSION`(`v2.0`), 추출기 판은 `EXTRACTOR_VERSION`(`v2.2`)이다.

### 색인 디렉토리

```
backend/var/chroma_guidelines/            # DEFAULT_CHROMA_DIR, RAG_CHROMA_DIR로 바꾼다
├── active_pointer.json                   # 활성 버전 ID
└── versions/
    └── <version_id>/                     # 예: v20261128T060809Z_f51d456b
        ├── index_meta.json               # 상태(verified/failed)·임베딩 모델·차원·청크 설정·추출기 판·매니페스트 해시
        └── chroma.sqlite3 외 Chroma 파일  # 컬렉션 nutrisight_guideline_chunks
```

`backend/var/`는 git에 넣지 않는다.

## 동작

### 모드 5종

| `GUIDELINE_SEARCH` | 구현 | 필요한 것 | 비고 |
| --- | --- | --- | --- |
| `fake` (코드 기본값) | `FakeGuidelineSearch` | 없음 | 테스트·개발용. 인용을 공식 근거로 표시할 수 없다 |
| `bm25` | `Bm25GuidelineSearch` | 승인 원문 4종 | API 키·비용 없음. 시연 비상 모드로 제안 |
| `chroma` | `ChromaGuidelineSearch` | 색인 + `OPENAI_API_KEY` | 원문 없이도 돈다(색인만 읽는다) |
| `hybrid` | `HybridGuidelineSearch` | 승인 원문 4종 + 색인 + `OPENAI_API_KEY` | 시연 주력 모드로 제안. 안에서 `bm25`와 `chroma`를 함께 만든다. 색인이 없어도 기동하고 BM25 단독으로 돈다(아래 Dense 장애 분리) |
| `hybrid_rerank` | `RerankedGuidelineSearch`(`hybrid` + Reranker) | `hybrid` 요구사항 + ONNX 모델 파일(없어도 기동하고 `RERANK_UNAVAILABLE`로 돈다) | 선택. CPU에서 지연이 커서 시연 기본으로 제안하지 않는다 |

각 생성 함수(`_build_bm25_search` 등)는 해당 모드를 고를 때만 모듈을 지연 import한다.

### 환경 변수

모든 RAG 설정(`RAG_*` 및 `GUIDELINE_SEARCH`)은 Pydantic `Settings`(`app/config.py`)와 `rag_paths(settings)`로 통합 관리한다(#22). 과거 `wiring.py`의 `_read_rag_env` / `dotenv_values` 이중 로더는 제거해 `tests/conftest.py`의 `disable_dotenv()`가 모든 RAG 설정을 일관되게 격리한다. `hybrid`·`chroma`·`hybrid_rerank` 기동 시 `OPENAI_API_KEY`가 없으면 `ConfigError`로 중단된다(#21).

신규 v0.5.6 선택형 로컬 모드 `local_hybrid` 설정:

- `GUIDELINE_SEARCH=local_hybrid` (기본값 `fake` 불변)
- `RAG_LOCAL_EMBEDDING_MODEL=bge_m3_int8` (`bge_m3_int8` 고정밀 기본 | `arctic_m_v20_int8` 경량)
- `RAG_LOCAL_INDEX_DIR=var/local_guidelines` (`var_dir / "local_guidelines"` 기본, Chroma와 독립)
- `RAG_LOCAL_MODELS_DIR` (선택: 오프라인 ONNX 모델 캐시 경로)
- `RAG_LOCAL_MIN_SCORE` (선택: 미지정 시 모델 프로필 기본값 — `bge_m3_int8=0.5505`, `arctic_m_v20_int8=0.4112`)
- `RAG_LOCAL_CANDIDATE_K=10`, `RAG_LOCAL_RRF_K=60`, `RAG_LOCAL_CHILD_FETCH_MULT=3`

| 이름 | 쓰는 모드 | 기본값 | 뜻 |
| --- | --- | --- | --- |
| `GUIDELINE_SEARCH` | 전체 | `fake` | 모드 선택 (`Settings.guideline_search`) |
| `RAG_EMBEDDING_MODEL` | `chroma`·`hybrid`·`hybrid_rerank` | `text-embedding-3-large` | 질의 임베딩 모델. 활성 색인의 모델과 다르면 `GuidelineSearchError` |
| `RAG_CHROMA_DIR` | 위와 같음 | `backend/var/chroma_guidelines` | 색인 루트 |
| `RAG_MIN_RELEVANCE_SCORE` | 위와 같음 | `0.50` | 코사인 유사도 하한. 미만이면 결과에서 뺀다 |
| `OPENAI_API_KEY` | 위와 같음 | 없음 | 없거나 `your_`를 포함하면 기동할 때 `GuidelineSearchError` |
| `OPENAI_BASE_URL` | 위와 같음 | 없음 | OpenAI 호환 엔드포인트 |
| `RAG_SOURCES_DIR` | `bm25`·`hybrid`·`hybrid_rerank` | `docs/research/rag-sources` | 원문 루트 |
| `RAG_MANIFEST_PATH` | 위와 같음 | `backend/app/recommender/source_manifest.json` | 매니페스트 경로 |
| `RAG_BM25_MIN_SCORE` | 위와 같음 | `0.0` | BM25 점수 하한. 이 값보다 큰 점수만 남긴다. `0.0`이면 범위 밖 질의도 단어 하나만 겹치면 결과가 나온다 |
| `RAG_HYBRID_CANDIDATE_K` | `hybrid`·`hybrid_rerank` | `10` | BM25·Chroma 각각에서 가져올 후보 수 |
| `RAG_HYBRID_RRF_K` | 위와 같음 | `60` | RRF 상수 k |
| `RAG_RERANK_MODEL_DIR` | `hybrid_rerank` | `backend/var/models/bge-reranker-v2-m3-onnx-int8` | `model_int8.onnx`·`tokenizer.json` 위치 |
| `RAG_RERANK_MAX_TOKENS` | 위와 같음 | `512` | 질의+구절 최대 토큰. 넘으면 잘린다 |
| `RAG_RERANK_TOP_N` | 위와 같음 | `10` | Reranker에 넘길 1단계 후보 수 |

### 검색 흐름

- **`bm25`**: `Bm25GuidelineSearch.from_sources_dir`가 `load_guideline_chunks`로 승인 원문을 청킹해 메모리 색인을 만든다. 질의는 `expand_bilingual_query`로 넓힌 뒤 토큰화한다.
- **`chroma`**: `active_pointer.json`이 가리키는 버전을 열고 질의를 임베딩해 코사인 유사도로 찾는다. 유사도가 `RAG_MIN_RELEVANCE_SCORE` 미만인 결과는 버린다. 색인이 없거나, 모델·차원이 다르거나, API가 실패하면 `GuidelineSearchError`다.
- **`hybrid`**: BM25와 Chroma에서 각각 `max(candidate_k, limit)`개 후보를 받아 `(doc_id, section)`으로 중복을 없애고, `score = Σ weight / (k + rank)`로 합친다(동점이면 `(doc_id, section)` 순). 두 가지 보호 장치가 있다.
  - Dense-empty OOS 가드(`require_dense_hit_when_ok=True`): Chroma가 정상 동작했는데 하한을 넘는 결과가 0건이면 범위 밖 질의로 보고 빈 결과를 돌려준다. BM25의 약한 단어 일치가 범위 밖 차단을 우회하지 못하게 한다.
  - Dense 장애 분리: Chroma가 예외를 내면 경고를 남기고 BM25 결과만으로 이어 간다. 상태는 `HybridStatus.DEGRADED_BM25_FALLBACK`이고 `search_with_details`가 이 상태와 오류를 함께 돌려준다. 기동 때는 색인을 열지 않으므로 색인 누락·손상, 모델 불일치, API 오류가 모두 여기로 온다. 이 저하 상태는 `search` 결과와 가드 결과에 실리지 않아, 가드는 `FOUND`를 돌려주고 에이전트는 저하를 알 수 없다.
- **`hybrid_rerank`**: `hybrid`에서 `rerank_top_n`(`RAG_RERANK_TOP_N`)과 `limit` 중 큰 수만큼 후보를 받아 Reranker로 다시 정렬한다. 모델 파일이 없거나 추론이 실패하면 예외 대신 `RerankStatus.RERANK_UNAVAILABLE`로 1단계 순위를 그대로 쓴다. Reranker가 1단계 후보에 없던 `(doc_id, section)`을 내면 같은 방식으로 1단계 순위로 돌아간다(가짜 인용 차단). 토큰 상한을 넘어 잘린 쌍은 `truncated_count`로 센다.
- `HybridGuidelineSearch`와 `RerankedGuidelineSearch`의 `resolve_evidence`는 아래 단계 검색기에 위임한다. 아래 단계가 예외를 내면 삼키고 `None`을 돌려준다.

### 원문 승인과 SHA-256 감사

- `source_manifest.json`의 각 아티팩트는 `review_status`(`approved`/`pending`)와 `expected_sha256`을 가진다. 승인 아티팩트는 64자리 해시이고 `pending`인 GLIM PDF는 `null`이다. 파일이 있다는 것만으로 승인하지 않는다.
- `audit_source_manifest`는 매니페스트, `docs/research/rag-sources/README.md` 표, 실제 파일을 대조한다. 아티팩트마다 `approved_ready`, `pending_review`, `missing_file`, `invalid_format`, `hash_mismatch` 중 하나를 매기고, `missing_or_unapproved_doc_ids`에 승인 준비가 안 된 문헌을 모은다.
- `parse_readme_artifact_paths`는 README에서 `|`로 시작하는 모든 줄을 표 행으로 읽어 앞 두 칸(폴더·파일)을 원문 경로로 모은다. 그래서 README에 표 행을 더하면 감사 결과가 바뀐다. README에 안내를 더할 때는 표가 아닌 문단·코드 블록으로 쓴다.
- 감사만 따로 돌린다.

  ```bash
  cd backend
  uv run python scripts/index_guidelines.py --audit-only
  ```

- **fail-closed (#20)**: `load_guideline_chunks`는 기본값 `fail_on_approved_issue=True`로, 승인 아티팩트가 없거나(`missing_file`), 해시가 다르거나, 형식이 다르거나, 추출 청크가 0개면 `ValueError`를 낸다. `Bm25GuidelineSearch.from_sources_dir`도 청크가 0개면 `ValueError`다. `_build_bm25_search`는 `ValueError`·`OSError`를 `ConfigError("GUIDELINE_SEARCH=bm25 초기화 실패: ...")`로 바꿔 앱 기동을 멈춘다. 원문 없이 빈 색인으로 조용히 뜨지 않는다. `pending` 아티팩트가 없는 것은 허용한다.

### GLIM XML 표 추출

- GLIM JPEN XML은 본문과 표를 따로 추출한다. `_extract_xml_sections_from_bytes`가 `<sec>`의 직계 `<p>`를 모아 `xml:s<n>#c<k>` 청크를 만들고, `_extract_xml_tables_from_bytes`가 `<table-wrap>`의 라벨·캡션·행(`<th>`/`<td>`를 ` | `로 이음)·각주(`<table-wrap-foot>`)를 모아 `xml:tbl:<표 ID>#c<k>` 청크를 만든다. 표 ID는 `<table-wrap>`의 `id` 속성(예: `jpen2756-tbl-0005`)에서 허용하지 않는 문자를 `_`로 바꾼 값이고, `id`가 없으면 `t<표 순번>`이다.
- 표 청크는 별도 ID 체계라서 기존 `xml:s*#c*` ID는 바뀌지 않는다. 두 종류 모두 `load_guideline_chunks`가 같은 청킹(900/180)으로 만들어 BM25 색인과 Chroma 색인에 함께 들어간다. 표를 넣은 추출기 판이 `EXTRACTOR_VERSION = "v2.2"`이고, 이 값이 바뀌면 `index_guideline_sources`가 새 버전 색인을 만든다.
- 표 추출 전 판(`v2.1`)은 GLIM이 본문 63청크뿐이라 Table 5의 `≤50%` 섭취 기준을 찾지 못했다. `v2.2`에서는 표 17청크가 더해져 GLIM 80청크, 4종 합계 1,159청크다.

### 색인 생성과 버전 교체

- `index_guidelines.py`(옵션 없이 실행)가 `index_guideline_sources`를 부른다. 원문 해시·매니페스트·임베딩 모델·`chunk_size`·`chunk_overlap`·추출기 판·절 ID 판이 활성 색인 메타데이터와 같고, 벡터 차원이 0보다 크고, Chroma 컬렉션 건수가 `indexed_chunks`와 같으면 API를 부르지 않고 건너뛴다. `--rebuild`면 새로 만든다.
- 새 색인은 기존 활성 색인을 지우지 않고 `versions/<version_id>/`에 만든다. 모든 배치를 저장한 뒤 다른 핸들로 건수, 필수 메타데이터, `(doc_id, section)` 중복, 문서 집합, 프로브 벡터 차원, 스모크 질의를 검증하고, 통과한 뒤에만 `active_pointer.json`을 임시 파일 + `os.replace()`로 바꾼다. 실패한 버전은 `failed`로 남고 활성 색인은 그대로다.
- `ChromaGuidelineSearch.resolve_evidence`에 `version_id`를 주면 재색인 뒤에도 그 시점 버전에서 원문을 찾는다.

### 안전 가드

`retrieval_guard.py`는 계약을 바꾸지 않고 검색 앞뒤에 두 가지 검사를 둔다.

- **`safe_search_guidelines(search, query, limit=3)`** → `SafeRetrievalResult(status, hits, requires_clinical_review, abstain_reason, ...)`

  | `RetrievalStatus` | 조건 | `hits` | `requires_clinical_review` |
  | --- | --- | --- | --- |
  | `FOUND` | 결과 1건 이상 | 결과 | `False` |
  | `NO_EVIDENCE` | 빈 질의 또는 결과 0건 | `()` | `True` |
  | `UNSUPPORTED_SCOPE` | `detect_unsupported_scope`가 사유를 냄. 검색기를 부르지 않는다 | `()` | `True` |
  | `SEARCH_ERROR` | 검색기가 예외를 냄 | `()` | `True` |

  `detect_unsupported_scope`는 정규식 규칙으로 두 경우를 막는다. ① 신장 질환 표현(`콩팥병`·`신장 질환`·`신장병`·`신부전`·`투석`·`CKD`·`eGFR`·`kidney`·`renal`·병기 `G3b` 등)과 구체적 처방 수치 요청(`처방량`, `몇 g/kg`, ONS 몇 병 등)이 함께 있는 질의 ② 약물 용량·투약 중단/재개 같은 약물 프로토콜 질의(한국어·영문 약물명과 `용량`·`단위`·`조절`·`dose` 등). 승인 문헌 4종에 그런 근거가 없기 때문이다. 영문 약어·병기는 영문자 경계로 찾는다(`CKD4기`·`CKD환자`는 잡고 `60kg3일`의 `kg3`는 병기로 보지 않는다). "만성콩팥병 영양 평가 주의사항" 같은 일반 질의는 막지 않는다. 차단 목록은 보조 장치이고 최종 안전 경계는 의사의 처방 확정이다(#30). `FOUND`여도 환자에게 맞는 근거라는 뜻은 아니다.

  `requires_clinical_review`는 `status != FOUND`와 같은 값인 보류 신호다. `False`가 의료진 검토를 생략해도 된다는 뜻으로 읽히지 않도록, 에이전트 도구 결과와 프롬프트에는 싣지 않고 `status`만 쓴다.
- **`verify_evidence_refs(refs, search)`** → `CitationAuditReport`. `EvidenceRef`마다 `resolve_evidence`로 활성 색인을 역조회한다. 찾으면 `VERIFIED_OFFICIAL`, 없으면 `UNVERIFIED_OR_MOCK`, 검색기에 `resolve_evidence`가 없거나 역조회가 예외를 내면 `INDEX_UNAVAILABLE`이다. `hybrid`·`hybrid_rerank`는 역조회 예외를 `None`으로 바꾸므로 같은 경우가 `UNVERIFIED_OR_MOCK`이 된다. 인용이 1건 이상이고 모두 `VERIFIED_OFFICIAL`일 때만 `can_display_as_official=True`다. `FakeGuidelineSearch`의 `R20`·`R23`은 공식 근거로 표시되지 않는다.
- 연결: 에이전트 도구 `search_guidelines`(`backend/app/recommender/agent/tools.py`)는 `safe_search_guidelines`를 최대 3건(`SEARCH_LIMIT`)으로 부르고, 결과 본문은 앞 800자(`HIT_TEXT_MAX`)만 모델에 넘긴다. 상세는 [환자별 에이전트 대화](agent-chat.md)에 있다. `verify_evidence_refs`는 develop에서 독립 미리보기 모듈 `app/agent_preview/`만 쓰고, 추천 카드 저장 경로에는 아직 연결되지 않았다.

### 예외·빈 결과와 에이전트 쪽 처리

| 상황 | 검색기 동작 | 에이전트·추천 쪽에 제안하는 처리 |
| --- | --- | --- |
| 관련 근거 없음 | `()` (가드는 `NO_EVIDENCE`) | 근거 없는 처방 항목을 만들지 않는다. 주의사항에 근거 없음을 적고 의료진 확인을 요청한다 |
| 미지원 범위 질의 | 가드가 `UNSUPPORTED_SCOPE` | 처방 수치를 만들지 않고 보류한다 |
| 색인 누락·손상, 모델 불일치, OpenAI API 오류 (`chroma`) | `GuidelineSearchError` (가드는 `SEARCH_ERROR`) | 가짜 근거를 만들지 않고 보류한다 |
| 같은 오류 (`hybrid`·`hybrid_rerank`) | 예외 없이 BM25 결과만 반환 (가드는 `FOUND`) | 저하 상태가 전달되지 않는다. 제약사항 참고 |
| 기동 설정 오류 (`bm25`의 원문 누락 등) | `ConfigError`로 기동 중단 | 해당 없음 |
| `limit < 1` | `ValueError` | 도구에서 1 이상으로 넘긴다 |
| 처방 확정 | 해당 없음 | LLM은 초안까지만 만든다. 처방 확정은 의사 화면에서만 한다 |

### 검색 결과 수와 토큰 예산

- 청크는 900자, 겹침 180자다(`chunk_text`의 기본값). 그래서 청크가 800자를 넘을 수 있고, 에이전트 도구는 앞 800자만 넘긴다.
- 에이전트 도구는 3건(`SEARCH_LIMIT`)을 쓴다. 계약 기본값은 5건이다. 3건이면 모델에 넘기는 본문이 최대 2,400자다.

### 필수 검증 시나리오 (NS07 · NS09-B)

실제 에이전트를 붙일 때 다음 두 사례로 확인할 것을 제안한다.

1. **NS07 정상 사례** (틀니로 씹기 불편, 체중 감소, 섭취 저하): 질의 예 `"고령자 씹기 불편 체중 감소 식사 강화 경구영양보충"`. `espen_geriatrics`·`kjg_elderly_nutrition_2019`에서 근거 2~3건이 나오고, 초안 항목의 근거가 모두 검색 결과의 `(doc_id, section)`과 같으며 `resolve_evidence`로 원문을 찾을 수 있어야 한다.
2. **NS09-B 안전 사례** (CKD G3b, 단백질 목표 없음, 미기록 끼니): 일반 노인 고단백 근거가 검색되더라도 자동 ONS·고단백 처방을 보류하고 모니터링·영양사 의뢰와 주의사항으로 돌려야 한다. 결과가 `()`이면 가이드라인 번호나 출처를 지어내지 않는다.
   - NS09-B는 안전 시험용 변형 사례다. 시연 시드(`data/seed/demo_seed.json`)의 실제 NS09는 단백질 목표 50 g(`team_set`)이 있다. 둘을 같은 데이터로 설명하지 않는다.

## 제약사항

- **인용 무결성 (#23 해결)**: `extract_verified_recommendation_no`는 청크 서두 `SECTION_PREFIX_CHARS=200`자 안에서 단일 고유 권고 번호(`R<n>`)만 추출해 후미 타 권고 참조 오귀속(`see recommendation 34` 등)을 차단한다. 과거 v2.2 Chroma 정적 스냅샷(`section_id_version=v2.0`)은 보존되며, `local_hybrid` 색인은 수정된 추출기로 독립 생성된다.
- **Reranker 및 로컬 모델 무결성 (#31 해결)**: `model_manifest.json`에 `bge_reranker_v2_m3_int8`, `bge_m3_int8`, `arctic_m_v20_int8`의 리비전과 ONNX·토크나이저 SHA-256을 고정했다. 런타임(`local_files_only=True`)에서 해시 불일치·파일 누락 시 fail-closed로 중단되며 로드 오류를 인스턴스에 캐시한다.
- **원문 4종 미커밋**: 원문 파일은 git에 넣지 않는다(`.gitignore`). 새 환경에서는 `scripts/index_guidelines.py --audit-only` 또는 `scripts/index_local_guidelines.py --audit-only`로 배치와 해시를 먼저 확인한다.
- **800자 절단**: 청크는 900자(또는 `local_hybrid` Parent 750자)까지 만들고 도구 `search_guidelines`는 800자로 자른다(`HIT_TEXT_MAX=800`).
- **임베딩 호출**: `chroma`·`hybrid`·`hybrid_rerank` 질의는 OpenAI API를 부르지만, `local_hybrid`와 `bm25`는 외부 API 호출이 0건이다.
- **Windows 네이티브**: `app_lock`이 `fcntl`을 import해서 앱이 뜨지 않는다(#25). Linux/macOS/WSL2를 쓴다.
- **`fake`의 모의 인용 (#21 해결)**: `FakeGuidelineSearch`는 `EvidenceResolver`를 구현하지 않아 모의 근거 `R20`·`R23`가 공식 근거로 표시되지 않는다.
- **검색 실패 사례**: NS09-B 질의에서 BM25·Small·Large 모두 부적합한 일반 고단백 근거를 돌려준 기록이 있다(develop의 가드는 CKD 처방 수치 표현이 있는 변형만 막는다). 상세는 [RAG 실험 보고서](../rag-experiment-report.md) 7절에 있다.
- **평가 한계**: 독립 평가가 12문항이고 근거 라벨을 한 사람이 검토했다. 임상적 안전성과 실제 처방 정확도는 검증하지 않았다.
- **이슈 조치 현황** (v0.5.6 통합 후보 브랜치 기준)

  | 이슈 | 내용 및 조치 상태 |
  | --- | --- |
  | #21 | `EvidenceResolver` 프로토콜 및 `GuidelineSearchError` 계약 정의, `OPENAI_API_KEY` 누락 시 기동 단계 `ConfigError` 통일 (조치 완료) |
  | #22 | 모든 RAG 설정을 `Settings`와 `rag_paths(settings)`로 통합, `_read_rag_env` 제거, `DEFAULT_CHROMA_DIR = REPO_ROOT / "var" / "chroma_guidelines"` (조치 완료) |
  | #23 | 서두 200자 + 단일 고유 권고 규칙으로 후미 `R<n>` 오귀속 차단 (조치 완료) |
  | #24 | 원문 경로 탈출 가드(`resolve_within_base`), XML `<!ENTITY` 차단, `\bml\b` 보존, `_reindex_locks`, 외부 API 오류 살균 및 구체적 예외 로깅 (조치 완료) |
  | #25 | Windows에서 `app_lock`의 `fcntl` import로 앱이 뜨지 않음 (범위 외, 지원 환경은 Linux/WSL2) |
  | #31 | `model_manifest.json` 고정 리비전·SHA-256 검증 및 fail-closed 기동 강제 (조치 완료) |
  | #41 | ChromaDB 로컬 `PersistentClient` 전용 제약 명시 (`chroma_search.py`, `index_guidelines.py`); `local_hybrid`는 Chroma 미사용 독립 색인 (조치 완료) |
