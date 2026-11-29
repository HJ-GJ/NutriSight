# NutriSight RAG — 승인 의료 문헌 4종 라이선스 및 공유 권한 검토 (`SOURCE_LICENSES.md`)

> 검토일: **2026-11-28 KST** · 기준 매니페스트: `backend/app/recommender/source_manifest.json` (`92dbd8a3...`)  
> 원칙: **무료 공개(Free Access)**와 **재배포 허용(Open License)**을 엄격히 구분하며, 원문·공식 페이지에 명시되지 않은 항목은 **`확인 필요`**로 표기합니다.  
> 안내: 본 문서는 원문 내 저작권·라이선스 고지를 바탕으로 한 기술·거버넌스 검토 자료이며, 공식 법률 자문을 대체하지 않습니다.

---

## 1. 4종 요약 비교표

| 항목 | ESPEN 2022 | KJG 2019 | GLIM 2025 JPEN XML | KHNA 욕창 가이드라인 |
| --- | --- | --- | --- | --- |
| **공식 저작권자** | ESPEN (Published by Elsevier Ltd.) | 대한소화기학회 (KSG) | The Author(s) / Wiley·ASPEN·ESPEN·Elsevier | 병원간호사회 (KHNA) |
| **원문 명시 라이선스** | **`All rights reserved`** | **`CC BY-NC 4.0`** | **`CC BY-NC 4.0`** | **미명시 (일반 저작권 보호 추정 · `확인 필요`)** |
| **무료 공개 여부** | 무료 공개 (ESPEN 공식 PDF) | 무료 공개 (오픈액세스) | 무료 공개 (PMC 오픈액세스) | 무료 공개 (KHNA 공식 PDF) |
| **재배포 허용 여부** | **비허용 (`All rights reserved`)** | **비상업 허용** (출처 표기) | **비상업 허용** (출처 표기) | **미명시 (`확인 필요`)** |
| **1. 비상업 교육·연구 이용** | 열람·인용 가능 / 복제·DB화는 **확인 필요** | **가능** (출처 표기) | **가능** (출처 표기) | 열람·참고 가능 / 추출·재배포는 **확인 필요** |
| **2. 팀 내부 원문 파일 공유** | **비권장 / 불가** (각자 공식 URL 다운로드) | **가능** (비상업·출처 표기, Git 미커밋) | **가능** (비상업·출처 표기, Git 미커밋) | **확인 필요** (각자 공식 URL 다운로드 권장) |
| **3. 추출 텍스트 포함 Chroma DB 공유** | **확인 필요 / 외부 재배포 불가** (319청크 포함) | **비상업 가능** (단독 기준, 22청크) | **비상업 가능** (단독 기준, 80청크) | **확인 필요 / 외부 재배포 불가** (738청크 포함) |
| **4. 임베딩·LLM API 처리** | **확인 필요** (Elsevier AI/TDM 정책 검토) | **비상업 연구 가능** (상용 불가) | **비상업 연구 가능** (상용 불가) | **확인 필요** (기관 정책 미명시) |
| **5. 출처 표기 / 추가 허가** | 출처 필수 + **재배포·상용 시 사전 허가 필요** | 출처 필수 / **상용 시 허가 필요** | 출처 필수 / **상용 시 허가 필요** | 출처 필수 + **재배포·DB 공유·상용 시 확인 필요** |

> **혼합 코퍼스 최소 권한 원칙 (중요)**  
> 통합 Chroma DB(`nutrisight_guideline_chunks`, 총 1,159청크)의 `chroma.sqlite3`에는 4종 문헌의 추출 텍스트(`documents`·`metadatas["text"]`)가 함께 저장되어 있습니다(ESPEN 319 + KHNA 738 + GLIM 80 + KJG 22).  
> 따라서 `KJG`·`GLIM`이 `CC BY-NC 4.0`이더라도 **통합 Chroma DB 전체의 공유·재배포는 가장 보수적인 문헌(`ESPEN 2022`, `KHNA`)의 제약을 따릅니다.**
> - **공개/외부 재배포 및 Git 커밋**: **전면 금지**
> - **팀 내부 시연 환경 구축 권장 방식**: 각 팀원이 공식 URL에서 원문 4종을 직접 내려받아 로컬에서 `index_guidelines.py`로 직접 색인 생성
> - **사전 구축 Chroma DB 패키지 공유 시**: 팀 외부 유출 금지, 비상업 시연 목적에 한정하며, 정식 배포·상용화 전 저작권자 사전 허가 또는 원문 텍스트 제외 구조 검토 필요

---

## 2. 문헌별 상세 검토

### 2.1 ESPEN 2022 — 노인 임상영양·수분 실무 가이드라인
- **문헌명**: *ESPEN practical guideline: Clinical nutrition and hydration in geriatrics* (`Clinical Nutrition` 41(4):958–989, 2022)
- **공식 출처 / DOI**: https://www.espen.org/files/ESPEN-Guidelines/ESPEN%5Fpractical%5Fguideline%5FClinical%5Fnutrition%5Fand%5Fhydration%5Fin%5Fgeriatrics.pdf · `DOI: 10.1016/j.clnu.2022.01.024`
- **원문 내 저작권 실측 (`p.1`, `p.2`)**: `0261-5614/© 2022 European Society for Clinical Nutrition and Metabolism. Published by Elsevier Ltd. All rights reserved.`
- **검토 상세**:
  1. **공식 저작권자 및 라이선스**: ESPEN 저작권, Elsevier Ltd. 출판, **`All rights reserved`** (무료 열람 제공이나 오픈 라이선스 아님).
  2. **비상업적 교육·연구 이용**: 개별 열람·학술 인용은 가능하나, 대량 복제·가공 DB 구축은 저작권 예외 범위 여부 **확인 필요**.
  3. **팀 내부 원문 파일 공유**: **불가 / 비권장** — 재배포 권한이 없으므로 팀원 각자가 ESPEN 공식 URL에서 직접 다운로드해야 합니다.
  4. **Chroma DB 공유**: 원문 추출 텍스트 319청크가 포함되므로 **외부 공유 불가 / 팀 내부 공유도 확인 필요**.
  5. **임베딩 및 LLM API 처리**: **확인 필요** — Elsevier 콘텐츠의 AI/LLM 입력·TDM(Text and Data Mining) 정책상 별도 허가 없이 제3자 AI 서비스로 전송하는 것은 제한될 수 있습니다. 테스트 시 API 제공사의 **학습 미사용(Zero Data Retention / No-Training)** 설정이 필수이며, 상용 서비스 전환 전 사전 허가가 필요합니다.
  6. **출처 표기 및 추가 허가**: 출처 표기 필수. 재배포·DB 공유·상용화 시 ESPEN/Elsevier 사전 서면 허가 필요.

### 2.2 KJG 2019 — 고령자의 영양 관리
- **문헌명**: 대한소화기학회지 「고령자의 영양 관리」 (*Nutritional Care for the Elderly*, *Korean J Gastroenterol* 2019;73(4):196–204, 백현욱)
- **공식 출처 / DOI**: https://doi.org/10.4166/kjg.2019.73.4.196
- **원문 내 라이선스 실측 (`p.1`)**: `Copyright © 2019. Korean Society of Gastroenterology.` · `This is an open access article distributed under the terms of the Creative Commons Attribution Non-Commercial License (http://creativecommons.org/licenses/by-nc/4.0) which permits unrestricted non-commercial use, distribution, and reproduction in any medium, provided the original work is properly cited.`
- **검토 상세**:
  1. **공식 저작권자 및 라이선스**: 대한소화기학회, **`CC BY-NC 4.0`** (오픈액세스).
  2. **비상업적 교육·연구 이용**: **가능** (출처 표기 필수).
  3. **팀 내부 원문 파일 공유**: **가능** (비상업 연구·시연 목적 한정, 출처 표기 유지, 프로젝트 정책상 Git 커밋 제외).
  4. **Chroma DB 공유**: 단독 문헌 기준 **비상업 공유 가능**(출처·라이선스 표기 필수). 단, 통합 DB 공유 시 ESPEN·KHNA 제약이 우선 적용됨.
  5. **임베딩 및 LLM API 처리**: 비상업적 연구·시연 목적의 검색/추론 처리는 CC BY-NC 4.0 범위 내 활용 가능(API 사업자 학습 미사용 설정 권장). **상업적 API/서비스 이용은 불가**하며 사전 허가 필요.
  6. **출처 표기 및 추가 허가**: 출처 표기 필수. 비상업 이용은 추가 허가 불필요, 상업 이용 시 대한소화기학회 사전 허가 필요.

### 2.3 GLIM 2025 JPEN XML — GLIM 5년 업데이트 (2025)
- **문헌명**: GLIM 5년 업데이트(2025) JPEN 동시 게재본 원문 XML (*JPEN* 2025;49(4):414–427)
- **공식 출처 / DOI / PMCID**: https://pmc.ncbi.nlm.nih.gov/articles/PMC12053077/ · XML API: https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id=12053077&retmode=xml · `DOI: 10.1002/jpen.2756` · `PMC12053077.1`
- **원문 내 라이선스 실측 (`<copyright-statement>`, `<license-p>`)**: `© 2025 The Author(s). Published by Wiley Periodicals LLC on behalf of ASPEN, and Elsevier Limited on behalf of ESPEN and Elsevier Ltd.` · `Creative Commons Attribution-NonCommercial 4.0 International (https://creativecommons.org/licenses/by-nc/4.0/)` — *permits use, distribution and reproduction in any medium, provided the original work is properly cited and is not used for commercial purposes.*
- **검토 상세**:
  1. **공식 저작권자 및 라이선스**: The Author(s) (Wiley·ASPEN·ESPEN·Elsevier 공동 출판), **`CC BY-NC 4.0`** (오픈액세스).
  2. **비상업적 교육·연구 이용**: **가능** (출처 표기 필수).
  3. **팀 내부 원문 파일 공유**: **가능** (비상업 연구·시연 목적 한정, 출처·DOI·라이선스 표기 유지, Git 커밋 제외).
  4. **Chroma DB 공유**: 단독 문헌 기준 **비상업 공유 가능**(출처·라이선스 표기 필수). 단, 통합 DB 공유 시 ESPEN·KHNA 제약이 우선 적용됨.
  5. **임베딩 및 LLM API 처리**: 비상업적 연구·시연 목적의 검색/추론 처리는 CC BY-NC 4.0 범위 내 활용 가능(API 사업자 학습 미사용 설정 권장). **상업적 서비스 전환 시 별도 허가 필요**.
  6. **출처 표기 및 추가 허가**: 출처 표기 필수. 비상업 이용은 추가 허가 불필요, 상업 이용 시 저작권자/출판사 사전 허가 필요.

### 2.4 KHNA 욕창 예방·관리 가이드라인
- **문헌명**: 근거기반 임상간호실무지침 「욕창간호 실무지침: 예방과 관리」 (2017년 12월 개정판, `khna_guide_ebp10.pdf`)
- **공식 출처**: https://khna.or.kr/home/data/khna_guide_ebp10.pdf
- **원문 내 저작권 실측**: PDF 본문·표지·말미(`p.1–4`, `p.273–276`)에 **오픈 라이선스(CC 등) 표기가 없음**. 또한 일부 부록 평가도구(`p.275` CRIES 등)에 *"본 도구를 사용하고자 하는 경우 저자의 동의를 받으십시오"*라는 개별 제3자 저작권 고지가 포함됨.
- **검토 상세**:
  1. **공식 저작권자 및 라이선스**: 병원간호사회(KHNA). **라이선스 미명시 — 일반 저작권 보호 추정 (`확인 필요`)**.
  2. **비상업적 교육·연구 이용**: 병원간호사회가 간호 실무·교육 참고용으로 무료 공개하였으나, 자동 텍스트 추출·재가공·DB화 허용 범위는 **`확인 필요`**.
  3. **팀 내부 원문 파일 공유**: **`확인 필요` (비권장)** — 재배포 허가가 명시되지 않았으므로 각 팀원이 `khna.or.kr` 공식 URL에서 직접 다운로드하는 것을 권장합니다.
  4. **Chroma DB 공유**: 원문 추출 텍스트 738청크(전체 DB의 63.7%)가 포함되므로 **외부 재배포 불가 / 팀 내부 공유도 `확인 필요`**.
  5. **임베딩 및 LLM API 처리**: **`확인 필요`** — 기관의 AI/외부 API 처리 정책이 명시되어 있지 않으므로 API 학습 미사용 정책을 유지하고, 정식 서비스 적용 전 병원간호사회 사전 협의가 필요합니다.
  6. **출처 표기 및 추가 허가**: 출처 표기 필수. 재배포·DB 공유·상용 서비스 이용 전 병원간호사회(및 부록 제3자 도구 저자) 사전 허가 확인 필요.

---

## 3. 실무 운영 권고 (시연 → 정식 서비스 전환 기준)

1. **현재 시연 단계 (비상업 내부 검증)**:
   - Git 저장소에는 원문 PDF/XML 및 Chroma DB를 **절대 커밋하지 않습니다**.
   - 팀원 로컬 세팅 시 **원문 4종은 각자 공식 URL에서 직접 다운로드**하는 것을 기본 원칙으로 합니다(GLIM XML·KJG는 CC BY-NC 4.0 범위 내 비상업 내부 공유 가능).
   - `NutriSight_RAG_Demo_Pack.zip`은 ESPEN·KHNA 추출 텍스트를 포함하므로 **외부 공개 링크로 배포하지 않고** 비공개 내부 시연 검증용으로만 제한합니다.
   - OpenAI / Anthropic 등 모든 외부 API 호출은 **모델 학습 미사용(No-Training)** 조건의 API 계정을 사용합니다.
2. **향후 외부 공개 / 상용 서비스 전환 전 필수 조치**:
   - `ESPEN 2022` (Elsevier), `KHNA` (병원간호사회)에 대한 **텍스트 마이닝·DB 저장·AI 응답 활용 서면 허가 확보** 또는 오픈 라이선스 대체 문헌 교체.
   - `KJG 2019`·`GLIM 2025`의 `NC(비상업)` 조건 해소를 위한 **상업적 이용 허가 확보**.
   - 응답 UI에 문헌명·발행처·연도·DOI/URL 출처 표기를 상시 노출.
