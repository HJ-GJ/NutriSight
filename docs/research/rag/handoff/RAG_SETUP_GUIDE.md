# NutriSight RAG — 백엔드 시연 환경 1페이지 설치 가이드

> 기준: 공식 `AI-SMTP/NutriSight` `develop` (`4fdfedb`) · RAG v2.2 (`text-embedding-3-large`, 1,159청크)  
> 주력 시연 모드: **`GUIDELINE_SEARCH=hybrid`** (비상 전환: **`GUIDELINE_SEARCH=bm25`**)

---

## 1. 지원 환경 및 의존성 설치
- **OS**: Linux / macOS / Windows 11 (PowerShell 또는 WSL2)
- **런타임**: Python 3.12+, [`uv`](https://docs.astral.sh/uv/)
```bash
cd backend
uv sync --dev
```

---

## 2. 공식 의료 원문 4종 다운로드 및 배치
`hybrid`·`bm25` 모드는 **승인 원문 4종**의 SHA-256 검증을 통과해야 기동됩니다(`chroma` 단독 모드는 벡터 DB만 필요).  
저장소 루트 기준 아래 경로에 저장합니다(Git 미추적).

| 로컬 경로 (`docs/research/rag-sources/` 하위) | 공식 다운로드 URL | 기대 SHA-256 (앞 12자리) |
| --- | --- | --- |
| `espen-geriatrics/espen-practical-guideline-geriatrics.pdf` | https://www.espen.org/files/ESPEN-Guidelines/ESPEN%5Fpractical%5Fguideline%5FClinical%5Fnutrition%5Fand%5Fhydration%5Fin%5Fgeriatrics.pdf | `b5456f29359f` |
| `kjg-elderly-nutrition-2019/kjg-2019-73-4-196-elderly-nutrition.pdf` | https://doi.org/10.4166/kjg.2019.73.4.196 | `5b3c2a0d43d4` |
| `glim-2025/glim-5-year-update-2025-jpen.xml` | https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id=12053077&retmode=xml | `d80cc184b117` |
| `khna-pressure-injury/khna-pressure-injury-guideline.pdf` | https://khna.or.kr/home/data/khna_guide_ebp10.pdf | `ad6a5b511a92` |

> **GLIM XML 해시 불일치 주의**: 브라우저 "다른 이름으로 저장"이나 PowerShell 텍스트 파이프(`Out-File`)로 저장하면 인코딩/줄바꿈이 변형되어 SHA-256이 어긋납니다. 반드시 바이너리 다운로드 명령을 사용하세요:
> ```bash
> # macOS / Linux (Windows PowerShell은 curl 대신 curl.exe 사용)
> curl -fsSL "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id=12053077&retmode=xml" \
>   -o docs/research/rag-sources/glim-2025/glim-5-year-update-2025-jpen.xml
> ```

---

## 3. 원문 SHA-256 무결성 감사 (`--audit-only`)
```bash
cd backend
uv run python scripts/index_guidelines.py --audit-only
```
출력 JSON에서 `"missing_or_unapproved_doc_ids": []` 및 4개 문서 `"status": "approved_ready"`를 확인합니다.

---

## 4. `backend/.env` 설정
`NutriSight_RAG_Demo_Pack.zip` 내 `.env.example`을 참고해 `backend/.env`를 작성합니다(실제 API 키는 절대 커밋 금지).

```dotenv
# 주력 시연 모드 (BM25 + Chroma RRF)
GUIDELINE_SEARCH=hybrid
OPENAI_API_KEY=sk-...
RAG_EMBEDDING_MODEL=text-embedding-3-large
RAG_CHROMA_DIR=var/chroma_guidelines
RAG_HYBRID_CANDIDATE_K=10
RAG_HYBRID_RRF_K=60
```
- **모드별 요구사항**:
  - `hybrid` (주력): 벡터 DB + 승인 원문 4종 + `OPENAI_API_KEY` (질의 임베딩용)
  - `bm25` (API 장애 비상용): 승인 원문 4종만 필요 (`$0`, 키 불필요)
  - `chroma` (벡터 단독): 벡터 DB + `OPENAI_API_KEY`

---

## 5. 벡터 DB 준비 (경로 A 권장 / 경로 B 직접 색인)

### 경로 A — 공유 패키지(`NutriSight_RAG_Demo_Pack.zip`) 로딩 (권장, `$0`)
1. `NutriSight_RAG_Demo_Pack.zip`을 임시 폴더에 풀고 무결성 검증:
   ```bash
   sha256sum -c SHA256SUMS.txt
   ```
2. 패키지 안의 `chroma_guidelines/` 폴더 전체를 **`backend/var/chroma_guidelines/`**로 복사합니다.
   (`active_pointer.json` + `versions/v20261128T060809Z_f51d456b/` 포함)

### 경로 B — 신규 색인 직접 생성 (OpenAI 유료 호출, 약 `$0.06` / 485k 토큰)
```bash
cd backend
uv run python scripts/index_guidelines.py --model text-embedding-3-large --persist-dir var/chroma_guidelines
```

---

## 6. (선택) ONNX Reranker 모델 배치 (`GUIDELINE_SEARCH=hybrid_rerank`)
기본 시연에서는 CPU 지연(`P95 ~13.8s`)으로 인해 `hybrid`를 권장하며 `hybrid_rerank`는 선택 사항입니다.  
사용 시 `BAAI/bge-reranker-v2-m3` ONNX INT8 모델·토크나이저 파일을 `backend/var/models/bge-reranker-v2-m3-onnx-int8/`에 배치하고 `GUIDELINE_SEARCH=hybrid_rerank`로 전환합니다.

---

## 7. 서버 기동 및 정상 동작 확인
```bash
cd backend
uv run fastapi dev
# 또는 운영/리로드 비활성: uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```
- 헬스체크: `curl http://127.0.0.1:8000/api/health` → `200 OK`
- 회귀 검증: `cd backend && uv run pytest -q tests/test_rag_v03_hardening.py`

---

## 8. 장애 대응 (비상 복구)
- **OpenAI API 타임아웃 / 쿼터 초과 / 키 오류 발생 시**: `backend/.env`에서 `GUIDELINE_SEARCH=bm25`로 변경 후 서버 재기동(즉시 `$0` 로컬 검색 복구).
- **Chroma 버전/경로 오류 시**: `backend/var/chroma_guidelines/active_pointer.json` 존재 여부 및 `RAG_CHROMA_DIR` 경로를 확인합니다.
