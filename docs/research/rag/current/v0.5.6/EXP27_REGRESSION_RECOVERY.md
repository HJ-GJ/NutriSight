# EXP-27 — Regression Recovery (`CAL-06`, `CM-15`) & Failure Analysis [P0]

> **실험일**: 2026-11-30 KST  
> **브랜치**: `exp/rag-v0-5-6-local-context-retrieval`  
> **구현**: [`query_normalization_v056.py`](../../../../../backend/scripts/v056/query_normalization_v056.py) (`v0.5.6-scoped-c`)  
> **상태**: **`PASS`** (`CAL-06` & `NS09-A` 회귀 모두 복구 · 하드코딩 0건) · **추가 비용**: `$0.000000`

> [!NOTE]
> **개발셋 편향 경계**: `evaluation-questions.json` 27문항은 원인 진단·개선 개발 겸용 데이터셋이므로 본 절의 회귀 복구 수치는 **개발셋 내 개선 실측**으로만 보고하며, 외부 일반화 입증으로 과대 해석하지 않는다.

---

## 1. 회귀 2건의 정밀 원인 진단 및 일반화 수정

### 1.1 `CM-15` 스코핑 정제 (`NS09-A` 회귀 완전 복구)
- **원인**: v0.5.5 `CM-15`가 `"영양평가"`/`"영양목표"` 패턴에 고빈도 영문 선별 토큰(`screening comprehensive individualized intervention`)을 함께 주입해 `ESPEN p.6#c3` 등 일반 선별 청크가 `NS09-A`*(만성콩팥병 영양평가/목표)*의 `BM25` Top-3를 밀어냄.
- **일반화 수정**: `query_normalization_v056.py`에서 `CM-15a`*(선별 전용: `영양선별/영양위험선별 → screening, malnutrition, nutritional`)*와 `CM-15b`*(평가·목표: `영양평가/종합평가/영양목표/영양사정 → assessment, nutritional`, 잡음 4토큰 제거)*로 분리.
- **실측 복구**:
  - `BM25 단독`: `v0.5.5 C` **`False`** → `v0.5.6 C` **`True`** (`khna::p.83`, `kjg::p.5`, `kjg::p.3#c2`)
  - `BGE PC Hybrid`: `v0.5.5 P4a` **`False (Cand@10=True)`** → **`v0.5.6 surf & cross 모두 Exact@3 = True`**

### 1.2 `CAL-06` 영→한 크로스링구얼 회복 (양 모델 Top-3 복구)
- **원인**: 영문 욕창 질의 `"pressure injury prevention nutrition assessment high protein oral nutritional supplement multidisciplinary team"`에서 v0.5.5는 복수형 `"oral nutritional supplements"`만 인식(`CM-22` 미발동)하고 `"nutrition assessment"`, `"multidisciplinary team"` 영→한 매핑이 없었으며, Dense에는 확장어가 전달되지 않아 국문 핵심 근거(`khna::p.83`)가 Dense Top-10 밖으로 밀림.
- **일반화 수정**: `CM-22` 단수형(`oral nutritional supplement`)·`CM-20`(`욕창예방`)·`CM-24`(`nutrition/nutritional assessment → 영양사정, 영양평가, 영양상태`)·`CM-25`(`multidisciplinary team/nutrition support → 다학제, 영양지원, 영양관리팀`) 추가(특정 문항 하드코딩 없음).
- **실측 복구**:
  - `v0.5.5 BGE P4a (v2.2)`: **`Exact@3 = False, Cand@10 = False`**
  - `v0.5.6 BGE PC (surf)`: `Exact@3 = False`, **`Exact@5 = True, Cand@10 = True`**
  - **`v0.5.6 BGE PC (cross)` & `Arctic PC (cross)`**: **양 모델 모두 `Exact@3 = True`** (`khna::p.83#c1` Top-1, `khna::p.17#c1` Top-2)

---

## 2. 기존 Top-3 실패 10건 (`v0.5.5 BGE-M3 P4a`) 문항별 전수 추적

| # | Query ID | 카테고리 | v0.5.5 P4a 유형 | v0.5.6 `D_surf` (E3/E5/C10) | v0.5.6 `D_cross` (E3/E5/C10) | v0.5.6 상태 판정 | 핵심 원인 분석 |
| :-: | --- | --- | :---: | :---: | :---: | --- | --- |
| 1 | `CAL-01` | `ko_to_en` | `CandMiss` | `F / F / F` | `F / F / F` | 미복구 (`Sep P3_decomp C10=T`) | ESPEN 다중 권고/수분 수치(`30 ml/kg`) 국영 어휘 희소 |
| 2 | `CAL-03` | `ko_to_en` | `CandMiss` | `F / F / F` | `F / F / F` | 미복구 (`CandMiss`) | ESPEN 다수 유사 페이지 경합으로 `Cand@10` 미달 |
| 3 | **`CAL-06`** | `en_to_ko` | `CandMiss` | `F / T / T` | **`T / T / T`** | **Top-3 완전 복구** | `CM-20/22/24/25` 일반화 영→한 보완 + Dense 확장 |
| 4 | `HOLD-02` | `ko_to_en` | `CandMiss` | `F / F / F` | `F / F / F` | 미복구 (`CandMiss`) | ESPEN `p.20/23` 인접 절 경합 |
| 5 | **`HOLD-03`** | `ko_ko_particle` | `RankMiss` | **`T / T / T`** | **`T / T / T`** | **Top-3 완전 복구** | Parent-Child(`p.1#c6`, `p.3#c4`) 정밀 매칭으로 순위 상승 |
| 6 | `HOLD-04` | `ko_ko_compound` | `RankMiss` | `F / T / T` | `F / T / T` | **Top-5 & C10 유지 (`RankMiss`)** | `khna` 다수 욕창 페이지 간 Top-3 경합 |
| 7 | `IND-01` | `independent` | `CandMiss` | `F / F / F` | `F / F / F` | 미복구 (`Sep P3_decomp C10=T`) | 복합 조건 2문헌(KJG+KHNA) 동시 충족 난이도 |
| 8 | **`NS03-A`** | `independent` | `CandMiss` | `F / F / F` | **`F / T / T`** | **Top-5 & C10 복구** | `glim::xml:s19`+`kjg::p.1/3` Top-5 집결 (`cross`) |
| 9 | **`NS03-B`** | `independent` | `CandMiss` | `F / F / F` | **`F / T / T`** | **Top-5 & C10 복구** | `kjg p.3` 복합 스팬 Top-5 집결 (`cross`) |
| 10 | `NS07-A` | `independent` | `RankMiss` | `F / F / T` | `F / F / T` | `C10` 유지 (`Sep P3_decomp E3=T`) | `K=20 + Decomp` 시 `espen::p.10#c7` 유입으로 Top-3 회복 |

- **요약**: v0.5.5 실패 10건 중 `D_cross`는 **Top-3 완전 복구 2건(`CAL-06`, `HOLD-03`)**, **후보 누락 해소 +2건(`NS03-A`, `NS03-B`는 Top-5·C10 동시 회복)**, **`HOLD-04` Top-5 유지(관측 `E5=True`)**로 전체 **`Exact@5`가 `17→22/27 (+5건)`**, **`Cand@10`이 `20→23/27` (`CandMiss 7→4`)**으로 개선되었다. 반면 `D_cross`에서 기존 성공 문항 중 **`CAL-04` 1건**이 `Exact@3`에서 Top-5로 내려가 순 변화는 `17→18/27 (+1)`이며(`NS09-A`도 `v0.5.5 P4a` 유지를 넘어 `PC`에서도 보호됨), 잔여 미해결 9건은 **후보 누락 4건(`CAL-01`, `CAL-03`, `HOLD-02`, `IND-01`) + 순위 4~10위 5건(`CAL-04`, `HOLD-04`, `NS03-A`, `NS03-B`, `NS07-A`)**으로 구조화되었다.
