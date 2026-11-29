# NutriSight RAG — 시연 준비 및 백엔드 인계 검증 보고서

> 작성일: **2026-11-28 KST** · 기준 Upstream: `AI-SMTP/NutriSight@4fdfedb`  
> 대상 브랜치: `docs/rag-demo-handoff` (v0.5.3 실험 브랜치 `exp/rag-v0-5-3-advanced-retrieval@c033d4b` 보존)  
> 추가 유료 API 사용: **`0 calls` (`$0.000000`)**

---

## 1. GLIM XML SHA-256 불일치 분석 결과

| 항목 | 실측 결과 |
| --- | --- |
| 기존 승인 파일 (`docs/research/rag-sources/glim-2025/glim-5-year-update-2025-jpen.xml`) | **`d80cc184b117efd011cbd3936cceae1773f5e517c11bc30fdabe562f87610340`** (`164,861 bytes`, LF-only, UTF-8 without BOM) |
| 공식 PMC XML API 신규 다운로드 (`efetch.fcgi?db=pmc&id=12053077&retmode=xml`, 2026-11-29T07:36Z) | **`d80cc184b117efd011cbd3936cceae1773f5e517c11bc30fdabe562f87610340`** (`164,861 bytes`, **100% 바이트 단위 일치**) |
| 판본 / DOI / PMCID | `PMC12053077.1` · `PMID 40223699` · `DOI 10.1002/jpen.2756` |
| 원문 라이선스 (`<license>` 태그 실측) | **`CC BY-NC 4.0`** (`https://creativecommons.org/licenses/by-nc/4.0/`, 비상업적 연구·개발·시연 목적 복제/배포 허용, 출처 표기 필수) |

### 원인 분석 및 조치
- **PMC XML API 응답은 변경되지 않았습니다.** 따라서 `source_manifest.json`의 기대 해시(`d80cc184...`)는 정상이며 **변경하지 않습니다**.
- 팀 담당자 로컬 해시(`7d7ffb00...`)는 단순 LF→CRLF(`27f0084c...`), UTF-8 BOM(`654973e7...`), UTF-16LE(`ae70c5df...`) 변환과도 다르므로, 브라우저 XML 뷰어 "다른 이름으로 저장" 또는 PowerShell 텍스트 재인코딩/다른 엔드포인트(HTML 등) 저장에 의해 파일 내용이 달라졌을 가능성이 높습니다.
- **즉시 해결책**: [RAG_SETUP_GUIDE.md](RAG_SETUP_GUIDE.md) 2절의 `curl -fsSL` (Windows PowerShell은 `curl.exe -fsSL`) 바이너리 다운로드 명령으로 재수신하면 즉시 `d80cc184...`가 일치합니다. 필요 시 `CC BY-NC 4.0` 범위 내에서 팀 내부 비상업 시연용으로 승인 XML 원본을 별도 전달할 수 있습니다.

---

## 2. 시연 검색 모드 확정

- **주력 모드**: `GUIDELINE_SEARCH=hybrid` (`RAG_EMBEDDING_MODEL=text-embedding-3-large`, `RAG_HYBRID_CANDIDATE_K=10`, `RAG_HYBRID_RRF_K=60`, `OPENAI_API_KEY` 필수, **승인 원문 4종 + 벡터 DB 스냅샷 모두 필요**)
- **비상 대체 모드**: `GUIDELINE_SEARCH=bm25` (OpenAI API 장애 시 즉시 전환, `$0`, 승인 원문 4종만 필요)
- **단독 검증 모드**: `GUIDELINE_SEARCH=chroma` (벡터 DB + `OPENAI_API_KEY`)
- **선택 모드**: `GUIDELINE_SEARCH=hybrid_rerank` (CPU 지연이 크므로 기본 시연 비권장)
- v0.5.3 Parent-Child 및 실험용 Weighted RRF는 미적용하며, 공식 `develop@4fdfedb` 호환 v2.2 기준선(`900/180`, 1,159청크)을 유지합니다.

---

## 3. 전달 패키지 (`NutriSight_RAG_Demo_Pack.zip`) 명세

> 대용량 바이너리이므로 Git에 커밋하지 않고 로컬 공유 경로에만 생성했습니다.

- **생성 경로**: `backend/var/handoff/NutriSight_RAG_Demo_Pack.zip` (Git 미추적)
- **크기 / 파일 수**: `24,500,401 bytes` (**`23.37 MiB`**) / 12개 파일
- **ZIP SHA-256**: `1e55d541af386e5d09168dcbbc8061f1fe9124ee36cc191374eac80b0414afbe`
- **포함 항목**:
  - `chroma_guidelines/` (`active_pointer.json`, `versions/v20261128T060809Z_f51d456b/` 전체: `index_meta.json`, `chroma.sqlite3`, HNSW 색인 5개 파일)
  - `RAG_SETUP_GUIDE.md`, `.env.example` (실제 키 미포함), `VERSION.md`, `SHA256SUMS.txt`
- **제외 항목**: 실제 API 키, `.env` 실파일, 재배포 불가 원문 PDF/XML

---

## 4. 순수 `upstream/develop@4fdfedb` 호환성 검증 결과 (실측, `$0`)

격리된 detached worktree(`4fdfedba097e341dced405902c033107fc712251`)에서 압축 해제한 패키지를 직접 로딩하여 검증했습니다.

| 검증 항목 | 결과 | 실측 증거 |
| --- | --- | --- |
| 패키지 체크섬 (`sha256sum -c SHA256SUMS.txt`) | **PASS** | 11/11 파일 `OK` |
| 원문 SHA-256 감사 (`index_guidelines.py --audit-only`) | **PASS** | 4종 `approved_ready`, `missing_or_unapproved_doc_ids=[]` |
| `pytest -q tests/test_rag_v03_hardening.py` | **PASS** | **`6 passed in 51.30s`** |
| `GUIDELINE_SEARCH=bm25` 초기화·검색 | **PASS** | `BM25_OK hits=3 top1=kjg_elderly_nutrition_2019::p.5#c2` |
| 패키징된 Chroma DB 로딩 (`ChromaGuidelineSearch`) | **PASS** | `count=1159`, `dim=3072`, `collection=nutrisight_guideline_chunks`, `hits=3` |
| `GUIDELINE_SEARCH=hybrid` 초기화·검색 (오프라인 스텁) | **PASS** | `HYBRID_OK hits=3` (`candidate_k=10, rrf_k=60`) |
| 비상 복구 (`GUIDELINE_SEARCH=bm25` 전환) | **PASS** | `FALLBACK_BM25_OK hits=3 top1=khna_pressure_injury::p.241#c4` |

---

## 5. 알려진 제한사항 (Known Limitations)

1. **구 색인 인용 무결성 (Issue #23)**: 본 스냅샷은 공식 `develop@4fdfedb` 호환 v2.2 기준선(`section_id_version=v2.0`)이며, v0.5.2에서 추가된 파서 보강·`R34` stale 색인 차단 가드는 아직 공식 `develop` 미병합 상태입니다.
2. **Agent 800자 절단 (`HIT_TEXT_MAX=800`)**: v2.2 청킹(`900/180`) 특성상 일부 반환 청크가 800자를 초과할 수 있습니다(v0.5.3 EXP-03 Parent-Child는 EXP-08 블라인드 평가 통과 후 v0.5.4에서 반영 예정).
3. **`hybrid` 모드 원문 필수**: `GUIDELINE_SEARCH=hybrid`는 내부적으로 `bm25`를 함께 초기화하므로 승인 원문 4종 로컬 배치가 필수입니다.
