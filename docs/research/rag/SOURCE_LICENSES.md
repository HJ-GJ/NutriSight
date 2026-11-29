# NutriSight RAG — 승인 의료 문헌 4종 라이선스 및 공유 권한 검토 (`SOURCE_LICENSES.md`)

> 검토일: **2026-11-28 KST** · 기준 매니페스트: `backend/app/recommender/source_manifest.json` (`92dbd8a3...`)  
> 원칙: **무료 공개(Free Access)**, **재배포 허용(Open License)**, **공식 원문 직접 다운로드**, **텍스트 마이닝(TDM)·DB 구축 권한**을 엄격히 구분하며, 원문·공식 페이지에 명시되지 않은 항목은 **`확인 필요`**로 표기합니다.  
> 안내: 본 문서는 원문 내 저작권·라이선스 고지를 바탕으로 한 기술·거버넌스 검토 자료이며, 공식 법률 자문을 대체하지 않습니다.

---

## 1. 기술적 승인 상태 vs 라이선스 승인 상태 분리 현황

> **`source_manifest.json`의 `approved` 상태는 원문 무결성·파싱·검색 품질 기준의 `기술적 승인`만을 의미하며, 저작권·라이선스 승인을 대체하지 않습니다.**

| 문헌 | 기술적 승인 상태 (`source_manifest.json`) | 라이선스 승인 상태 (비상업 연구·시연) | 라이선스 승인 상태 (상용·외부 배포) |
| --- | --- | --- | --- |
| **ESPEN 2022** | `approved_ready` (SHA-256·파싱 검증 완료) | **`확인 필요`** (`All rights reserved` — 열람 외 복제·TDM·DB화 미확인) | **불가 (사전 서면 허가 필요)** |
| **KJG 2019** | `approved_ready` (SHA-256·파싱 검증 완료) | **승인 가능 (`CC BY-NC 4.0`, 출처 표기 필수)** | **불가 (대한소화기학회 상업 허가 필요)** |
| **GLIM 2025 JPEN XML** | `approved_ready` (SHA-256·파싱 검증 완료) | **승인 가능 (`CC BY-NC 4.0`, 출처 표기 필수)** | **불가 (출판사·학회 상업 허가 필요)** |
| **KHNA 욕창 가이드라인** | `approved_ready` (SHA-256·파싱 검증 완료) | **`확인 필요`** (라이선스 미명시, 부록 제3자 도구 저작권 별도) | **불가 (병원간호사회 사전 허가 필요)** |
| **통합 Chroma DB (`1,159`청크)** | `verified` (`v2.2`, 4종 혼합 색인) | **`공유 권한 확인 대기`** (ESPEN 319 + KHNA 738 추출 텍스트 포함) | **불가 (외부 재배포·Git 커밋 전면 금지)** |

---

## 2. 핵심 거버넌스 구분 기준 (오해 방지)

1. **비공개·비상업 팀 내부 공유 ≠ 재배포 허용**:
   - 파일이 비공개이거나 비상업적 팀 내부 시연 용도라 하더라도, 저작권법상 제3자(다른 팀원 포함)에게 원문 파일이나 추출 텍스트 DB를 전달하는 행위는 별도의 **복제·전송(재배포)**에 해당할 수 있습니다. 따라서 비공개·비상업 공유가 곧 재배포 허용을 의미하지 않습니다.
2. **공식 원문 직접 다운로드 ≠ 텍스트 마이닝(TDM)·DB 구축 권한**:
   - 각 팀원이 공식 웹사이트에서 원문을 직접 내려받아 개인 열람하는 것과, 이를 자동 파싱·청킹·임베딩하여 검색용 데이터베이스(Chroma DB)를 구축·보관하는 권한(TDM/2차적 복제)은 별개로 판단해야 합니다.
3. **통합 Chroma DB 분류 (`공유 권한 확인 대기`)**:
   - 통합 Chroma DB(`nutrisight_guideline_chunks`, 1,159청크)에는 `ESPEN 2022`(319청크)와 `KHNA`(738청크)의 원문 추출 텍스트가 함께 저장되어 있습니다. 따라서 혼합 코퍼스 최소 권한 원칙에 따라 통합 DB 패키지는 **`공유 권한 확인 대기`** 상태로 분류하며, 외부 공개·Git 커밋을 금지합니다.
4. **No-Training vs Zero Data Retention (ZDR) 정책 구분**:
   - **No-Training(학습 미사용)**: API로 전송한 입력 텍스트를 모델 학습에 사용하지 않는 정책(일반 유료 API 기본 조건인 경우가 많음).
   - **Zero Data Retention (ZDR, 무보관)**: 남용 모니터링용 임시 로그조차 저장하지 않는 정책(별도 엔터프라이즈 계약·설정 필요).
   - 두 정책은 서로 다르며, **어느 쪽을 적용하더라도 저작권자의 제3자 API 전송·처리 허가를 자동으로 대체하지는 않습니다.**
5. **유료 API 사용 여부 vs `CC BY-NC`의 상업적 이용 판단 기준 구분**:
   - `CC BY-NC 4.0`의 **비상업적(NonCommercial)** 기준은 **이용 행위의 주된 목적이 상업적 이익 또는 금전적 보상을 위한 것인지**로 판단합니다.
   - 비상업적 교육·연구·내부 시연에서 개발 인프라 비용으로 유료 임베딩/LLM API를 호출하는 행위 자체는 곧바로 상업적 이용을 의미하지 않습니다. 반대로, 무료 오픈소스 도구만 사용하더라도 **영리·상용 서비스나 유료 제품 제공 목적**이라면 `NC` 조건 위반에 해당합니다.

---

## 3. 4종 상세 비교표

| 항목 | ESPEN 2022 | KJG 2019 | GLIM 2025 JPEN XML | KHNA 욕창 가이드라인 |
| --- | --- | --- | --- | --- |
| **공식 저작권자** | ESPEN (Published by Elsevier Ltd.) | 대한소화기학회 (KSG) | The Author(s) / Wiley·ASPEN·ESPEN·Elsevier | 병원간호사회 (KHNA) |
| **원문 명시 라이선스** | **`All rights reserved`** | **`CC BY-NC 4.0`** | **`CC BY-NC 4.0`** | **미명시 (일반 저작권 보호 추정 · `확인 필요`)** |
| **무료 공개 여부** | 무료 공개 (ESPEN 공식 PDF) | 무료 공개 (오픈액세스) | 무료 공개 (PMC 오픈액세스) | 무료 공개 (KHNA 공식 PDF) |
| **재배포 허용 여부** | **비허용 (`All rights reserved`)** | **비상업 허용** (출처 표기) | **비상업 허용** (출처 표기) | **미명시 (`확인 필요`)** |
| **공식 원문 직접 다운로드** | 가능 (개별 열람) | 가능 | 가능 | 가능 (개별 열람) |
| **텍스트 마이닝(TDM)·DB 구축** | **`확인 필요`** (Elsevier TDM 정책 검토) | **비상업 가능** (출처 표기) | **비상업 가능** (출처 표기) | **`확인 필요`** (기관 정책 미명시) |
| **팀 내부 원문 파일 공유** | **불가 / 비권장** (비공개 공유도 재배포 비허용) | **비상업 가능** (출처 표기, Git 미커밋) | **비상업 가능** (출처 표기, Git 미커밋) | **`확인 필요`** (비권장, 각자 직접 다운로드) |
| **추출 텍스트 포함 Chroma DB 공유** | **`공유 권한 확인 대기`** (319청크 포함) | **단독 기준 비상업 가능** (통합 DB는 확인 대기) | **단독 기준 비상업 가능** (통합 DB는 확인 대기) | **`공유 권한 확인 대기`** (738청크 포함) |
| **임베딩·LLM API 처리** | **`확인 필요`** (No-Training·ZDR과 별개로 허가 확인) | **비상업 연구 가능** (영리 서비스 불가) | **비상업 연구 가능** (영리 서비스 불가) | **`확인 필요`** (No-Training·ZDR과 별개로 확인) |
| **출처 표기 / 추가 허가** | 출처 필수 + **재배포·TDM·상용 시 사전 허가 필요** | 출처 필수 / **상용 시 허가 필요** | 출처 필수 / **상용 시 허가 필요** | 출처 필수 + **재배포·TDM·상용 시 확인 필요** |

---

## 4. 문헌별 상세 근거 및 공식 출처

### 4.1 ESPEN 2022 — 노인 임상영양·수분 실무 가이드라인
- **문헌명**: Volkert D, Beck AM, Cederholm T, et al. *ESPEN practical guideline: Clinical nutrition and hydration in geriatrics*. `Clinical Nutrition` 2022;41(4):958–989.
- **공식 출처 / DOI**: https://www.espen.org/files/ESPEN-Guidelines/ESPEN%5Fpractical%5Fguideline%5FClinical%5Fnutrition%5Fand%5Fhydration%5Fin%5Fgeriatrics.pdf · `DOI: 10.1016/j.clnu.2022.01.024`
- **원문 내 저작권 실측 (`p.1`, `p.2`)**: `0261-5614/© 2022 European Society for Clinical Nutrition and Metabolism. Published by Elsevier Ltd. All rights reserved.`
- **핵심 제약**: 무료 공개 PDF이나 `All rights reserved`입니다. 개별 직접 다운로드는 가능하지만, 팀 내부 파일 공유(비공개·비상업 포함), 자동 TDM·Chroma DB 구축·공유, 제3자 LLM/임베딩 API 전송은 모두 **`확인 필요`**이며 재배포·상용화 시 ESPEN/Elsevier 사전 서면 허가가 필요합니다.

### 4.2 KJG 2019 — 고령자의 영양 관리
- **문헌명**: 백현욱(Hyun Wook Baik). 「고령자의 영양 관리」 (*Nutritional Care for the Elderly*), *대한소화기학회지(Korean J Gastroenterol)* **2019;73(4):196–201**.
- **공식 출처 / DOI**: https://doi.org/10.4166/kjg.2019.73.4.196
- **원문 내 라이선스 실측 (`p.1`)**: `Copyright © 2019. Korean Society of Gastroenterology.` · `This is an open access article distributed under the terms of the Creative Commons Attribution Non-Commercial License (http://creativecommons.org/licenses/by-nc/4.0) which permits unrestricted non-commercial use, distribution, and reproduction in any medium, provided the original work is properly cited.`
- **핵심 제약**: `CC BY-NC 4.0`에 따라 비상업적 교육·연구·시연 목적의 직접 다운로드, 팀 내부 공유, TDM·단독 DB 구축 및 비상업 API 추론 처리가 가능합니다(출처 표기 필수). 영리·상용 서비스 이용 시에는 대한소화기학회 사전 허가가 필요합니다.

### 4.3 GLIM 2025 JPEN XML — GLIM 5년 업데이트 (2025)
- **문헌명**: Jensen GL, Cederholm T, Correia MITD, Gonzalez MC, Fukushima R, Pisprasert V, et al. (총 43명). *GLIM consensus approach to diagnosis of malnutrition: A 5-year update*. *JPEN. Journal of Parenteral and Enteral Nutrition* 2025;49(4):414–427.
- **공식 출처 / DOI / PMCID**: https://pmc.ncbi.nlm.nih.gov/articles/PMC12053077/ · XML API: https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id=12053077&retmode=xml · `DOI: 10.1002/jpen.2756` · `PMC12053077.1` · `PMID 40223699`
- **원문 내 라이선스 실측 (`<copyright-statement>`, `<license-p>`)**: `© 2025 The Author(s). Published by Wiley Periodicals LLC on behalf of ASPEN, and Elsevier Limited on behalf of ESPEN and Elsevier Ltd.` · `Creative Commons Attribution-NonCommercial 4.0 International (https://creativecommons.org/licenses/by-nc/4.0/)`
- **핵심 제약**: `CC BY-NC 4.0`에 따라 비상업적 교육·연구·시연 목적의 직접 다운로드, 팀 내부 공유, TDM·단독 DB 구축 및 비상업 API 추론 처리가 가능합니다(출처·저자·DOI 표기 필수). 영리·상용 서비스 이용 시에는 저작권자/출판사 사전 허가가 필요합니다.

### 4.4 KHNA 욕창 예방·관리 가이드라인
- **문헌명**: 병원간호사회 욕창간호 실무지침 갱신그룹. 근거기반 임상간호실무지침 「욕창간호 실무지침: 예방과 관리」 (*Prevention and Management of Pressure Ulcer*, 2017년 12월 개정판, `khna_guide_ebp10.pdf`).
- **공식 출처**: https://khna.or.kr/home/data/khna_guide_ebp10.pdf
- **원문 내 저작권 실측**: 원문 PDF(`p.1–4`, `p.273–276`)에 오픈 라이선스 표기 없음(일반 저작권 보호 추정 · **`확인 필요`**). 부록 일부 평가도구(`p.275` CRIES 등)에 *"본 도구를 사용하고자 하는 경우 저자의 동의를 받으십시오"*라는 제3자 저작권 고지 포함.
- **핵심 제약**: 무료 공개 PDF이나 재배포·TDM·DB 구축·AI API 처리 권한이 명시되지 않아 **`확인 필요`**로 분류합니다. 팀 내부 원문 공유 및 통합 DB 공유 모두 권한 확인 전까지 보류하며, 정식 배포·상용화 전 병원간호사회(및 부록 제3자 도구 저자) 사전 허가가 필요합니다.

---

## 5. 실무 운영 권고

1. **현재 비상업 시연 단계**:
   - Git 저장소에는 원문 PDF/XML 및 Chroma DB를 절대 커밋하지 않습니다.
   - `ESPEN 2022`·`KHNA`가 포함된 통합 Chroma DB는 **`공유 권한 확인 대기`**로 유지하고 외부 배포를 금지합니다.
   - API 호출 시 No-Training 조건을 기본 확인하고, 필요 시 ZDR 적용 여부를 별도 검토합니다.
2. **정식 서비스·외부 공개 전환 전 필수 게이트**:
   - `ESPEN 2022`(Elsevier)·`KHNA`(병원간호사회)의 TDM·DB 저장·AI 활용 서면 허가 확보 또는 오픈 라이선스 대체 문헌 교체.
   - `KJG 2019`·`GLIM 2025`의 `NC` 조건 해소를 위한 상업적 이용 허가 확보.
