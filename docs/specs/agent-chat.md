# 환자별 에이전트 대화

> 환자별 대화 스레드 API, 대화 SSE, 환자 ID를 묶은 도구, 대화 체크포인터, LLM 없이 도는 가짜 채팅 모델(`AGENT=fake`)과 실제 모델 경로(`AGENT=real`), 실제 모델의 기술 위험 두 가지를 확인하는 스크립트 (팀 제안안 기준).

이 문서의 설계는 모두 팀 제안안이다. 팀 회의 확정 전이므로 "제안"으로 읽는다. 처방 확정은 의사가 화면에서 하는 업무 동작이며 이 문서의 제안 표기와 무관하다.

## 개요

의사가 환자별 스레드에서 질문하면 SSE로 답을 받고, 대화로 추천 카드를 고친다. 기본 설정(`AGENT=fake`)에서는 API 키 없이 끝까지 동작한다. `fake`와 `real`의 차이는 채팅 모델 하나다. 그래프(`create_agent`)·도구·체크포인터·SSE·실패 복구는 같다.

- 스레드 API 3개와 질문 라우트 1개(`GET`·`POST /api/patients/{id}/threads`, `GET`·`POST /api/threads/{id}/messages`)가 `docs/system-architecture.md` 9절의 대화 API다.
- 질문 하나가 한 턴이다. 턴은 앱이 소유한 태스크로 끝까지 실행하며, 클라이언트 연결과 무관하게 기록이 남는다.
- 에이전트는 처방 확정 도구를 갖지 않는다. 카드 초안까지만 만든다.
- 추천 카드 생성기의 실제 에이전트 전환, 화면 ③의 대화 UI, `agent_preview/` 정리는 이 문서 범위 밖이다.

이름·상태 값은 `docs/data-model.md`를 정본으로 따른다.

## 구조 / 스키마

### 파일 구성

```
backend/app/
  config.py                      AGENT 설정 묶음
  wiring.py                      AGENT_MODELS 등록부, Components.agent_model
  main.py                        체크포인터 수명(lifespan), ChatDeps, threads 라우터
  api/threads.py                 라우터 4개와 SSE 응답
  api/schemas.py                 ThreadOut, ThreadMessagesOut, MessageOut, MessageCreate
  api/errors.py                  ThreadNotFoundError → 404, ThreadBusyError → 409(thread_busy)
  storage/threads.py             chat_threads SQL
  services/threads.py            스레드 생성·목록·조회·첫 제목
  services/chat.py               BusyThreads, TurnChannel, SqliteChatCards, CheckpointerSlot,
                                 ChatDeps, start_turn, run_turn
  services/recommendations.py    edit_by_chat (기존 save_items 사용)
  services/item_rules.py         merge_chat_edit (대화 병합 규칙)
  services/ports.py              StaleRecommendationError, DoctorItemRemovedError
  recommender/agent/
    events.py                    ChatEvent, ErrorCode, 고정 오류 문장
    card_schema.py               DraftItem, EvidenceIn, CardOutput, DRAFT_ITEMS_MAX
    tools.py                     ChatCards(Protocol), PatientScope, SeenCard, build_patient_tools
    graph.py                     SYSTEM_PROMPT, CARD_SYSTEM_PROMPT, build_chat_agent, build_card_agent,
                                 ModelErrorBoundary, RECURSION_LIMIT
    history.py                   repair_dangling_calls, visible_messages
    stream.py                    astream 결과 → ChatEvent
    fake_model.py                FakeChatModel
    memory_cards.py              InMemoryChatCards (확인 스크립트·테스트용 메모리 구현)
backend/scripts/check_agent_risks.py   실제 모델 기술 위험 확인
backend/scripts/agent_risk_judge.py    확인 스크립트의 판정 순수 함수
backend/tests/agent/                   도구·그래프·스트림·복구·요청 본문 고정
```

의존성(`backend/pyproject.toml`, 버전 고정): `langchain==1.5.2`, `langchain-anthropic==1.7.13`, `langgraph==1.2.24`, `langgraph-checkpoint-sqlite==3.1.3`.

계층: `recommender/agent/`는 포트(`PatientDataPort`, `GuidelineSearch`)와 이 패키지가 정의하는 `ChatCards`, 도메인 타입만 쓰고 DB·FastAPI를 import하지 않는다. `services/chat.py`가 런타임·저장소와 그래프를 잇고, 라우터는 서비스만 부른다. 예외: `GET /api/threads/{id}/messages`는 라우터가 `ChatDeps`의 체크포인터와 `recommender/agent/history`의 순수 함수(`checkpoint_messages`, `visible_messages`)를 직접 쓴다(DB는 쓰지 않음). 서비스 함수로 옮기는 것은 후속 과제로 제안한다.

### 스레드와 메시지 저장

- `chat_threads`의 ID·제목·시각 규칙은 `docs/data-model.md` 6절을 따른다. 쓰기는 쓰기 실행기에서 하고 이벤트는 발행하지 않는다.
- 메시지는 `app.db`에 두지 않고 체크포인터(`var/checkpoints.db`)에만 둔다. 체크포인터의 `thread_id`가 `chat_threads.thread_id`와 같다. 스레드 존재와 환자 소속의 기준은 `chat_threads`이고, 체크포인트가 없으면 빈 대화다.
- `GET .../messages`의 `MessageOut`은 체크포인트 순서대로 `HumanMessage`(`user`)와 본문이 비어 있지 않은 `AIMessage`(`assistant`)만 낸다. thinking·도구 호출·도구 결과는 내지 않는다.

### HTTP API

| 메서드 · 경로 | 성공 | 오류 |
| --- | --- | --- |
| `GET /api/patients/{patient_id}/threads` | 200 `ThreadOut[]` (`created_at` 내림차순, 같으면 ID 내림차순) | 환자 없음 404 |
| `POST /api/patients/{patient_id}/threads` (본문 없음) | 201 `ThreadOut` | 환자 없음 404 |
| `GET /api/threads/{thread_id}/messages` | 200 `ThreadMessagesOut` | 스레드 없음 404 |
| `POST /api/threads/{thread_id}/messages` 본문 `{"text": "..."}` | 200 `text/event-stream` | 본문 위반 422, 스레드 없음 404, 실행 중 409, 종료 중 503 |

- `ThreadOut`: `thread_id`, `patient_id`, `created_at`, `title`(null 가능). `ThreadMessagesOut`: `thread_id`, `patient_id`, `running`, `messages: MessageOut[]`.
- `text`는 앞뒤 공백을 뗀 뒤 1~2,000자다. 모르는 필드는 422다.
- **응답 코드**: 422(본문 위반) → 404(스레드 없음) → 409(실행 예약 실패, `detail = "thread_busy"`) → 503(종료 중, `detail = "shutting_down"`) 순서로 스트림을 열기 전에 판정해 HTTP 상태로 알린다. 스트림이 열린 뒤의 실패는 `error` 이벤트다. **503은 이 라우트에서만** 쓴다. 사진·전량 기록·추천 생성 라우트도 종료 중 `RuntimeClosedError`를 올리지만 그 응답(현재 500)은 바꾸지 않았다.
- `POST .../messages`는 OpenAPI에 경로와 요청 본문을 넣고 응답은 `text/event-stream`으로만 표시한다. 이벤트 타입은 화면이 손으로 둔다(시스템 SSE와 같은 방식).
- 스레드 삭제·이름 변경 API는 없다.

### 설정

| 설정(환경 변수) | 기본값 | 뜻 |
| --- | --- | --- |
| `AGENT` | `fake` | `AGENT_MODELS` 이름(`fake`, `real`) |
| `AGENT_MODEL` | `claude-opus-5-5` | `real`의 모델 ID |
| `AGENT_EFFORT` | `medium` | `low`·`medium`·`high` |
| `AGENT_MAX_TOKENS` | `8000` (1 이상) | 응답 한 번의 상한(thinking 포함) |
| `AGENT_TURN_TIMEOUT_S` | `120` (0 초과) | 대화 한 턴의 시간 제한 |
| `FAKE_AGENT_TOKEN_DELAY_S` | `0.02` (0 이상) | 가짜 모델 조각 간격 |

`real`은 `ANTHROPIC_API_KEY`가 없거나 비면 앱 생성 때 `ConfigError`다. `thinking`은 직접 지정하지 않는다(adaptive thinking은 라이브러리가 넣고, 끄거나 예산을 주면 API가 400). 상세는 `docs/specs/backend-contracts.md`.

## 동작

### 도구

`build_patient_tools(scope: PatientScope)`는 요청마다 새 `PatientScope`(환자 ID·스레드 ID·시연일·포트·`ChatCards`)를 클로저로 잡은 도구 세 개를 고정 순서로 만든다. 도구 이름·설명·인자 스키마·순서는 모듈 상수(`_TOOL_SPECS`)에서만 오며 환자·날짜·카드에 따라 달라지지 않는다. 환자 ID와 카드 시각은 도구 인자가 아니어서, 모델이 `patient_id`를 넣어도 스키마에 없는 인자는 버려진다.

| 도구 | 인자 | 동작 |
| --- | --- | --- |
| `get_intake_summary` | `days` 1~14 | 기간 요약(일별 환산율·기록 끼니 수, 경고, 자주 남긴 메뉴)과 현재 카드(상태·항목·주의 문구) 또는 `null` |
| `search_guidelines` | `query` 1~200자 | `safe_search_guidelines`로 최대 3건. 문서 ID·절·본문 앞 800자·링크, `requires_clinical_review`, `abstain_reason` |
| `draft_prescription` | `items` 1~100개(`DraftItem[]`) | `edit_by_chat`으로 카드의 새 항목 전체를 저장 |

- `DraftItem`: `item_id`, `type`(처방 유형 7종), `title`, `detail`, `duration_days`, `review_date`, `evidence: EvidenceIn[]`(`doc_id`, `section`). `added_by`는 받지 않는다. 길이·범위 제약은 필드가 아니라 저장 전 `validate_items`가 검사한다.
- 바뀌는 값(현재 카드 등)은 system 프롬프트가 아니라 도구 결과로 준다. 그래야 접두부가 고정된다.
- `ChatCards`(Protocol)는 환자·스레드가 묶인 채 만들어진다. `current()`와 `save(recommendation_id, edits, expected_updated_at: datetime)`을 가진다. 앱 구현 `SqliteChatCards`는 `current()`를 읽기 연결에서, `save()`를 `run_shielded` + `writer.run_write`로 `edit_by_chat`에 보낸다. 호출 코루틴이 취소돼도 시작된 쓰기는 커밋과 `recommendation.updated` 발행까지 끝난다. 확인 스크립트와 도구 단위 테스트는 메모리 구현 `InMemoryChatCards`를 쓴다.
- 대화 병합 규칙과 낙관적 잠금은 `docs/specs/patient-recommendation-api.md`의 "대화 병합 규칙"과 `docs/data-model.md` 6절을 따른다. `PatientDataPort.update_recommendation`은 쓰지 않는다.

**`draft_prescription` 규칙**

1. 이 턴의 `get_intake_summary`가 마지막으로 본 카드의 ID와 `updated_at`을 서버가 `SeenCard`에 기억한다. 모델이 시각을 인자로 옮기지 않는다. 기억이 없으면 실패(`card_not_read`).
2. 모델은 한 응답에서 함께 부른 도구들의 결과를 서로 보지 못한다. 그래서 카드를 기억한 그래프 단계와 **같은 단계**의 수정은 "아직 읽지 않음"(`card_not_read`)으로 거절한다. 같은 단계에 서로 다른 카드 버전이 들어오면 기억을 모두 버리고 다음 단계에 다시 조회하게 한다.
3. 본 카드가 없거나 `active`가 아니면 실패(`no_editable_card`). 새 카드를 만들지 않는다.
4. 본 카드의 항목이 100개를 넘으면 전체를 다시 보낼 수 없으므로 저장 없이 실패(`too_many_items`). 인자가 100개를 넘으면 인자 검증 실패다.
5. 저장이 성공하면 기억을 새 값으로 바꿔 같은 턴에서 다시 고칠 수 있다.

**도구 실패 사유**: 예상한 실패는 예외 대신 `{"ok": false, "reason", "message"}` 결과로 모델에 돌려준다. 카드와 이벤트는 바뀌지 않는다.

| `reason` | 원인 | 화면 요약(`tool_end.summary`) |
| --- | --- | --- |
| `card_not_read` | 이 단계 전에 카드를 읽지 않음 | 현재 카드를 먼저 조회해야 합니다 |
| `no_editable_card` | 카드 없음·`active` 아님·다른 환자의 카드(`RecommendationNotFoundError`·`NotEditableError`) | 고칠 수 있는 추천 카드가 없습니다 |
| `too_many_items` | 본 카드 항목 100개 초과 | 카드 항목이 많아 대화로 고칠 수 없습니다 |
| `card_changed` | `StaleRecommendationError`. 기억을 지워 다시 조회하게 함 | 카드가 그사이 바뀌어 저장하지 않았습니다 |
| `doctor_item_removed` | `DoctorItemRemovedError`. 빠진 ID(`removed_item_ids`)를 결과에 담음 | 의사가 추가한 항목은 대화로 지울 수 없습니다 |
| `invalid_items` | 항목 값 규칙 위반(`ValueError`) | 항목 값이 규칙에 맞지 않아 저장하지 않았습니다 |
| `internal_error` | 그 밖의 예외. 도구 경계에서 잡아 ERROR 로그(도구 이름·스레드 ID·예외 종류만)를 남긴다 | 도구 실행 중 오류가 났습니다 |

`asyncio.CancelledError`는 잡지 않는다. 도구 인자가 스키마에 맞지 않으면 예외 없이 `status="error"`인 `ToolMessage`가 되며, 이때 `artifact`가 없어 `tool_end`는 `ok=false`, `summary="도구 입력이 올바르지 않습니다"`다. `search_guidelines`의 `query`가 200자를 넘으면 이 경우에 해당하고 서버가 질의를 자르지 않는다. `artifact`(`summary`·`ok`·저장 성공 때 `recommendation_id`)는 체크포인트에 남고 API 요청에는 들어가지 않는다.

### 그래프와 프롬프트

- `build_chat_agent(model, tools, checkpointer)`는 `create_agent(model, tools, system_prompt=SYSTEM_PROMPT, checkpointer=..., middleware=[ModelErrorBoundary()])`에 `recursion_limit = 20`(모델·도구 단계 합계)을 붙인다. 넘으면 `GraphRecursionError`이고 `error`(`tool_limit`)다. `response_format`은 주지 않는다.
- `SYSTEM_PROMPT`는 환자·날짜·카드를 넣지 않는 상수다. 역할(요양병원 의사의 처방 검토 보조), 한국어 답변, 환자 정보는 도구로만 확인, 근거가 없거나 `requires_clinical_review`면 단정하지 않기, 카드를 고치기 전에 조회하고 조회와 수정을 한 응답에서 함께 부르지 않기, 초안까지만 만들고 확정은 의사가 화면에서 한다는 내용을 담는다.
- **카드 구조화 출력 그래프** `build_card_agent(model, scope)`: `create_agent(..., response_format=ProviderStrategy(CardOutput))`, 체크포인터 없음, 프롬프트는 `CARD_SYSTEM_PROMPT`다. 도구는 읽기 도구(`get_intake_summary`·`search_guidelines`, `build_read_tools`)만 붙인다. `draft_prescription`은 기존 카드를 고치게 되므로 받지 않는다. `CardOutput`은 `items: DraftItem[]`, `cautions: str[]`이고 `to_generated_card()`가 `added_by = agent`인 `GeneratedCard`로 바꾼다. 앱의 `RECOMMENDATION_GENERATORS`에는 **등록하지 않으며** 테스트와 확인 스크립트만 쓴다.
- `ProviderStrategy`를 명시하는 이유: 5.5 계열 모델(Opus 5.5·Sonnet 5.5)은 `tool_choice` `any`/`tool`을 400으로 거부한다. `ToolStrategy`는 `any`를 보내고, `ProviderStrategy`는 `tool_choice` 없이 `output_config.format`을 보낸다. 자동 선택은 모델 프로필에 기대므로 명시한다. 모델이 스키마에 맞지 않는 본문을 내면 `ModelCallError`(원인 `StructuredOutputValidationError`)가 된다.
- **모델 호출 오류 경계** `ModelErrorBoundary.awrap_model_call`은 `handler(request)`의 `Exception`을 `ModelCallError`(예외 종류 이름만 담음, `raise ... from err`)로 감싸 다시 던진다. `CancelledError`는 잡지 않고 요청·응답은 바꾸지 않으므로 접두부에 영향이 없다. 이로써 모델 호출 실패(`model_error`)와 그래프·체크포인터 실패(`internal_error`)를 가른다.
- LangSmith 추적: 턴 실행과 확인 스크립트는 그래프 실행을 `langsmith.tracing_context(enabled=False)`로 감싸 환경 변수와 무관하게 대화가 외부 추적 서비스로 나가지 않게 한다.

### 가짜 채팅 모델

`FakeChatModel(BaseChatModel)`은 상태가 없다. 마지막 `HumanMessage`의 문구와 그 뒤 도구 결과만으로 다음 응답을 정한다. 한 응답에서 도구를 하나만 부른다. 답변은 어절 단위 조각으로 내고 조각 사이에 `FAKE_AGENT_TOKEN_DELAY_S`만큼 쉰다(테스트 0). 모든 답변 앞에 "[모의 응답]"이 붙는다.

| 질문 | 동작 |
| --- | --- |
| `수정` 또는 `추가`를 포함 (근거 분기보다 먼저) | `get_intake_summary(7)` → 항목 수 표에 따라 `draft_prescription` 호출 또는 바로 답변 → 결과(`ok`, 실패 `reason`)에 맞는 고정 문장. 카드가 없거나 `active`가 아니면 도구를 부르지 않고 그 사실을 답한다 |
| `근거` 또는 `가이드라인`을 포함 | `search_guidelines(질문 앞 200자)` → 문서 ID·절을 나열하는 고정 문장. `found`가 아니면 보류 문장. 질문이 200자를 넘으면 "질문 앞 200자로 검색했습니다"를 덧붙인다 |
| 그 밖 | `get_intake_summary(7)` → 경고 수준과 기록 일수를 넣은 고정 문장 |

수정 요청의 항목 수(`active` 카드, 추가 항목은 `item_id = "chat_followup"`, `monitoring_review`):

| 기존 항목 수 | `chat_followup`이 이미 있음 | 동작 |
| --- | --- | --- |
| 0~99 | 아니오 | 기존 + 1개로 `draft_prescription` 호출(끝에 추가) |
| 1~100 | 예 | 기존과 같은 수로 호출(그 항목의 설명만 갱신) |
| 100 | 아니오 | 도구를 부르지 않고 항목 수 초과를 답함 |
| 101 이상 | 무관 | 도구를 부르지 않고 항목 수 초과를 답함 |

### 대화 한 턴

**예약과 실행** (`services/chat.py`)

1. 라우터(`async def`)가 스레드를 읽고 `start_turn`을 부른다. `BusyThreads.reserve(thread_id)`는 이벤트 루프 스레드에서 `await` 없이 확인·등록하므로 같은 스레드의 두 요청 중 하나만 성공한다. 이미 있으면 `ThreadBusyError`(409).
2. `runtime.tasks.spawn(run_turn(...))`으로 앱 소유 태스크를 만든다. 만들지 못하면(`RuntimeClosedError`) 예약을 풀고 503이다.
3. `run_turn`은 순서대로 제목 저장 → 시연일(`seed_meta.demo_date`) 읽기 → 도구·그래프 생성 → `repair_dangling_calls` → `astream`을 실행하고 전체를 `asyncio.timeout(AGENT_TURN_TIMEOUT_S)`로 감싼다. 정상 종료는 `done`, 실패는 코드별 고정 문장의 `error` 하나다. 마지막에 예약 해제와 종료 표식(`None`)을 보장한다.
4. **시작 전 취소**: 태스크가 첫 단계 전에 취소되면 `run_turn` 본문이 돌지 않는다. 그래서 `start_turn`이 태스크의 **완료 콜백**으로도 예약 해제와 종료 표식 넣기를 걸어 둔다(둘 다 여러 번 불러도 안전). 예약이 영영 남는 일이 없다.
5. 응답은 `sse-starlette`의 `EventSourceResponse`(15초 주석 ping, `id` 없음, 한글을 이스케이프하지 않는 JSON)다.

**이벤트** (`stream_mode=["messages", "updates"]`, `stream.py`)

| 이벤트 | 데이터 | 원천 |
| --- | --- | --- |
| `token` | `{"text"}` | `model` 노드 `AIMessage`(조각 포함)의 `text`가 비어 있지 않을 때. thinking·빈 조각·도구 입력 조각은 걸러진다 |
| `tool_start` | `{"tool", "call_id"}` | `updates`: `model` 노드 `AIMessage.tool_calls` 각각 |
| `tool_end` | `{"tool", "call_id", "ok", "summary"}` | `updates`: `tools` 노드 `ToolMessage` |
| `card_updated` | `{"recommendation_id"}` | 같은 `ToolMessage`의 `artifact.recommendation_id`(저장이 성공했을 때) |
| `done` | `{"thread_id"}` | 스트림 정상 종료 |
| `error` | `{"code", "message"}` | 실패 |

- `ok`는 `status == "success"`이고 `artifact["ok"]`가 참일 때다. 도구 결과는 `artifact`만 읽고 결과 본문은 읽지 않는다. 쓸 수 있는 `artifact`가 없으면 `ok=false`와 고정 요약이다. thinking 조각은 보내지 않는다.
- **순서**: `tool_end`는 같은 `call_id`의 `tool_start` 뒤, `card_updated`는 그 `tool_end` 바로 뒤, `done`·`error`는 마지막에 정확히 하나다. `error` 뒤에 `done`은 없다. 앱 종료와 큐 넘침으로 분리된 턴만 종료 이벤트 없이 닫힌다.
- **`token` 덩어리 규칙**: 도구 호출 앞의 text도 `token`으로 낸다. `tool_start`가 답변 덩어리의 경계이며, 덩어리 하나가 이번 턴 `model` 노드 `AIMessage` 하나의 text이자 대화 기록의 답변 하나다. 화면은 `tool_start`가 오면 이전 덩어리를 닫고 그 뒤 `token`을 **새 말풍선**으로 그린다. 그래야 스트림으로 본 모양과 `GET .../messages`로 다시 읽은 모양이 같다.
- 가짜 모델은 도구를 부르는 응답에 text가 없지만, 실제 모델은 도구 앞에 text를 낼 수 있다.

**오류 코드** (`events.py`, `run_turn`의 `_classify`)

| `code` | 분류 규칙 | 고정 문장 |
| --- | --- | --- |
| `timeout` | 턴 시간 제한이 지났으면 예외 종류와 무관하게 | 응답 시간이 초과되었습니다. 다시 질문해 주세요. |
| `model_error` | `ModelCallError`(모델 호출 경계에서만) | 모델 호출 중 오류가 발생했습니다. 잠시 뒤 다시 질문해 주세요. |
| `tool_limit` | `GraphRecursionError` | 도구 호출 횟수 상한에 도달해 답변을 마치지 못했습니다. |
| `internal_error` | 그 밖의 모든 예외(체크포인터·그래프·스트림 변환·제목·시연일·그래프 생성·복구) | 서버 내부 오류로 답변을 마치지 못했습니다. |

`message`는 코드별 고정 문장이며 예외 문자열·키·요청 본문을 넣지 않는다. 서버 로그에는 `code`, 예외 종류, 스레드 ID만 남긴다(질문·환자 본문은 남기지 않는다). 취소(`CancelledError`)는 종료 이벤트와 복구 없이 다시 던진다.

**실패 뒤 복구** (`history.repair_dangling_calls`, `REPAIR_TIMEOUT_S`)

- 마지막 메시지가 `tool_calls`가 있는 `AIMessage`이거나 그 뒤에 `ToolMessage`만 이어졌고 결과가 없는 호출이 있으면, 호출 순서대로 `ToolMessage("중단되어 결과가 없습니다", status="error")`를 `aupdate_state(..., as_node="tools")`로 덧붙인다. 기존 메시지는 고치거나 지우지 않는다. 덧붙일 것이 없으면 읽은 체크포인트를 그대로 복제한다(`as_node="__copy__"`). 늦게 반영되는 취소된 턴의 쓰기가 최신이 되지 않도록 언제나 새 체크포인트를 하나 쓴다. 여러 번 불러도 결과가 같다.
- 매 턴 질문을 넣기 전에 부른다. 실패한 턴은 예약을 풀기 전에 **한 번 더** 시도한다. 상한은 `REPAIR_TIMEOUT_S`(5초, 턴 시간 제한이 더 짧으면 그 값)이고, 턴 시간 제한 블록 밖에서 실행한다. 실패하거나 시간이 지나면 로그만 남기고 예약을 푼다(다음 턴이 다시 시도한다).
- **그래프를 만들기 전에 실패하면 복구를 생략한다**(제목 저장·시연일 읽기·도구 생성 실패 등). 복구가 쓸 그래프가 없기 때문이다. 이 경우 체크포인트는 바뀐 것이 없다.
- 판정은 확정된 체크포인트 값(`aget_tuple`의 `channel_values`)만 본다. 읽기 경로(메시지 조회)에서는 복구를 부르지 않는다.
- 시간 초과로 취소된 `draft_prescription`의 저장은 `run_shielded` 안에서 커밋될 수 있다. 그때 기록에는 중단으로 남지만 카드는 바뀌고 `recommendation.updated`는 시스템 스트림으로 나간다. 다음 턴의 요약 도구가 실제 카드를 읽으므로 대화가 사실과 다시 맞는다.

**메시지 조회와 `running`**: `GET .../messages`는 `running`(이 스레드에 예약이 있는가)을 **체크포인트보다 먼저** 읽는다. 턴은 체크포인트를 쓴 뒤 예약을 풀므로 `running=false`면 끝난 턴의 메시지가 모두 응답에 있다. 반대 순서면 체크포인트를 읽은 뒤 턴이 끝나 `running=false`인데 응답에 새 메시지가 없는 틈이 생긴다. 체크포인터가 열려 있지 않으면(lifespan 밖) `RuntimeError`로 500이다.

**체크포인터 수명과 종료 순서**: lifespan이 `ensure_storage` 뒤에 `AsyncSqliteSaver.from_conn_string(paths.checkpoints_db)`를 열고 `setup()`한 다음 `CheckpointerSlot`에 둔다(리셋이 남긴 체크포인트 정리가 먼저 끝나야 한다). `create_app`과 모듈 수준 `app`은 파일을 만들지 않는다. 정리 순서는 **런타임 종료**(실행 중 턴 취소·대기) → **체크포인터 닫기**(슬롯을 비운 뒤) → **잠금 해제**다. 체크포인터 전용 안쪽 `AsyncExitStack`을 잠금 해제와 런타임 종료 등록 사이에 진입시켜 LIFO 순서를 맞춘다. 런타임 종료가 실패해도 체크포인터는 닫히고 잠금은 놓는다. 체크포인터 열기가 실패해도 런타임은 닫힌다.

**앱 종료**: 종료가 시작되면 실행 태스크가 취소되고 `sse-starlette`도 열린 스트림을 닫는다. 이때는 `done`·`error`를 보장하지 않는다. 재시작 뒤 첫 질문에서 복구가 짝 없는 호출을 메운다.

### 느린 소비자와 연결 분리

턴 이벤트는 턴 전용 `TurnChannel`(`asyncio.Queue`)을 거친다. 실행 태스크가 넣고 SSE 생성기가 읽는다.

- **큐 상한**: 1,000개(`TURN_QUEUE_SIZE`). 넣기(`send`)는 막히지 않는다.
- **양보**: 실행 쪽은 `put`으로 넣는다. `put`은 `send` 뒤 분리되지 않았고 큐가 상한의 **절반(500) 이상** 차 있으면 이벤트 루프에 한 번 양보(`await asyncio.sleep(0)`)한다. 그래프 스트림은 한꺼번에 도착한 조각을 양보 없이 연달아 내므로, 반쯤 찼을 때 양보해야 느리지 않은 소비자가 따라잡아 상한에 걸리지 않는다. 느린 소비자는 그래도 넘친다.
- **넘침**: 큐가 가득 차 넣을 수 없으면(`send`·종료 표식 넣기 모두) 소비자를 **분리**한다. 남은 이벤트를 버리고 종료 표식을 넣어 소비자가 남은 이벤트 없이 바로 끝나게 하며, WARNING 로그(스레드 ID만)를 남긴다. 시스템 SSE 버스는 넘치면 남은 이벤트를 낸 뒤 예외로 끝나지만, 이 채널은 남은 이벤트를 버리고 조용히 끝난다. 대화 기록은 체크포인트에 남기 때문이다.
- **클라이언트 끊김**: 응답 생성기는 끝나거나 클라이언트가 끊겨 닫힐 때 자신의 `finally`에서 `detach()`를 부른다. 분리 뒤 이벤트는 큐에 쌓지 않고 버린다.
- **분리 뒤 실행·기록 유지**: 분리는 소비자 쪽만 끊는다. 실행 태스크는 앱 소유라 끝까지 돌고, 답은 체크포인트에 기록되며 카드 수정과 `recommendation.updated`도 그대로 일어난다. 시간 제한(`AGENT_TURN_TIMEOUT_S`)이 비용 상한이다.
- **화면의 처리**: 종료 이벤트(`done`·`error`) 없이 끝난 스트림은 연결 끊김으로 본다. 화면은 `GET .../messages`를 다시 읽고 `running`을 확인한다. `true`면 서버에서 실행이 계속되는 중이므로 잠시 뒤 다시 읽고, `false`면 기록이 끝난 상태다. 네트워크 단절도 클라이언트에게는 같은 모양이다. 놓친 이벤트를 다시 보내는 기능은 없다.
- **한계**: 응답 생성기가 **한 번도 시작되지 않고** 끊기면(`_turn_stream`의 `try` 진입 전) `detach`가 불리지 않는다. 그래도 예약은 태스크가 끝날 때 풀리고 큐는 1,000개 상한이라 메모리는 유한하다. 다만 아무도 읽지 않는 큐가 넘쳐 WARNING이 찍힐 수 있다.

### 접두부 보장 범위와 리셋 절차

**보장하는 것(G6)**: 같은 스레드의 모델 요청은 `system`·`tools`가 바이트 단위로 같고, 앞 요청의 `messages`가 뒤 요청의 접두부다. thinking 블록은 `thinking`·`signature`를 그대로 지닌다. 이 성질은 모의 전송 테스트(`tests/agent/test_payload_prefix.py`, 복구가 끼어든 경우 포함)로 고정한다. 근거가 되는 실험 사실은 다음과 같다. Opus 5.5의 thinking 블록은 앞의 `system`·`tools`·모든 메시지에 묶이고, 요청마다 에이전트와 도구를 새로 만들어도 `tools`가 같으면 스트리밍과 SQLite 체크포인터를 거친 서명이 다음 요청에 그대로 되돌아간다.

**보장 범위**: **같은 코드·같은 설정·같은 의존성으로 이어 가는 스레드에서만** 보장한다. 아래 중 하나가 바뀌면 기존 스레드에 저장된 thinking 서명이 새 요청의 `system`·`tools`와 맞지 않아 400이 날 수 있다. 그때는 기존 스레드를 이어 쓰지 않고 리셋해 새로 시작한다.

깨는 변경:

| 변경 | 위치 |
| --- | --- |
| `SYSTEM_PROMPT` | `recommender/agent/graph.py` |
| 도구 이름·설명·인자 스키마·순서 | `recommender/agent/tools.py`의 `_TOOL_SPECS`, 인자 모델(`IntakeSummaryArgs`·`SearchGuidelinesArgs`·`DraftPrescriptionArgs`) |
| `DraftItem`·`EvidenceIn`의 필드와 필드 설명(docstring 포함) | `recommender/agent/card_schema.py`. JSON 스키마에 실려 도구 정의로 나간다 |
| `AGENT_MODEL` | 설정. 스레드 도중 모델을 바꾸면 이전 thinking은 읽히지 않을 수 있다 |
| `langchain-core`·`langchain-anthropic`·`anthropic`·`pydantic` 버전 | 메시지·도구 스키마 직렬화에 관여한다 |
| `AGENT=fake` → `real` | `fake`로 만든 스레드를 `real`로 이어 쓰지 않는다 |

설정 중 `AGENT_EFFORT`·`AGENT_MAX_TOKENS`는 `system`·`tools`에 실리지 않지만, 바꾼 뒤에는 확인 스크립트 R2로 왕복을 다시 보는 것을 제안한다.

**카드 그래프는 접두부와 무관하다.** `build_card_agent`는 체크포인터가 없어 스레드를 이어 쓰지 않으므로 위 변경이 기존 스레드를 깨지 않는다. 다만 카드 그래프의 `CARD_SYSTEM_PROMPT`와 `PrescriptionType`의 docstring(`app/services/ports.py`)은 모델에 가는 출력 스키마(`CardOutput`의 JSON 스키마)에 실린다. 이 둘을 바꾸면 카드 생성 요청이 달라지므로 R1을 다시 확인한다. `PrescriptionType`은 `DraftItem.type`을 거쳐 대화 도구 스키마에도 들어가므로 그 docstring·값 변경은 대화 스레드에도 영향이 있다.

**리셋 절차**

1. 위 변경을 코드에 반영한다.
2. `backend/tests/agent/test_payload_prefix.py`의 `SYSTEM_TOOLS_SHA256` 지문 상수를 새 값으로 갱신한다. 지문은 첫 요청 본문의 `system`·`tools`를 JSON 직렬화한 바이트(`SHA-256(system + "\n" + tools)`)다. 값이 다르면 테스트가 "요청의 system·tools가 바뀌었다" 메시지로 실패하므로, 의도한 변경인지 확인한 뒤 갱신한다.
3. `cd backend && uv run pytest tests/agent/test_payload_prefix.py`를 실행해 접두부 고정이 통과하는지 본다.
4. `ANTHROPIC_API_KEY`가 있으면 확인 스크립트 R2(`uv run python -m scripts.check_agent_risks`)로 실제 모델의 서명 왕복을 확인한다.
5. 앱을 끈 상태에서 `cd backend && uv run python -m scripts.seed`로 저장소를 리셋한다. 리셋은 `app.db`를 시드로 다시 만들고 `checkpoints.db`(와 WAL·SHM)도 지운다(그래서 스레드 목록과 메시지가 함께 사라진다). 앱이 실행 중이면 `var/app.lock` 때문에 리셋이 거절된다. 시연일을 바꾸려면 `--demo-date YYYY-MM-DD`를 준다.
6. 앱을 다시 시작한다.

새 스레드를 만들어 쓰면 새 접두부로 시작하지만, 옛 스레드를 다시 열어 질문하면 400이 날 수 있으므로 리셋을 제안한다.

### 기술 위험 확인 스크립트

`cd backend && uv run python -m scripts.check_agent_risks [--model ID]` — 실제 Anthropic API를 부르는 수동 확인이다. 모의 환자 데이터(`FakePatientData`, `FakeGuidelineSearch`, `InMemoryChatCards`)와 메모리 체크포인터만 쓰고 `var/`를 만들지 않는다. LangSmith 추적을 끈다. `--model`을 주면 `AGENT_MODEL` 대신 쓴다.

| 확인 | 방법 | 판정 |
| --- | --- | --- |
| R1 구조화 출력 | `build_card_agent`로 **NS01** 카드 1회 생성 | 예외 없음 + 도구 호출 1회 이상 + `validate_generated_card` 통과면 통과 |
| R2 thinking 왕복 | `build_chat_agent`로 같은 스레드 3턴(요약 질문 → 카드 수정 요청 → 후속 질문). 비동기 HTTP 클라이언트에 요청 기록 훅을 달아 보낸 요청 본문을 메모리에 모은다 | 아래 |

R1 환자는 스펙의 NS03이 아니라 NS01이다. `FakePatientData`의 NS03에는 섭취 기록·판정이 없어 모델이 빈 항목을 내면 구조화 출력과 무관한 R1 실패가 날 수 있기 때문이다. 환자 ID는 스크립트 상수(`R1_PATIENT_ID`) 하나다.

R2 판정:

- **통과**: 오류 없음 + 세 턴 모두 답변 본문 있음 + 응답에서 받은 서명 있는 thinking 블록 1개 이상 + 그중 1개 이상이 뒤 요청에 같은 `signature`로 다시 실림 + 뒤 요청이 있는데 빠지거나 달라진 서명이 없음.
- **실패**: 400 등 API 오류, 답변 없는 턴, 받은 서명이 뒤 요청에서 빠지거나 달라짐.
- **미검증**: 위 실패는 없지만 서명 있는 thinking 블록이 한 번도 오지 않았거나, **서명을 받았지만 뒤 요청이 없어 다시 실릴 기회가 없었음**(다시 실림 0). 통과로 치지 않는다. 미검증이면 `effort=high`로 한 번 더 실행하고, 그래도 미검증이면 그대로 보고한다.

출력은 모델 ID·effort·패키지 버전·입출력 토큰·thinking 블록 수(받음/다시 실림)를 담은 마크다운 표이며 이슈에 붙일 수 있다. 키·서명·요청 본문은 내지 않는다.

| 종료 코드 | 뜻 |
| --- | --- |
| 0 | 모두 통과 |
| 1 | 실패 있음. 설정 값 오류, 모델에 요청 기록 전송을 넣을 수 없는 설정, 예상하지 못한 오류도 안내 후 1 |
| 2 | `ANTHROPIC_API_KEY` 없음(안내 후 종료) |
| 3 | 실패는 없고 미검증이 있음 |

`ANTHROPIC_PROXY`가 있으면(모델의 `client`·`async_client` 필드가 이미 차 있는 경우 포함) 요청 기록용 전송을 넣을 수 없으므로 실행을 거부하고 필드 이름만 알린 뒤 종료 코드 1로 끝난다. 예외 문자열에는 키·요청 본문이 섞일 수 있어 traceback 대신 예외 종류만 출력한다. 판정 함수는 `scripts.agent_risk_judge`에 있고 네트워크를 쓰지 않는다. 2026-11-29 실제 키로 실행한 결과는 모두 통과다(종료 코드 0). 결과 표를 이슈 #6에 남기는 것을 제안한다.

| 확인 | 결과 | 모델 | effort | 입력/출력 토큰 | thinking 받음/다시 실림 |
| --- | --- | --- | --- | --- | --- |
| R1 구조화 출력 | 통과 | claude-opus-5-5 | medium | 11,486 / 1,561 | 2 / 1 |
| R2 thinking 왕복 | 통과 | claude-opus-5-5 | medium | 38,713 / 4,578 | 5 / 4 |

패키지: langchain 1.5.2, langchain-anthropic 1.7.13, langgraph 1.2.24, anthropic 2.14.0. R2에서 다시 실리지 않은 1개는 마지막 응답의 것이라 뒤 요청이 없었다. 미검증이 없어 `effort=high` 재실행은 일어나지 않았다.

## 구현 중 스펙과 달라진 점 (계획의 제안 D1~D10 중 코드에 남은 것)

| # | 내용 |
| --- | --- |
| D1 | 에이전트 패키지가 DB를 import하지 않도록 `StaleRecommendationError`를 `services/ports.py`로 옮기고 `DoctorItemRemovedError`도 그곳에 둔다. `services/recommendations.py`가 같은 이름을 import해 기존 경로(`api/errors.py`, 테스트)가 그대로 동작한다. `PatientDataPort` Protocol은 바뀌지 않았다 |
| D2 | 병합 규칙 `merge_chat_edit`은 `services/item_rules.py`, 메모리 구현 `InMemoryChatCards`는 `recommender/agent/memory_cards.py`에 있다(확인 스크립트·테스트가 함께 쓴다) |
| D3 | `ChatCards.save`는 `expected_updated_at`을 `datetime`으로 받고, `SqliteChatCards`가 `format_app_timestamp`로 저장 문자열로 바꾼다. `edit_by_chat`은 `edit_by_doctor`처럼 문자열을 받는다. 시간대가 붙은 값은 `ValueError`다 |
| D4 | 도구 인자 상한 `DRAFT_ITEMS_MAX = 100`을 `card_schema.py`에 두고(계층 방향 때문에 `api/schemas.py`의 `REQUEST_LIST_MAX`를 import하지 않는다), 두 값이 같음을 테스트로 고정한다 |
| D5 | lifespan이 체크포인터 전용 안쪽 `AsyncExitStack`을 `lock.release`와 `runtime.aclose` 등록 사이에 진입시켜, 정리 순서를 런타임 → 체크포인터 → 잠금으로 맞춘다 |
| D6 | `ChatDeps`(frozen)가 변경 가능한 `CheckpointerSlot`을 들고, lifespan이 채우고 비운다(`create_app`에서 만들지만 체크포인터는 lifespan에서 열리기 때문) |
| D7 | 확인 스크립트 R1 환자는 NS03이 아니라 NS01이다(위 설명) |
| D8 | 스펙이 가리킨 리서치 문서(`docs/research/research-agent-chat-dummy-20261129033527.md`)는 이 저장소에 없다. 실험 사실은 스펙 1.1을 전제로 하고 라이브러리 이름은 설치 뒤 import로 확인했다 |
| D9 | `pyright`의 `include`는 `app`뿐이라 `scripts/`·`tests/`는 검사하지 않는다. 확인 스크립트는 `ruff`와 테스트로 본다 |
| D10 | `error.code`의 `model_error`와 `internal_error`는 `ModelErrorBoundary`가 모델 호출 경계에서만 `ModelCallError`로 감싸는 것으로 가른다(위 "그래프와 프롬프트") |

스펙과 코드가 어긋나 문서가 코드를 따른 점:

- `build_card_agent`는 스펙의 `(model, tools)`가 아니라 `(model, scope)`를 받고 읽기 도구만 붙이며 `CARD_SYSTEM_PROMPT`를 쓴다.
- `draft_prescription`의 "턴 전용 자리"는 `SeenCard`이고, 같은 그래프 단계에서 조회한 카드는 아직 모델이 보지 못했다고 보아 거절한다(`card_not_read`).
- `tool_end.ok`는 `artifact.ok`와 `status`로 정한다. 스펙의 "결과가 `ok: false`가 아닐 때"를 결과 본문을 읽지 않는 방식으로 옮긴 것이다.
- 스펙은 `ChatAnthropic(..., timeout, max_retries=1)`로 적었고 코드는 거기에 `base_url`을 `https://api.anthropic.com`으로 고정한다. 환경 변수로 프록시·게이트웨이가 끼어드는 것을 막기 위해서다.

## 제약사항

- 파일럿 전제로 접근 제어와 rate limiting이 없다. 도구의 환자 ID 고정은 접근 제어가 아니라 맥락이 섞이지 않게 하는 장치다.
- 스레드당 실행은 하나다. 대기열은 없고 두 번째 질문은 409다.
- 놓친 대화 이벤트를 다시 보내지 않는다. 화면은 메시지를 다시 읽어 맞춘다.
- 스레드 삭제·이름 변경, 실행 취소 API, 대화 요약·압축, 프롬프트 캐싱은 없다.
- 가이드라인 근거는 `GuidelineSearch` 계약 그대로이며 대화가 만든 항목의 근거는 역추적 검증하지 않는다(`resolve_evidence`는 별도 이슈). 화면이 이를 공식 근거로 보일지는 그 이슈와 함께 정하는 것을 제안한다.
- `PATIENT_DATA=fake`로 띄우면 요약은 Fake, 카드는 `app.db`에서 읽는다(화면 API와 같은 기존 한계).
- `PatientDataPort.update_recommendation`을 부르는 실행 경로가 없다. 포트에 낙관적 잠금을 더할지 메서드를 정리할지는 실제 카드 생성기 전환 때 정하는 것을 제안한다.
- 기본 모델 `claude-opus-5-5`로 R1·R2가 통과했다. 비용·지연 때문에 `claude-sonnet-5-5`로 바꿀지는 팀이 정하는 것을 제안한다(바꾸면 확인 스크립트를 다시 실행한다).
- 대화가 만든 항목의 근거(`doc_id`, `section`)는 길이만 검사한다. 같은 스레드에서 `search_guidelines`가 실제로 돌려준 근거인지는 확인하지 않아, 모델이 조회하지 않은 근거도 카드에 저장될 수 있다.
- 대화는 의사 항목(`added_by=doctor`)을 지울 수 없지만 `item_id`가 같으면 본문(제목·내용·기간·재평가일)은 고칠 수 있다. 본문 수정을 막을지, 수정 표시를 남길지는 팀이 정하는 것을 제안한다.
- 상한은 스레드당 실행 하나, 턴 시간, 단계 수(20)뿐이다. 서로 다른 스레드의 동시 턴 수, 스레드 수, 대화 길이, 한 응답 안의 병렬 도구 호출 수에는 상한이 없어 실제 모델의 호출 비용이 늘 수 있다.
- 매 턴 복구 단계가 체크포인트를 하나 더 쓰고 체크포인트마다 메시지 전체를 저장해 `checkpoints.db`가 계속 커진다. 정리는 리셋(`uv run python -m scripts.seed`)뿐이다.
- `PR #27`의 `backend/app/agent_preview/`는 이 토픽이 import하지도 고치지도 않는다.
