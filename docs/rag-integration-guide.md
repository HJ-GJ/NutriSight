# RAG 시연 환경 설치 가이드

> 시연 PC에서 가이드라인 검색을 `hybrid`(비상 `bm25`)로 켜고 백엔드를 띄우는 절차. 원문 4종 배치, 해시 감사, 색인 준비, 선택형 Reranker, 장애 전환을 다룬다.

시연 모드는 팀 제안안이다. 주력 `GUIDELINE_SEARCH=hybrid`, 비상 `GUIDELINE_SEARCH=bm25`로 쓰자고 제안한다. 코드 기본값은 그대로 `fake`이므로, `backend/.env`에 모드를 적지 않으면 실제 검색을 하지 않는다.

검색기 구조와 환경 변수 전체는 [가이드라인 검색 참조 문서](specs/guideline-search.md), 모드별 측정 결과는 [RAG 실험 보고서](rag-experiment-report.md), 원문 출처와 라이선스는 [원문 출처 문서](research/rag-sources/README.md)에 있다.

기준 코드: develop `4fdfedb`(인계 기준)와 그 이후 develop. RAG 색인: v2.2, `text-embedding-3-large`, 1,159청크.

## 1. 지원 환경과 의존성 설치

- **OS**: Linux/WSL2 또는 macOS. macOS에서는 2026-11-30 develop `5b5e74f`에서 `GUIDELINE_SEARCH=hybrid`로 백엔드가 기동하고 검색이 `status: ok`로 동작하는 것을 확인했다([시연 환경 설정 절차](demo-setup-guide.md) 11절). Windows 네이티브는 `app_lock`이 `fcntl`을 import해서 앱이 뜨지 않는다(#25). Windows에서는 WSL2를 쓴다. PowerShell은 원문 다운로드와 해시 확인에만 쓸 수 있다.
- **런타임**: Python 3.12(`>=3.12,<3.13`), [uv](https://docs.astral.sh/uv/)

```bash
cd backend
uv sync --locked
```

## 2. 원문 4종 배치

`hybrid`와 `bm25`는 승인 원문 4종이 로컬에 있고 SHA-256 감사를 통과해야 기동한다. 원문이 없거나 해시가 다르면 `ConfigError`로 멈춘다. `chroma` 단독 모드는 색인만 읽으므로 원문이 필요 없다.

저장소 루트의 `docs/research/rag-sources/` 아래에 둔다. 원문 파일은 git에 넣지 않는다(`.gitignore`로 제외). 그래서 클론 직후에는 하위 폴더가 없다. 이 절의 명령은 **저장소 루트에서** 실행하고, 먼저 폴더를 만든다.

```bash
# 저장소 루트에서
mkdir -p docs/research/rag-sources/{espen-geriatrics,kjg-elderly-nutrition-2019,glim-2025,khna-pressure-injury}
```

PowerShell에서는 `New-Item -ItemType Directory -Force -Path docs/research/rag-sources/glim-2025`처럼 폴더마다 만든다.

| 로컬 경로 (`docs/research/rag-sources/` 아래) | 공식 다운로드 | 기대 SHA-256 |
| --- | --- | --- |
| `espen-geriatrics/espen-practical-guideline-geriatrics.pdf` | <https://www.espen.org/files/ESPEN-Guidelines/ESPEN%5Fpractical%5Fguideline%5FClinical%5Fnutrition%5Fand%5Fhydration%5Fin%5Fgeriatrics.pdf> | `b5456f29359f345ab7c4943c54605934beff4c0175f206f96ca435a344f5355c` |
| `kjg-elderly-nutrition-2019/kjg-2019-73-4-196-elderly-nutrition.pdf` | <https://doi.org/10.4166/kjg.2019.73.4.196> | `5b3c2a0d43d45c84adb65283cdb2f35df812d6cd4fad1007eb515343881c86ef` |
| `glim-2025/glim-5-year-update-2025-jpen.xml` | <https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id=12053077&retmode=xml> | `d80cc184b117efd011cbd3936cceae1773f5e517c11bc30fdabe562f87610340` |
| `khna-pressure-injury/khna-pressure-injury-guideline.pdf` | <https://khna.or.kr/home/data/khna_guide_ebp10.pdf> | `ad6a5b511a92e7cc3646e5658c6a475bd0a832d20f4ea45d39db2645bbe2d838` |

기대 해시는 `backend/app/recommender/source_manifest.json`의 값이다. 매니페스트에 있는 다섯 번째 아티팩트 `glim-2025/glim-5-year-update-2025-clnu.pdf`는 `pending`이라 없어도 된다.

### GLIM XML은 바이너리로 받는다

팀 채널에서 `GLIM_XML_Approved_Handoff.zip`을 받을 수 있으면 먼저 6절에서 zip 해시를 확인하고, 그 안의 XML을 위 경로에 둔다. 받을 수 없으면 아래처럼 PMC XML API에서 직접 받는다.

GLIM XML을 브라우저의 "다른 이름으로 저장"이나 PowerShell 텍스트 파이프(`Out-File`)로 저장하면 인코딩이나 줄바꿈이 바뀌어 해시가 달라진다. 인계 때 팀원 로컬 해시 `7d7ffb00…`가 이렇게 어긋났다. PMC XML API 응답 자체는 바뀌지 않았다(164,861 bytes, UTF-8 BOM 없음, LF). 아래 명령으로 받는다.

```bash
# macOS / Linux / WSL2, 저장소 루트에서
curl -fsSL "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id=12053077&retmode=xml" \
  -o docs/research/rag-sources/glim-2025/glim-5-year-update-2025-jpen.xml
```

Windows PowerShell에서는 `curl` 대신 `curl.exe`를 쓰고, 줄을 잇지 말고 한 줄로 쓴다.

```powershell
curl.exe -fsSL "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id=12053077&retmode=xml" -o docs/research/rag-sources/glim-2025/glim-5-year-update-2025-jpen.xml
```

GLIM XML의 라이선스는 CC BY-NC 4.0이다. 팀 내부 비상업 시연에만 쓰고, 공개 저장소에 커밋하지 않는다.

## 3. 원문 감사

```bash
cd backend
uv run python scripts/index_guidelines.py --audit-only
```

출력 JSON에서 두 가지를 확인한다.

- `"missing_or_unapproved_doc_ids": []`
- 승인 4개 아티팩트가 모두 `"status": "approved_ready"`

아티팩트별로 다른 상태가 나오면 다음처럼 처리한다.

- `missing_file`: 파일이 없거나 경로가 다르다. 2절 표의 경로와 파일명을 확인한다.
- `hash_mismatch`: 내용이 다르다. 그 파일을 다시 받는다. GLIM XML이면 2절의 `curl` 명령을 쓴다.
- `invalid_format`: 매니페스트의 형식(PDF·XML)과 파일 내용이 다르다. 다른 판이나 HTML 페이지를 받았는지 확인한다.

## 4. `backend/.env` 설정

`backend/.env`에 적는다. 이 파일은 git에 넣지 않는다. 실제 키를 문서·커밋·채팅에 남기지 않는다.

```dotenv
# 주력 시연 모드 (팀 제안안: BM25 + Chroma RRF)
GUIDELINE_SEARCH=hybrid
OPENAI_API_KEY=sk-...
RAG_EMBEDDING_MODEL=text-embedding-3-large
RAG_HYBRID_CANDIDATE_K=10
RAG_HYBRID_RRF_K=60

# 비상 모드 (OpenAI API 장애 시)
# GUIDELINE_SEARCH=bm25
```

- `RAG_CHROMA_DIR`를 적지 않으면 `backend/var/chroma_guidelines/`를 쓴다. 인계 패키지의 `.env.example`처럼 `RAG_CHROMA_DIR=var/chroma_guidelines`라는 상대 경로를 쓰면 실행 위치 기준으로 풀리므로 `backend/`에서 실행해야 한다.
- 모드별로 필요한 것:

| 모드 | 승인 원문 4종 | 색인 | `OPENAI_API_KEY` | 비고 |
| --- | :---: | :---: | :---: | --- |
| `hybrid` | 필요 | 필요 | 필요 | 주력 제안 |
| `bm25` | 필요 | 불필요 | 불필요 | 비상 제안. 비용 $0 |
| `chroma` | 불필요 | 필요 | 필요 | 벡터 단독 확인용 |
| `hybrid_rerank` | 필요 | 필요 | 필요 | 선택. 6절 고정 SHA-256 모델 파일 검증 통과 시 기동(#31) |
| `local_hybrid` | 필요 | 필요 (`var/local_guidelines`) | 불필요 | v0.5.6 로컬 통합 후보 (`bge_m3_int8` / `arctic_m_v20_int8`), 외부 임베딩 전송 0건 |
| `fake` | 불필요 | 불필요 | 불필요 | 코드 기본값. 모의 인용 |

## 5. 색인 준비

색인은 `backend/var/chroma_guidelines/`에 둔다. 두 경로 중 하나를 고른다.

### 경로 A — 공유 패키지 배치 (권장, 비용 $0)

1. 6절에 따라 팀 채널에서 `NutriSight_RAG_Demo_Pack.zip`을 받고, **풀기 전에** zip SHA-256이 6절 표의 값과 같은지 확인한다. 다르면 풀지 말고 경로 B를 쓴다. zip 안의 `SHA256SUMS.txt`는 zip과 함께 바뀔 수 있으므로 신뢰 기준은 6절 표의 zip 해시다.
2. 해시가 맞으면 빈 임시 폴더에 풀고 내부 체크섬을 확인한다. 11개 파일 모두 `OK`여야 한다.

   ```bash
   sha256sum -c SHA256SUMS.txt          # macOS는 shasum -a 256 -c SHA256SUMS.txt
   ```

3. 패키지의 `chroma_guidelines/` 폴더 전체를 `backend/var/chroma_guidelines/`로 복사한다. `active_pointer.json`과 `versions/v20261128T060809Z_f51d456b/`가 함께 들어가야 한다.

스냅샷 정보: 활성 버전 `v20261128T060809Z_f51d456b`, `text-embedding-3-large` 3072차원, 1,159청크, 컬렉션 `nutrisight_guideline_chunks`, 추출기 v2.2, `section_id_version=v2.0`.

주의할 점:

- 색인 폴더에는 Chroma가 색인을 열 때 읽는 pickle 파일(`index_metadata.pickle`)이 들어 있다. 출처가 바뀐 폴더를 넣으면 임의 코드가 실행될 수 있다. 팀 채널에서 받고 zip 해시가 맞는 패키지만 쓴다. 출처를 확신할 수 없으면 경로 B로 직접 만든다.
- 색인에는 원문 청크 텍스트가 들어 있어 원문의 파생물이다. 공개 저장소나 공개 경로에 올리지 않는다.

### 경로 B — 직접 색인 (OpenAI 유료 호출, 약 $0.06)

원문 4종을 배치하고 감사를 통과한 뒤 실행한다. 1,159청크 기준 약 485k 입력 토큰이 든다.

```bash
cd backend
uv run python scripts/index_guidelines.py --model text-embedding-3-large --persist-dir var/chroma_guidelines
```

원문·매니페스트·모델·청킹 설정·추출기와 절 ID 판이 활성 색인과 같으면 API를 부르지 않고 건너뛴다. 새로 만들려면 `--rebuild`를 붙인다. 건너뛸 때도 스크립트가 임베딩 클라이언트를 먼저 만들기 때문에 `OPENAI_API_KEY`는 있어야 한다.

## 6. git 밖 파일 받기

큰 파일과 재배포 조건이 있는 원문은 git에 넣지 않고 팀 Google Drive로 배포한다. 링크는 이 문서에 적지 않는다. **팀 채널에서 받는다.** 받은 뒤 zip SHA-256을 확인한다.

| 파일 | 크기 | zip SHA-256 | 푸는 위치 |
| --- | ---: | --- | --- |
| `GLIM_XML_Approved_Handoff.zip` | 34,960 bytes | `f60b6ebe6fe839283635f2573f515bc873803d8336cc253cdbc5746b275c74cf` | 안의 `glim-5-year-update-2025-jpen.xml`을 `docs/research/rag-sources/glim-2025/`에 둔다 (폴더는 2절에서 만든다) |
| `NutriSight_RAG_Demo_Pack.zip` | 24,500,401 bytes | `1e55d541af386e5d09168dcbbc8061f1fe9124ee36cc191374eac80b0414afbe` | 안의 `chroma_guidelines/`를 `backend/var/chroma_guidelines/`에 둔다 (5절 경로 A) |

```bash
sha256sum NutriSight_RAG_Demo_Pack.zip                 # macOS: shasum -a 256, PowerShell: Get-FileHash -Algorithm SHA256
```

GLIM zip 안에는 `SHA256SUMS.txt`와 출처·라이선스 안내(`GLIM_XML_SOURCE_README.md`)가 함께 있다. 압축을 푼 폴더에서 `sha256sum -c SHA256SUMS.txt`로 2개 파일을 확인한다.

링크를 받을 수 없을 때:

- GLIM XML은 2절의 `curl` 명령으로 PMC XML API에서 직접 받는다. 해시가 같은 파일이 온다.
- 색인은 5절 경로 B로 직접 만든다. 원문 나머지 3종은 공식 다운로드 주소에서 받는다.

## 7. (선택) Reranker 모델 배치

`hybrid_rerank`는 선택이다. 2 vCPU에서 후보 6개(`RAG_RERANK_TOP_N=6`)로 측정한 P95가 약 13.8초라 시연 기본으로 제안하지 않는다. 코드 기본값은 후보 10개이고, 이때 단일 질의가 17.6초 걸린 기록이 있다. 켤 때는 `RAG_RERANK_TOP_N=6`을 함께 적는 것을 제안한다. 쓰려면 `BAAI/bge-reranker-v2-m3` ONNX INT8 파일을 고정 리비전에서 받아 `backend/var/models/bge-reranker-v2-m3-onnx-int8/`에 둔다(`RAG_RERANK_MODEL_DIR` 기본값).

- 모델 저장소: [Saegus/bge-reranker-v2-m3-onnx-int8](https://huggingface.co/Saegus/bge-reranker-v2-m3-onnx-int8)
- 고정 리비전: `a3a94bcee43b7624689be7ea1fcd6f69bb836b80`

| 파일 | 기대 SHA-256 |
| --- | --- |
| [model_int8.onnx](https://huggingface.co/Saegus/bge-reranker-v2-m3-onnx-int8/resolve/a3a94bcee43b7624689be7ea1fcd6f69bb836b80/model_int8.onnx) | `106ccda28483fc5be51d48c3e7495a965fb05df5f2954a9e2872e8f04a469f33` |
| [tokenizer.json](https://huggingface.co/Saegus/bge-reranker-v2-m3-onnx-int8/resolve/a3a94bcee43b7624689be7ea1fcd6f69bb836b80/tokenizer.json) | `69564b696052886ed0ac63fa393e928384e0f8caada38c1f4864a9bfbf379c15` |

기대 해시는 RAG 트랙 포크 v0.5.2 브랜치의 Reranker 매니페스트 값이다. develop에는 모델 파일 자동 무결성 검증이 없다(develop 미병합). `sha256sum`(PowerShell은 `Get-FileHash -Algorithm SHA256`)으로 직접 확인하고, 두 파일이 모두 맞을 때만 `GUIDELINE_SEARCH=hybrid_rerank`로 바꾼다. 다르면 `hybrid`를 유지한다.

모델 파일이 없거나 추론이 실패해도 앱은 뜬다. 그때는 `RERANK_UNAVAILABLE`로 `hybrid` 순위를 그대로 쓴다.

## 8. 기동과 확인

```bash
cd backend
uv run fastapi dev
# 리로드 없이: uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- 헬스체크: `curl http://127.0.0.1:8000/api/health` → `{"status": "ok"}`. 서버가 응답하는지만 본다. 검색기 상태는 알려 주지 않는다.
- RAG 회귀 테스트: `cd backend && uv run pytest -q tests/test_rag_v03_hardening.py`
- **키 없이는 뜨지 않는다**: `hybrid`·`chroma`·`hybrid_rerank`는 기동할 때 임베딩 클라이언트를 만든다. `OPENAI_API_KEY`가 없거나 비었거나 `your_`를 포함하면 `GuidelineSearchError`로 앱이 뜨지 않는다.
- **Dense 경로 확인**: `hybrid`는 기동할 때 색인을 열지 않는다. 색인이 없거나, 키가 형식만 갖추고 틀렸어도(예시의 `sk-...`를 그대로 둔 경우 포함) 앱은 뜨고, 첫 검색에서 `HybridGuidelineSearch dense 검색 실패 — BM25 fallback으로 전환` 경고만 남긴 채 BM25 단독으로 돈다. 이 상태는 화면이나 에이전트에 전달되지 않는다. 시연 전에 에이전트 대화로 검색을 한 번 일으키고 서버 로그에 이 경고가 없는지 본다. 기본 가짜 에이전트(`AGENT=fake`)는 질문에 "근거" 또는 "가이드라인"이 들어 있을 때만 검색 도구를 부른다. 예: "이 환자 단백질 보충 근거를 가이드라인에서 찾아줘".

## 9. 장애 대응

- **OpenAI API 타임아웃·쿼터 초과·키 오류**: `hybrid`는 이미 검색마다 BM25로 돌아가지만, 매 질의가 API 실패를 기다린다. `backend/.env`를 `GUIDELINE_SEARCH=bm25`로 바꾸고 서버를 다시 띄운다. API 없이 비용 $0으로 검색한다. 단, `bm25` 단독에는 `hybrid`의 Dense-empty 범위 밖 차단이 없어 범위 밖 질의도 결과가 나온다. 범위 밖 질의는 정규식 가드(`safe_search_guidelines`)만 막는다. `hybrid`가 BM25 단독으로 떨어진 상태도 같다.
- **색인 경로·버전 오류**: `backend/var/chroma_guidelines/active_pointer.json`이 있는지, `RAG_CHROMA_DIR`가 맞는 경로인지 확인한다.
- **기동 시 `ConfigError`(원문 누락·해시 불일치)**: 3절 감사를 다시 돌려 문제 파일을 찾는다. `hybrid`·`hybrid_rerank`에서도 안에서 `bm25`를 먼저 만들기 때문에 메시지는 `GUIDELINE_SEARCH=bm25 초기화 실패: …`로 나온다.
- **기동 시 `GuidelineSearchError`(키 없음)**: `backend/.env`의 `OPENAI_API_KEY`를 확인한다. 키를 바로 구할 수 없으면 `GUIDELINE_SEARCH=bm25`로 띄운다.

## 10. 인계 보고서 기준 검증 결과

이 절은 2026-11-28 RAG 인계 보고서가 develop `4fdfedb` 격리 worktree에서 측정한 결과를 옮긴 것이다. 이번 문서 작성 때 다시 실행하지 않았다.

| 검증 항목 | 결과 | 인계 보고서의 증거 |
| --- | --- | --- |
| 패키지 체크섬 (`sha256sum -c SHA256SUMS.txt`) | 통과 | 11/11 파일 `OK` |
| 원문 SHA-256 감사 (`--audit-only`) | 통과 | 4종 `approved_ready`, `missing_or_unapproved_doc_ids=[]` |
| `pytest -q tests/test_rag_v03_hardening.py` | 통과 | 6 passed (51.30초) |
| `GUIDELINE_SEARCH=bm25` 초기화·검색 | 통과 | hits=3, top1 `kjg_elderly_nutrition_2019::p.5#c2` |
| 패키지 Chroma 색인 로딩 (`ChromaGuidelineSearch`) | 통과 | count=1159, dim=3072, `nutrisight_guideline_chunks`, hits=3 |
| `GUIDELINE_SEARCH=hybrid` 초기화·검색 (오프라인 스텁) | 통과 | hits=3 (`candidate_k=10`, `rrf_k=60`) |
| 비상 전환 (`GUIDELINE_SEARCH=bm25`) | 통과 | hits=3, top1 `khna_pressure_injury::p.241#c4` |

`hybrid` 검증은 임베딩을 오프라인 스텁으로 바꾼 것이라 실제 OpenAI 호출을 포함하지 않는다.

## 11. 검토 실측 (2026-11-29)

이 절은 이번 문서를 쓰면서 직접 확인한 것이다.

- **zip 내부 체크섬 일치**: `NutriSight_RAG_Demo_Pack.zip`을 풀어 `SHA256SUMS.txt`로 11개 파일이 모두 일치했다. `GLIM_XML_Approved_Handoff.zip`도 2개 파일이 일치했다.
- **패키지 zip 해시 일치**: 두 zip의 SHA-256이 6절 표의 값과 같다.
- **매니페스트 해시 일치**: develop의 `backend/app/recommender/source_manifest.json` SHA-256이 패키지 `VERSION.md`의 `92dbd8a3835c2620d2ae0cbb5d7542289772e685580c033d3fb30a9d3ea3457e`와 같다.
- **기준 커밋 포함**: 인계 기준 커밋 `4fdfedb`가 develop에 들어 있다. 이후 develop 변경 중 RAG 검색 코드(`backend/app/recommender/`의 검색기 모듈, `index_guidelines.py`)를 바꾼 것은 없다. `wiring.py`는 같은 검색기 인스턴스를 추천 생성기에도 넘기도록 바뀌었을 뿐이다.

## 12. 알려진 제한

- **구 색인(`nutrisight_guideline_chunks` v2.0 스냅샷) vs 신규 파서(#23)**: v2.2 스냅샷(`var/chroma_guidelines/`)은 과거 `section_id_version=v2.0` 규칙으로 만든 정적 아티팩트다. 본 브랜치 파서(`extract_verified_recommendation_no`)는 서두 200자+단일 고유 권고 규칙으로 후미 참조 `R<n>` 오귀속을 차단하며, `local_hybrid` 색인은 수정된 추출기로 독립 생성된다.
- **800자 절단**: 청크가 900자(또는 Parent 750자)까지라 에이전트 도구(`HIT_TEXT_MAX=800`)에서 긴 구절은 뒷부분이 잘릴 수 있다.
- **`hybrid`·`local_hybrid`의 원문 필요**: 두 하이브리드 모두 내부에서 BM25 코퍼스를 함께 구성하므로 승인 원문 4종(SHA-256 검증 통과)이 필요하다.
- **비상 `bm25`의 범위 판별**: `bm25` 단독(또는 BM25로 떨어진 `hybrid`)에서는 범위 밖 질의를 정규식 가드만 막는다. 실험에서 BM25 단독의 범위 밖 거절률은 0%였다.
- **`local_hybrid` 통합 후보 안내**: 외부 임베딩 API 없이 동작하는 v0.5.6 `local_hybrid` 설치·모델 검증·색인·롤백 절차는 `backend/.env.example` 및 [v0.5.6 통합 준비 보고서](research/rag/current/v0.5.6/INTEGRATION_READINESS_REPORT.md)를 참고한다. 그 밖의 제한과 열린 이슈(#21~#25, #31, #41) 현황은 [가이드라인 검색 참조 문서](specs/guideline-search.md)에 있다.
