# NutriSight Research — 문서 허브

> 마지막 정리: **2026-11-28 KST** · 기준 `HJ-GJ/NutriSight` (`exp/rag-v0-5-3-advanced-retrieval`)

RAG(T2) 관련 모든 현재 상태, 패치노트, 로드맵, 실험 보고서 및 아카이브는 **[`docs/research/rag/`](rag/README.md)** 버전별 문서 허브로 일원화되었습니다.

| 읽는 순서 | 문서 | 사용하는 때 |
| --- | --- | --- |
| 1 | [RAG 문서 허브 (`rag/README.md`)](rag/README.md) | **RAG 전체 구조, 아카이브 매핑, 문서 관리 7대 규칙** |
| 2 | [RAG 현재 상태 (`rag/CURRENT.md`)](rag/CURRENT.md) | **최신 기준 SHA, v0.5.3 실측 결과, 누적 API 비용, 미해결 항목** |
| 3 | [RAG 패치노트 (`rag/CHANGELOG.md`)](rag/CHANGELOG.md) | `v0.2` ~ `v0.5.3` 버전별 변경 및 검증 이력 |
| 4 | [RAG 로드맵 (`rag/ROADMAP.md`)](rag/ROADMAP.md) | EXP-08 블라인드 평가 게이트 및 v0.5.4 실제 모듈 구현 계획 |
| 5 | [백엔드 시연 1페이지 설치 가이드 (`rag/handoff/RAG_SETUP_GUIDE.md`)](rag/handoff/RAG_SETUP_GUIDE.md) | 팀 백엔드 로컬 RAG 세팅, 원문 검증, Chroma 패키지 로딩, 비상 복구 |
| 6 | [T5 Agent 인계서 (`rag/handoff/rag-agent-handoff.md`)](rag/handoff/rag-agent-handoff.md) | 함수 계약, 인용, 예외, 모델 선택과 안전 경계 |
| 7 | [원문 출처 목록 (`rag-sources/README.md`)](rag-sources/README.md) | 출처 URL·원문 파일 로컬 배치; 재배포 파일은 미포함 |

## 과거 기록 참조
- v0.2 독립 성능평가: [RAG_EVALUATION_2026-11-28.md](rag/archive/v0.2/RAG_EVALUATION_2026-11-28.md)
- v0.2 초기 구현 기록: [rag-implementation-notes.md](rag/archive/v0.2/rag-implementation-notes.md)
- 구 마스터 보고서 포인터: [RAG_PROGRESS_MASTER.md](RAG_PROGRESS_MASTER.md)

## 단계별 보고 운영 규칙

1. **구현 보고:** 어떤 기능·코드·테스트를 변경했는가(커밋 SHA와 변경 파일).
2. **검증 보고:** 어떤 코퍼스·질의·모델·기준으로 실제 측정했는가(성공/실패, 증거).
3. **문제 보고:** 재현 가능한 실패·원인 **가설**·영향·우선순위·담당.
4. **다음 단계 계획:** 의존 관계·완료 기준·승인 필요 사항·롤백 방안.
5. **승인 기록:** 형주·팀 검토 후 결정된 내용만 확정으로 표시.

**기본 원칙:** 새 원문 PDF/XML, API 키, 로컬 Chroma DB, 실제 환자 개인정보를 커밋하지 않습니다. 팀 원본 `develop` 및 `main`은 리뷰·승인 없이 수정하거나 병합하지 않습니다.

관련 팀 이슈: [#14 RAG 협의](https://github.com/AI-SMTP/NutriSight/issues/14) · [#6 T5 에이전트](https://github.com/AI-SMTP/NutriSight/issues/6)
