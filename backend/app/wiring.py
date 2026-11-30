"""설정 이름으로 다섯 계약의 구현과 대화 에이전트의 채팅 모델을 만드는 등록부.

계약마다 `이름 → 생성 함수(Settings)` 등록부가 있고, `Settings`의 해당 값으로 구현을 고른다.
두 등록부는 생성 함수가 인자를 더 받는다.

- `PATIENT_DATA_PORTS`: `(Settings, AppRuntime)`. `create_app`이 만든 런타임(버스·태스크·쓰기
  실행기·시계)을 포트와 추천 의존성이 함께 쓰게 하기 위해서다(스펙 3.8 등록 경로).
- `RECOMMENDATION_GENERATORS`: `(Settings, GeneratorInputs)`. 앱이 쓰는 환자 데이터 포트와 근거
  검색 인스턴스를 생성기가 그대로 받아 쓰게 하기 위해서다.

병행 트랙이 실제 구현을 추가하는 방법:

1. 이 모듈에 `def _build_xxx(settings: Settings) -> <계약>` 생성 함수를 만들고(위 두 등록부는
   두 인자 형태, 예: `def _build_xxx(settings: Settings, inputs: GeneratorInputs)`), 구현 모듈은
   함수 안에서 import한다. 그 이름이 선택됐을 때만 SDK·색인을 읽게 해, 다른 구현으로 띄우거나
   테스트를 수집할 때 무거운 의존성이 로드되거나 미설치로 import가 깨지지 않게 한다.

       def _build_vlm_estimator(settings: Settings) -> IntakeEstimator:
           from app.intake.vlm import VlmEstimator  # 선택됐을 때만 로드

           return VlmEstimator(...)

2. 아래 해당 등록부에 이름으로 추가한다. 예: `"vlm": _build_vlm_estimator`
3. 환경 변수(또는 `backend/.env`)로 고른다. 예: `INTAKE_ADAPTER=vlm`

외부 SDK·파일 읽기가 없는 순수 모듈(Fake 구현, 기본 판단 알고리즘인 규칙 기반 `rule`)은 1번의
예외로 모듈 상단에서 import한다. 기본 환자 데이터 포트 `sqlite`는 1번 규칙대로 함수 안에서
import한다. 채팅 모델의 두 생성 함수와 실제 추천 생성기 `real`도 함수 안에서 import한다. `real`의
langchain_anthropic·Anthropic SDK를 기본 경로에서 빼려고서다. 기본 `fake`도 `FakeChatModel`을
만들 때 langchain_core는 불러온다.

| 등록부 | 설정(환경 변수) | `app.state` 속성 |
| --- | --- | --- |
| `INTAKE_ESTIMATORS` | `INTAKE_ADAPTER` | `intake_estimator` |
| `NUTRITION_ENGINES` | `NUTRITION_ENGINE` | `nutrition_engine` |
| `GUIDELINE_SEARCHES` | `GUIDELINE_SEARCH` | `guideline_search` |
| `PATIENT_DATA_PORTS` | `PATIENT_DATA` | `patient_data` |
| `RECOMMENDATION_GENERATORS` | `RECOMMENDER` | `recommendation_generator` |
| `AGENT_MODELS` | `AGENT` | 없음 (`Components.agent_model`, 대화 의존성이 쓴다) |

`RECOMMENDER`는 `fake`(기본)와 `real`을 등록한다. `real`은 `AGENT` 값과 무관하게 `AGENT_*` 설정으로
실제 `ChatAnthropic`을 따로 만들어 카드 그래프 생성기(`AgentRecommendationGenerator`)를 만든다.
`ANTHROPIC_API_KEY`가 없으면 `RECOMMENDER=real`을 가리키는 `ConfigError`를 낸다.

테스트는 `monkeypatch.setitem(wiring.<등록부>, "alt", factory)`로 등록해 자동 복원한다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import SecretStr

from app.config import ConfigError, Settings, rag_paths, storage_paths
from app.intake.fake import FakeEstimator, FakeScenario
from app.intake.types import IntakeEstimator
from app.nutrition.engine import RuleBasedNutritionEngine
from app.nutrition.fake import FakeNutritionEngine
from app.nutrition.types import NutritionEngine
from app.recommender.fake_generator import FakeRecommendationGenerator
from app.recommender.fake_guideline import FakeGuidelineSearch
from app.recommender.generator_types import RecommendationGenerator
from app.recommender.guideline_types import GuidelineSearch, GuidelineSearchError
from app.services.fake_patient_data import FakePatientData
from app.services.ports import PatientDataPort
from app.services.runtime import AppRuntime

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

    from app.intake.claude_estimator import ClaudeIntakeEstimator

# 키를 보낼 Anthropic API 호스트. Anthropic 클라이언트를 만드는 생성 함수(`_build_claude`,
# `_build_real_agent_model`)마다 명시한다. 지정하지 않으면 SDK·langchain-anthropic이
# `ANTHROPIC_BASE_URL`·`ANTHROPIC_API_URL`(langchain-anthropic은 `LANGSMITH_GATEWAY`도) 환경 변수를
# 따라 키를 그 호스트로 보낸다.
ANTHROPIC_BASE_URL = "https://api.anthropic.com"


def _require_anthropic_key(settings: Settings, setting_label: str) -> str:
    """앞뒤 공백을 지운 `ANTHROPIC_API_KEY`를 돌려준다.

    없거나 공백뿐이면 `ConfigError("<setting_label> requires ANTHROPIC_API_KEY")`를 던진다.
    메시지에 키 값은 넣지 않는다.
    """
    key = settings.anthropic_api_key
    stripped = "" if key is None else key.get_secret_value().strip()
    if not stripped:
        raise ConfigError(f"{setting_label} requires ANTHROPIC_API_KEY")
    return stripped


def _require_openai_key(settings: Settings, setting_label: str) -> str:
    """`OPENAI_API_KEY`가 없거나 플레이스홀더(`your_...`)면 `ConfigError`를 던진다(#21)."""
    key = settings.openai_api_key
    stripped = "" if key is None else key.get_secret_value().strip()
    if not stripped or "your_" in stripped:
        raise ConfigError(f"{setting_label} requires OPENAI_API_KEY")
    return stripped


def _build_fake_estimator(settings: Settings) -> IntakeEstimator:
    """`FAKE_INTAKE_SCENARIOS`·`FAKE_INTAKE_DELAY_S`로 Fake 추정기를 만든다.

    모르는 시나리오 값이면 `FakeEstimator`의 `ValueError`를 `ConfigError`로 바꿔 던진다.
    """
    try:
        return FakeEstimator(
            scenarios=settings.fake_intake_scenarios, delay_s=settings.fake_intake_delay_s
        )
    except ValueError as err:
        allowed = ", ".join(scenario.value for scenario in FakeScenario)
        raise ConfigError(
            f"FAKE_INTAKE_SCENARIOS에 모르는 시나리오 값이 있다: {err} (허용 값: {allowed})"
        ) from err


def _build_claude(settings: Settings) -> IntakeEstimator:
    image_root = storage_paths(settings).photos_dir
    return build_claude_estimator(settings, image_root=image_root)


def build_claude_estimator(settings: Settings, *, image_root: Path) -> ClaudeIntakeEstimator:
    """`INTAKE_MODEL`의 Claude 섭취 추정기를 만든다. 앱과 평가 스크립트가 함께 쓴다.

    키가 없거나 비면 `ConfigError`. SDK `timeout`은 `INTAKE_TIMEOUT_S`와 같은 값이다. 실행기의
    `asyncio.wait_for`가 전처리를 포함한 추정 한 번 전체의 상한이고, SDK 값은 httpx 단계별
    (connect·read 등) 상한이라 실행기보다 늦게 끝나는 일이 없다. SDK 재시도(`max_retries=0`)는
    끄고 재시도는 실행기(`INTAKE_AUTO_RETRIES`·`INTAKE_RETRY_DELAY_S`)만 한다. `base_url`은
    `ANTHROPIC_BASE_URL`로 고정한다(이유는 상수 주석). 클라이언트는 추정기의 `aclose()`가 닫는다.
    """
    api_key = _require_anthropic_key(settings, "INTAKE_ADAPTER=claude")

    from anthropic import AsyncAnthropic

    from app.intake.claude_estimator import ClaudeIntakeEstimator

    client = AsyncAnthropic(
        api_key=api_key,
        base_url=ANTHROPIC_BASE_URL,
        timeout=settings.intake_timeout_s,
        max_retries=0,
    )
    return ClaudeIntakeEstimator(
        client=client, allowed_image_root=image_root.resolve(), model=settings.intake_model
    )


def _build_chroma_search(
    settings: Settings, *, setting_label: str = "GUIDELINE_SEARCH=chroma"
) -> GuidelineSearch:
    """`GUIDELINE_SEARCH=chroma` 선택 시에만 Chroma·OpenAI SDK와 색인을 지연 로드한다."""
    api_key = _require_openai_key(settings, setting_label)
    from app.recommender.chroma_search import ChromaGuidelineSearch, OpenAIEmbeddingBackend

    paths = rag_paths(settings)
    base_url = settings.openai_base_url.strip() if settings.openai_base_url else None
    try:
        backend = OpenAIEmbeddingBackend(
            api_key=api_key,
            model=settings.rag_embedding_model,
            base_url=base_url,
        )
        return ChromaGuidelineSearch(
            persist_dir=paths.chroma_dir,
            embedding_backend=backend,
            embedding_model=settings.rag_embedding_model,
            min_relevance_score=settings.rag_min_relevance_score,
        )
    except (ValueError, OSError, GuidelineSearchError) as exc:
        raise ConfigError(f"{setting_label} 초기화 실패: {exc}") from exc


def _build_bm25_search(settings: Settings) -> GuidelineSearch:
    """`GUIDELINE_SEARCH=bm25` 선택 시에만 승인 원문에서 로컬 BM25 색인을 구성한다."""
    from app.recommender.bm25_search import Bm25GuidelineSearch

    try:
        return Bm25GuidelineSearch.from_sources_dir(
            settings.rag_sources_dir,
            manifest_path=settings.rag_manifest_path,
            min_score=settings.rag_bm25_min_score,
        )
    except (ValueError, OSError) as exc:
        raise ConfigError(f"GUIDELINE_SEARCH=bm25 초기화 실패: {exc}") from exc


def _build_hybrid_search(
    settings: Settings, *, setting_label: str = "GUIDELINE_SEARCH=hybrid"
) -> GuidelineSearch:
    """`GUIDELINE_SEARCH=hybrid` 선택 시에만 BM25 + Chroma RRF 하이브리드 검색기를 지연 로드한다."""
    from app.recommender.hybrid_search import HybridGuidelineSearch

    bm25_search = _build_bm25_search(settings)
    dense_search = _build_chroma_search(settings, setting_label=setting_label)
    return HybridGuidelineSearch(
        bm25_search=bm25_search,
        dense_search=dense_search,
        candidate_k=settings.rag_hybrid_candidate_k,
        rrf_k=settings.rag_hybrid_rrf_k,
    )


def _build_hybrid_rerank_search(settings: Settings) -> GuidelineSearch:
    """`GUIDELINE_SEARCH=hybrid_rerank` 선택 시 하이브리드 + 로컬 ONNX BGE Reranker를 구성한다.

    모델 파일이 없거나 SHA-256이 다르면 `ConfigError`로 기동을 차단한다(fail-closed, #31).
    """
    from app.recommender.reranker import OnnxBgeReranker, RerankedGuidelineSearch

    base_search = _build_hybrid_search(settings, setting_label="GUIDELINE_SEARCH=hybrid_rerank")
    reranker = OnnxBgeReranker(
        model_dir=rag_paths(settings).rerank_model_dir,
        max_tokens=settings.rag_rerank_max_tokens,
    )
    try:
        reranker.verify_files()
    except (FileNotFoundError, ValueError, OSError) as exc:
        raise ConfigError(f"GUIDELINE_SEARCH=hybrid_rerank 모델 검증 실패: {exc}") from exc

    return RerankedGuidelineSearch(
        base_search=base_search,
        reranker=reranker,
        rerank_top_n=settings.rag_rerank_top_n,
    )


def _build_local_hybrid_search(settings: Settings) -> GuidelineSearch:
    """`GUIDELINE_SEARCH=local_hybrid` 선택 시 v0.5.6 로컬 Parent-Child ONNX 검색기를 로드한다."""
    from app.recommender.local_hybrid_search import LocalHybridGuidelineSearch

    paths = rag_paths(settings)
    try:
        return LocalHybridGuidelineSearch(
            persist_dir=paths.local_index_dir,
            model_key=settings.rag_local_embedding_model,
            models_dir=settings.rag_local_models_dir,
            similarity_threshold=settings.rag_local_min_score,
            candidate_k=settings.rag_local_candidate_k,
            rrf_k=settings.rag_local_rrf_k,
            child_fetch_mult=settings.rag_local_child_fetch_mult,
            sources_dir=settings.rag_sources_dir,
            manifest_path=settings.rag_manifest_path,
        )
    except (ValueError, OSError, GuidelineSearchError) as exc:
        raise ConfigError(f"GUIDELINE_SEARCH=local_hybrid 초기화 실패: {exc}") from exc


INTAKE_ESTIMATORS: dict[str, Callable[[Settings], IntakeEstimator]] = {
    "fake": _build_fake_estimator,
    "claude": _build_claude,
}
NUTRITION_ENGINES: dict[str, Callable[[Settings], NutritionEngine]] = {
    "fake": lambda settings: FakeNutritionEngine(),
    "rule": lambda settings: RuleBasedNutritionEngine(),
}
GUIDELINE_SEARCHES: dict[str, Callable[[Settings], GuidelineSearch]] = {
    "fake": lambda settings: FakeGuidelineSearch(),
    "chroma": _build_chroma_search,
    "bm25": _build_bm25_search,
    "hybrid": _build_hybrid_search,
    "hybrid_rerank": _build_hybrid_rerank_search,
    "local_hybrid": _build_local_hybrid_search,
}


def _build_sqlite_patient_data(settings: Settings, runtime: AppRuntime) -> PatientDataPort:
    """업무 DB(`app.db`)를 쓰는 포트. 런타임의 쓰기 실행기·시계를 함께 쓴다.

    판단 알고리즘은 `NUTRITION_ENGINE` 설정으로 따로 만든다. 포트와 `app.state.nutrition_engine`은
    인스턴스를 공유하지 않으므로 판단 알고리즘 구현은 상태가 없어야 한다.
    """
    from app.services.sqlite_patient_data import SqlitePatientData

    return SqlitePatientData(
        storage_paths(settings).app_db, runtime, build_nutrition_engine(settings)
    )


PATIENT_DATA_PORTS: dict[str, Callable[[Settings, AppRuntime], PatientDataPort]] = {
    "sqlite": _build_sqlite_patient_data,
    "fake": lambda settings, runtime: FakePatientData(),
}


@dataclass(frozen=True)
class GeneratorInputs:
    """추천 생성기 생성 함수에 넘기는, 앱이 쓰는 두 구현의 인스턴스."""

    patient_data: PatientDataPort
    guideline_search: GuidelineSearch


def _build_agent_generator(settings: Settings, inputs: GeneratorInputs) -> RecommendationGenerator:
    """카드 그래프 생성기. 모델은 대화 모델과 공유하지 않고 따로 만든다(모듈 docstring).

    `_build_real_agent_model`은 호출 시점에 모듈 전역 이름으로 찾는다. 수동 확인 스크립트가 그
    이름을 감싸 측정 콜백을 붙인다.
    """
    from app.recommender.agent_generator import AgentRecommendationGenerator

    return AgentRecommendationGenerator(
        model=_build_real_agent_model(settings, "RECOMMENDER=real"),
        patient_data=inputs.patient_data,
        guideline_search=inputs.guideline_search,
    )


RECOMMENDATION_GENERATORS: dict[
    str, Callable[[Settings, GeneratorInputs], RecommendationGenerator]
] = {
    "fake": lambda settings, inputs: FakeRecommendationGenerator(),
    "real": _build_agent_generator,
}


def _build_fake_agent_model(settings: Settings) -> BaseChatModel:
    """`FAKE_AGENT_TOKEN_DELAY_S` 간격으로 답변 조각을 내는 가짜 채팅 모델을 만든다."""
    from app.recommender.agent.fake_model import FakeChatModel

    return FakeChatModel(token_delay_s=settings.fake_agent_token_delay_s)


def _build_real_agent_model(settings: Settings, setting_label: str = "AGENT=real") -> BaseChatModel:
    """`AGENT_MODEL`의 `ChatAnthropic`을 만든다. 키가 없거나 비면 `ConfigError`.

    `setting_label`은 키 누락 오류 메시지가 가리킬 설정이다(`<setting_label> requires
    ANTHROPIC_API_KEY`).

    `thinking`은 직접 지정하지 않으며 라이브러리가 adaptive thinking을 넣는다. 끄거나 예산을 주면
    API가 400을 낸다. effort는 `output_config.effort`로 실린다.

    `base_url`은 `ANTHROPIC_BASE_URL`로 고정한다(이유는 상수 주석).

    `timeout`에 넣은 값(`AGENT_TURN_TIMEOUT_S`)은 httpx의 connect·read·write·pool 각각의 상한이다.
    스트리밍에서는 조각 사이 무응답 상한이며 요청 전체 상한이 아니다. 실제 상한은 대화 한 턴의
    시간 제한이다. 생성만으로는 네트워크를 쓰지 않는다.
    """
    api_key = _require_anthropic_key(settings, setting_label)

    from langchain_anthropic import ChatAnthropic

    # pyright는 pydantic 필드의 별칭 이름만 인자로 본다. 별칭과 필드는 다음과 같다:
    # `model_name`→`model`, `max_tokens_to_sample`→`max_tokens`, `effort`→`reasoning_effort`,
    # `timeout`→`default_request_timeout`, `stop`→`stop_sequences`, `base_url`→`anthropic_api_url`.
    return ChatAnthropic(
        model_name=settings.agent_model,
        api_key=SecretStr(api_key),
        max_tokens_to_sample=settings.agent_max_tokens,
        effort=settings.agent_effort,
        timeout=settings.agent_turn_timeout_s,
        max_retries=1,
        stop=None,
        base_url=ANTHROPIC_BASE_URL,
    )


AGENT_MODELS: dict[str, Callable[[Settings], BaseChatModel]] = {
    "fake": _build_fake_agent_model,
    "real": _build_real_agent_model,
}


@dataclass(frozen=True)
class Components:
    """앱 시작 시 만든 다섯 계약의 구현과 대화 에이전트의 채팅 모델."""

    intake_estimator: IntakeEstimator
    nutrition_engine: NutritionEngine
    guideline_search: GuidelineSearch
    patient_data: PatientDataPort
    recommendation_generator: RecommendationGenerator
    agent_model: BaseChatModel


def _lookup[F](registry: Mapping[str, F], setting_name: str, settings: Settings) -> F:
    """등록부에서 설정값 이름의 생성 함수를 찾는다. 없으면 `ConfigError`."""
    name = getattr(settings, setting_name)
    factory = registry.get(name)
    if factory is None:
        registered = ", ".join(sorted(registry))
        raise ConfigError(
            f"{setting_name}={name!r}은 등록되지 않은 구현 이름이다 (등록된 이름: {registered})"
        )
    return factory


def _build[T](
    registry: Mapping[str, Callable[[Settings], T]], setting_name: str, settings: Settings
) -> T:
    """등록부에서 설정값 이름의 생성 함수를 찾아 구현을 만든다."""
    return _lookup(registry, setting_name, settings)(settings)


def build_nutrition_engine(settings: Settings) -> NutritionEngine:
    """`NUTRITION_ENGINE` 설정의 판단 알고리즘을 만든다. 시드 적재도 같은 규칙을 쓴다."""
    return _build(NUTRITION_ENGINES, "nutrition_engine", settings)


def build_components(settings: Settings, runtime: AppRuntime) -> Components:
    """설정값으로 다섯 구현과 채팅 모델을 만든다. 등록되지 않은 이름이면 `ConfigError`를 던진다.

    환자 데이터 포트에는 `runtime`을 넘기고, 추천 생성기에는 같은 포트·근거 검색 인스턴스를
    `GeneratorInputs`로 넘긴다. 구현을 만들 때 DB 파일을 열지 않는다.
    """
    port_factory = _lookup(PATIENT_DATA_PORTS, "patient_data", settings)
    generator_factory = _lookup(RECOMMENDATION_GENERATORS, "recommender", settings)
    intake_estimator = _build(INTAKE_ESTIMATORS, "intake_adapter", settings)
    nutrition_engine = build_nutrition_engine(settings)
    guideline_search = _build(GUIDELINE_SEARCHES, "guideline_search", settings)
    patient_data = port_factory(settings, runtime)
    inputs = GeneratorInputs(patient_data=patient_data, guideline_search=guideline_search)
    return Components(
        intake_estimator=intake_estimator,
        nutrition_engine=nutrition_engine,
        guideline_search=guideline_search,
        patient_data=patient_data,
        recommendation_generator=generator_factory(settings, inputs),
        agent_model=_build(AGENT_MODELS, "agent", settings),
    )
