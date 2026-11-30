# 백엔드 골격과 병행 트랙 계약

> `backend/` FastAPI 골격, 병행 트랙이 구현할 계약 4종, 계약별 Fake 구현과 계약 테스트, 설정으로 구현을 바꾸는 방법 (팀 제안안 기준).

## 개요

하루 파일럿의 백엔드는 프로세스 하나(FastAPI)로 동작한다. 이 골격은 비전 인식(VLM)·판단 알고리즘·가이드라인 검색(RAG)·업무 저장소(T4)를 각자 구현하는 병행 트랙이 같은 계약을 보고 시작하도록 계약 4종을 고정한다. 각 계약에는 실행 중 더미로 쓰는 Fake 구현과, 구현별 하위 클래스가 픽스처만 바꿔 상속하는 계약 테스트가 붙어 있다. 앱은 시작할 때 설정값으로 네 구현을 골라 `app.state`에 둔다.

이름·단위·상태 값은 `docs/data-model.md`를 정본으로 따른다.

## 구조 / 스키마

```
backend/
  pyproject.toml · uv.lock · .python-version (3.12)
  app/
    main.py                          create_app(settings=None), GET /api/health, 업무 API 라우터, lifespan(앱 잠금·자동 시드·런타임), 프론트엔드 정적 제공
    config.py                        Settings(frontend_dist·사진 분석 설정 포함), ConfigError, StoragePaths(intake_log 포함), resolve_demo_date()
    wiring.py                        계약별 이름 등록부, build_components(settings, runtime)
    intake/types.py                  IntakeEstimator 계약
    intake/fake.py                   FakeEstimator
    intake/{image,validation,log}.py · jobs/ · services/{meals,meal_actions,meal_outcome}.py
                                     업로드 정규화, 결과 검증, 분석 로그, 분석 작업 실행기, 끼니 서비스 (docs/specs/photo-pipeline.md)
    nutrition/types.py               NutritionEngine 계약
    nutrition/fake.py                FakeNutritionEngine
    nutrition/{engine,kdri}.py       RuleBasedNutritionEngine·2025 섭취기준 표 ("rule"로 등록, 기본값, docs/specs/nutrition-engine.md)
    recommender/guideline_types.py   GuidelineSearch 계약
    recommender/fake_guideline.py    FakeGuidelineSearch
    services/ports.py                PatientDataPort 계약, 추천 카드 타입, 포트 예외
    services/fake_patient_data.py    FakePatientData
    storage/                         SQLite 저장소·시드·리셋 (docs/specs/storage-seed.md)
    api/ · events/ · services/{runtime,generation,...}.py · recommender/{generator_types,fake_generator}.py
                                     환자·추천·처방 API, 이벤트 버스, SqlitePatientData, 추천 생성기 계약 (docs/specs/patient-recommendation-api.md)
  scripts/seed.py                    리셋 CLI
  scripts/export_openapi.py          OpenAPI 스키마를 JSON으로 내보내는 CLI (프론트엔드 생성 타입 입력)
  tests/
    conftest.py                      설정 환경 변수 고정
    contracts/{intake,nutrition,guideline,patient_data}.py   계약 테스트 기반 클래스
    test_fake_*.py                   Fake별 계약 하위 클래스 + Fake 전용 테스트
    test_nutrition_engine*.py        RuleBasedNutritionEngine 계약 하위 클래스·업무·시드 검산 테스트
    test_config.py · test_wiring.py · test_health.py · test_frontend_static.py · test_export_openapi.py
    api/ · services/ · jobs/ · intake/ · storage/    영역별 테스트 하위 디렉토리, test_intake_restart.py
    api/test_demo_transition.py      규칙 엔진 시드와 실제 앱으로 NS03·NS05 시연 전환을 재현하는 통합 테스트
```

### 공통 규칙

- 모든 레코드는 `@dataclass(frozen=True)`, 컬렉션 필드는 `tuple`, 열거값은 소문자 값의 `StrEnum`이다.
- 단위는 이름에 붙인다(`_kcal`, `_g`, `_ms`, `_s`). `_fraction`은 0~1 비율, `_pct`는 0 이상 백분율(상한 없음)이다.
- 도메인 처리 결과(판단 불가 등)는 `status` 값으로, 외부 호출 실패는 `EstimationError`, 포트 조회 실패는 `PatientDataError` 계층, 설정 오류는 `ConfigError`, 잘못된 인자는 `ValueError`로 표현한다.

### 계약 4종

| 계약 | 형태 | 파일 |
| --- | --- | --- |
| `IntakeEstimator` | `name: str`, async `estimate(EstimationRequest) -> EstimationResult` | `app/intake/types.py` |
| `NutritionEngine` | 동기 순수 메서드 `meal_nutrients`·`daily_target`·`daily_intake`·`evaluate_alert` | `app/nutrition/types.py` |
| `GuidelineSearch` | async `search(query, limit=5) -> tuple[GuidelineHit, ...]` | `app/recommender/guideline_types.py` |
| `PatientDataPort` | async `get_intake_summary(patient_id, days, on)`·`get_recommendation(patient_id)`·`update_recommendation(recommendation_id, items, modified_by, thread_id)` | `app/services/ports.py` |

- **섭취 추정**: `SlotSpec`, `EstimationRequest`, `SlotStatus`(`estimated`/`not_determinable`), `QualityIssue`(`blur`/`occluded`/`angle`/`lighting`/`tray_mismatch`), `SlotEstimate`, `EstimationResult`, `EstimationError`(형식 오류 `EstimationResponseError`), `EstimationInputError`(요청·사진 입력 오류, `ValueError` 상속), 선택 계약 `ClosableEstimator`. 필드는 `docs/system-architecture.md` 5절과 같다.
- **판단 알고리즘**: 열거형 7종(`Sex`, `TargetSource`, `MealType`, `OrderStatus`, `RecordStatus`, `AlertLevel`, `Nutrient`)과 레코드 12종(`SlotIntake`, `SlotNutrition`, `MealNutrients`, `PatientProfile`, `TargetRecord`, `WeightRecord`, `DailyTarget`, `MealRecord`, `DailyIntake`, `AlertRules`, `AlertResult`, `NutrientEvidence`). `AlertRules` 기본값은 75.0 % / 7일 / 50.0 % / 5일이다. 입력을 고치지 않고 외부 호출을 하지 않는다.
- **가이드라인 검색**: `GuidelineHit(doc_id, section, text, source_url)`. `doc_id`·`section`은 추천 항목 `evidence`와 같은 값이다.
- **환자 데이터 포트**: 열거형 `PrescriptionType`(7종, `docs/data-model.md` 6절), `AddedBy`, `ModifiedBy`, `RecommendationStatus`. 레코드 `IntakeSummary`, `LeftMenu`, `RecommendationItem`, `EvidenceRef`, `RecommendationCard`. 예외 `PatientNotFoundError`, `RecommendationNotFoundError`, `RecommendationNotEditableError`(공통 기반 `PatientDataError`).

## 동작

### 환자 데이터 포트 규칙

- `get_recommendation`: 상태가 `active` 또는 `failed`인 카드 중 `created_at`이 가장 늦은 것을 돌려준다. 시각이 같으면 `recommendation_id`가 사전순으로 큰 것을 고른다(상태 우선순위 없음). `confirmed`·`superseded`는 고르지 않는다. 후보가 없으면 `None`, 환자가 없으면 `PatientNotFoundError`.
- `get_intake_summary`: 기간은 `[on - (days - 1)일, on]`이다. `daily`는 기간 안에 발주가 있는 날만 오래된 날부터 담는다. `alert`는 판정일이 `on` 이하인 판정 중 가장 최근 것이고, 없으면 `None`이다. `days < 1`이면 `ValueError`.
- `update_recommendation`: 카드 없음 → `RecommendationNotFoundError`, `active`가 아님 → `RecommendationNotEditableError`, 규칙 위반 → `ValueError`. 규칙은 `modified_by = chat`이면 `thread_id`가 있어야 하고 `agent`·`doctor`이면 `None`이어야 하며, 카드 안 `item_id`가 유일해야 한다는 것이다. 바뀌는 필드는 `items`, `last_modified_by`, `thread_id`, `updated_at`뿐이고, 거부된 수정은 카드를 바꾸지 않는다.

### Fake 구현

| Fake | 동작 |
| --- | --- |
| `FakeEstimator(scenarios=None, delay_s=0.0)` | `meal_order_id`별 시나리오(`success`/`slot_not_determinable`/`image_not_determinable`/`error`)대로 결과를 낸다. 기본은 성공이며 칸 순서대로 비율 1.0, 0.8, 0.5, 0.3, 0.0, 0.6을 반복한다. `estimate_basis = "vlm:fake"`. `delay_s`만큼 `asyncio.sleep`한다. |
| `FakeNutritionEngine()` | `daily_target`은 항상 1,500 kcal·55 g·`kdri`, `evaluate_alert`는 항상 `none`. `meal_nutrients`·`daily_intake`는 계약을 지키는 최소 계산만 한다(기준 구현이 아니다). |
| `FakeGuidelineSearch()` | 질의와 무관하게 고정 구절 3개(`espen_geriatrics` R20·R23, `kjg_elderly_nutrition_2019`) 중 앞에서 `limit`개를 돌려준다. |
| `FakePatientData(clock=None, cards=None)` | 환자 4명(`NS01`~`NS04`)과 카드 7장의 고정 배치를 메모리에 둔다. 인스턴스마다 저장소를 새로 만들고 수정할 때 새 카드 객체로 바꿔 둔다. `cards`로 초기 카드를 주입할 수 있다(`default_cards()`, `late_failed_cards()`). |

### 계약 테스트

`tests/contracts/<name>.py`의 `*Contract` 기반 클래스는 모든 구현이 지켜야 하는 불변 조건만 검사한다. 새 구현은 테스트 파일에서 하위 클래스를 만들고 픽스처만 정의한다. 하위 클래스 이름에는 기반 클래스 이름 전체를 넣지 않는다(예: `TestFakeNutritionContract`).

| 계약 클래스 | 하위 클래스가 정의할 픽스처 | 덮어쓸 수 있는 기본 픽스처 |
| --- | --- | --- |
| `IntakeEstimatorContract` | `estimator` | `estimation_request`(합성 PNG 2장 + 6칸 배치) |
| `NutritionEngineContract` | `engine` | 칸·끼니·목표·이력 샘플 (`build_*` 함수로도 공개) |
| `GuidelineSearchContract` | `search` | `query` |
| `PatientDataPortContract` | `port`, `port_fixture: PortFixture`, `late_failed_port`, `late_failed: LateFailedFixture` | — |

`PortFixture`는 스펙 §3.4 배치(환자 4명, 카드 7장)의 ID·날짜를 알려 준다. 여기에는 기간·기준일을 바꾼 대체 입력(`alt_summary_days`, `alt_summary_on`과 기대값)과 채팅 수정에 쓸 `chat_thread_id`가 들어 있다. T4 저장소 구현은 테스트 DB에 같은 배치를 넣고, `chat_threads` 행 하나를 시드해 그 ID를 넘긴다.

외부 API를 부르는 실제 구현의 하위 클래스는 외부 응답을 `monkeypatch`·`unittest.mock`으로 모의한다. 실제 네트워크 호출은 평가 스크립트에서 확인한다.

### 구현 전환

1. `Settings`가 환경 변수와 `backend/.env`(실행 위치와 무관한 경로)에서 값을 읽는다. 환경 변수가 우선한다.

   | 설정(환경 변수) | 기본값 | 등록부 | `app.state` 속성 |
   | --- | --- | --- | --- |
   | `INTAKE_ADAPTER` | `fake` | `INTAKE_ESTIMATORS` | `intake_estimator` |
   | `NUTRITION_ENGINE` | `rule` (`fake`도 등록) | `NUTRITION_ENGINES` | `nutrition_engine` |
   | `GUIDELINE_SEARCH` | `fake` | `GUIDELINE_SEARCHES` | `guideline_search` |
   | `PATIENT_DATA` | `sqlite` (`fake`도 등록) | `PATIENT_DATA_PORTS` | `patient_data` |
   | `RECOMMENDER` | `fake` (`real`도 등록) | `RECOMMENDATION_GENERATORS` | `recommendation_generator` |
   | `AGENT` | `fake` | `AGENT_MODELS` | `ChatDeps.model` (`Components.agent_model`). `app.state.chat_deps`에 둔다 |
   | `AGENT_MODEL` | `claude-sonnet-5-5` | — | `AGENT=real`의 모델 ID. `RECOMMENDER=real`도 같은 값을 쓴다 |
   | `AGENT_EFFORT` | `medium` (`low`·`medium`·`high`) | — | `AGENT=real`의 `reasoning_effort`. `RECOMMENDER=real`도 같은 값을 쓴다 |
   | `AGENT_MAX_TOKENS` | `8000` (1 이상) | — | `AGENT=real`의 응답 한 번 상한(thinking 포함). `RECOMMENDER=real`도 같은 값을 쓴다 |
   | `AGENT_TURN_TIMEOUT_S` | `120` (0 초과) | — | `ChatDeps.turn_timeout_s`: 대화 한 턴의 시간 제한. `real` 모델의 HTTP 상한에도 쓴다. `RECOMMENDER=real` 모델의 HTTP 상한도 같은 값이다 |
   | `FAKE_AGENT_TOKEN_DELAY_S` | `0.02` (0 이상) | — | `FakeChatModel`의 답변 조각 간격(초) |
   | `FAKE_INTAKE_DELAY_S` | `2.0` (0 이상) | — | `FakeEstimator.delay_s` |
   | `RECOMMENDATION_TIMEOUT_S` | `120` (0 초과) | — | `RecommendationDeps.timeout_s` |
   | `FAKE_INTAKE_SCENARIOS` | `{}` (JSON) | — | `FakeEstimator.scenarios`. 모르는 시나리오 값은 `ConfigError` |
   | `INTAKE_WORKERS` | `2` (1 이상) | — | `IntakeJobRunner` 워커 수 |
   | `INTAKE_TIMEOUT_S` | `60` (0 초과) | — | `PipelineDeps.timeout_s` |
   | `INTAKE_AUTO_RETRIES` | `1` (0 이상) | — | `PipelineDeps.auto_retries` |
   | `INTAKE_RETRY_DELAY_S` | `2.0` (0 이상) | — | `PipelineDeps.retry_delay_s`: 자동 재시도 전 대기(초) |
   | `INTAKE_MODEL` | `claude-sonnet-5-5` (빈 문자열 불가) | — | `INTAKE_ADAPTER=claude`의 모델 ID. 같은 생성 함수가 SDK timeout을 `INTAKE_TIMEOUT_S`로 둔다 |
   | `UPLOAD_MAX_BYTES` | `10485760` (0 초과) | — | 업로드 크기 상한 |

   저장소 경로와 시연일 설정(`VAR_DIR`, `SEED_PATH`, `DEMO_DATE`)은 `docs/specs/storage-seed.md`에 정리했다.

2. `create_app()`이 먼저 `AppRuntime`(이벤트 버스·앱 소유 태스크·쓰기 실행기·앱 시계)을 만들고, `build_components(settings, runtime)`로 다섯 구현과 대화 에이전트의 채팅 모델(`AGENT_MODELS`)을 만든다. 다섯 구현은 `app.state`에 두고, 채팅 모델은 `ChatDeps`에 담아 `app.state.chat_deps`에 둔다(체크포인터는 lifespan이 연다). 구현 속성 외에 `settings`, `intake_runner`(분석 작업 실행기), `normalize_slots`(업로드 정규화 동시 실행 세마포어)도 `app.state`에 있다. 등록되지 않은 이름이면 설정 이름과 값을 담은 `ConfigError`를 던진다.
3. 실제 구현은 `app/wiring.py`의 해당 등록부에 `이름 → 생성 함수(Settings)`로 추가한다. `PATIENT_DATA_PORTS`는 생성 함수가 `(Settings, AppRuntime)`을 받고(`sqlite`는 런타임을 쓰고 `fake`는 무시한다), `RECOMMENDATION_GENERATORS`는 `(Settings, GeneratorInputs)`를 받는다(`GeneratorInputs`는 `app.state`와 같은 환자 데이터 포트·근거 검색 인스턴스를 담는다. `real`은 `AGENT` 값과 무관하게 실제 모델을 따로 만들고, 키가 없으면 `ConfigError("RECOMMENDER=real requires ANTHROPIC_API_KEY")`다). `AGENT_MODELS: dict[str, Callable[[Settings], BaseChatModel]]`은 `fake`(`FakeChatModel`)와 `real`(`ChatAnthropic`)을 등록한다. `real`은 `ANTHROPIC_API_KEY`가 없거나 비면 앱 생성 때 `ConfigError("AGENT=real requires ANTHROPIC_API_KEY")`를 던지고, `thinking`은 직접 지정하지 않으며(끄거나 예산을 주면 API가 400), `max_retries=1`이다. `wiring.py`·`main.py` 모듈 상단에서 `langchain_anthropic`을 import하지 않아 `fake`일 때는 SDK를 읽지 않는다. 생성 함수 안에서 구현 모듈을 import해, 그 이름이 선택됐을 때만 SDK·색인을 읽게 한다. 외부 SDK·파일 읽기가 없는 순수 모듈(Fake 구현, `rule`)은 예외로 모듈 상단에서 import한다.

   ```python
   def _build_vlm_estimator(settings: Settings) -> IntakeEstimator:
       from app.intake.vlm import VlmEstimator  # 선택됐을 때만 로드

       return VlmEstimator(...)
   ```

4. 테스트는 `monkeypatch.setitem(wiring.<등록부>, "alt", factory)`로 대체 구현을 등록한다. `tests/conftest.py`가 설정 환경 변수를 기본값으로 고정하므로, 설정을 추가하면 `SETTING_ENV_DEFAULTS`에도 넣는다(사진 분석 설정 5개 포함). 대화 설정은 `AGENT=fake`, `FAKE_AGENT_TOKEN_DELAY_S=0`으로 고정한다. `NUTRITION_ENGINE`은 예외로, 기본값 `rule`이 아니라 `fake`로 고정한다. 기존 테스트의 기대값이 Fake 엔진 값이기 때문이며, 규칙 엔진이 필요한 테스트는 `nutrition_engine="rule"`을 명시한다. 기본값 자체를 확인할 때는 `clean_settings_env`로 고정을 지우되, 이 픽스처는 `VAR_DIR` 고정도 지우므로 저장소에 쓰는 테스트는 `tests/storage/conftest.py`의 `default_settings_var_dir`를 쓴다.

### 실행

```bash
cd backend
uv sync --locked
uv run ruff check && uv run ruff format --check
uv run pyright             # app 패키지 타입 검사
uv run pytest --cov=app
uv run fastapi dev        # http://127.0.0.1:8000/api/health → 200 (var/app.db가 없으면 시드를 적재한다)
uv run python -m scripts.seed   # 앱을 끈 상태에서 DB 리셋
uv run python -m scripts.export_openapi   # frontend/src/api/generated/openapi.json 갱신
```

`FRONTEND_DIST`(기본 `<저장소 루트>/frontend/dist`, 상대 경로는 저장소 루트 기준)에 `index.html`이 있으면 `create_app()`이 모든 `/api` 라우터 뒤에 빌드 결과를 정적 파일로 제공한다. `/api`가 아니고 GET·HEAD이며 `Accept`에 `text/html`이 있는 404에만 `index.html`을 대체 응답으로 주고, `/api`의 404·405는 JSON 그대로 둔다. `index.html`이 없으면 등록하지 않고 INFO 로그만 남긴다. 상세는 `docs/specs/frontend-shell-upload.md`.

## 제약사항

- Python 3.12 계열만 지원한다(`requires-python = ">=3.12,<3.13"`). 의존성 버전은 `uv.lock`으로 고정한다.
- HTTP 엔드포인트는 `GET /api/health`, 환자·추천·처방 API(`docs/specs/patient-recommendation-api.md`), 사진 업로드·끼니·전량 기록 API와 `GET /api/events` SSE(`docs/specs/photo-pipeline.md`)다. VLM 섭취 추정(`claude`)과 가이드라인 검색(`chroma`·`bm25`·`hybrid`·`hybrid_rerank`·`local_hybrid`)은 등록돼 있지만 기본값은 `fake`다. 대화 에이전트(`AGENT=fake|real`)는 등록돼 있고 기본값은 `fake`다(`docs/specs/agent-chat.md`, 스레드·대화 API 포함). 실제 추천 카드 생성기(`RECOMMENDER=real`)는 `RECOMMENDATION_GENERATORS`에 등록돼 있고 기본값은 `fake`다(`docs/specs/patient-recommendation-api.md`). 프론트엔드 화면 ①②는 생성 클라이언트로 실제 API를 부르고, 백엔드 없이 개발할 때만 MSW 모의를 쓴다(`docs/specs/frontend-shell-upload.md`).
- 접근 제어와 rate limiting이 없다(파일럿 전제). 서버는 기본 호스트 `127.0.0.1`로 띄운다.
- `EstimationRequest`의 이미지 경로는 계약 단계에서 검증하지 않는다. 사진을 실제로 여는 구현(VLM 어댑터·업로드 API)은 경로가 `var/photos/` 안인지 확인하고 이미지 내용을 검증해야 한다.
- 타입 검사는 pyright(dev 의존성, 대상 `app`)로 한다. CI, Docker는 쓰지 않는다.
- Fake 데이터는 모의 환자만 쓴다. 판정 수준은 계약 검증용 고정 배치 값이며 `AlertRules`로 계산한 값이 아니다.
