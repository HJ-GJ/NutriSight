"""설정 이름으로 다섯 계약의 구현과 대화 에이전트의 채팅 모델을 만드는 등록부.

계약마다 `이름 → 생성 함수(Settings)` 등록부가 있고, `Settings`의 해당 값으로 구현을 고른다.
`PATIENT_DATA_PORTS`만 생성 함수가 `(Settings, AppRuntime)`을 받는다. `create_app`이 만든 런타임
(버스·태스크·쓰기 실행기·시계)을 포트와 추천 의존성이 함께 쓰게 하기 위해서다(스펙 3.8 등록 경로).

병행 트랙이 실제 구현을 추가하는 방법:

1. 이 모듈에 `def _build_xxx(settings: Settings) -> <계약>` 생성 함수를 만들고, 구현 모듈은
   함수 안에서 import한다. 그 이름이 선택됐을 때만 SDK·색인을 읽게 해, 다른 구현으로 띄우거나
   테스트를 수집할 때 무거운 의존성이 로드되거나 미설치로 import가 깨지지 않게 한다.

       def _build_vlm_estimator(settings: Settings) -> IntakeEstimator:
           from app.intake.vlm import VlmEstimator  # 선택됐을 때만 로드

           return VlmEstimator(...)

2. 아래 해당 등록부에 이름으로 추가한다. 예: `"vlm": _build_vlm_estimator`
3. 환경 변수(또는 `backend/.env`)로 고른다. 예: `INTAKE_ADAPTER=vlm`

외부 SDK·파일 읽기가 없는 순수 모듈(Fake 구현, 기본 판단 알고리즘인 규칙 기반 `rule`)은 1번의
예외로 모듈 상단에서 import한다. 기본 환자 데이터 포트 `sqlite`는 1번 규칙대로 함수 안에서
import한다. 채팅 모델의 두 생성 함수도 함수 안에서 import한다. `real`의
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

테스트는 `monkeypatch.setitem(wiring.<등록부>, "alt", factory)`로 등록해 자동 복원한다.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from dotenv import dotenv_values
from pydantic import SecretStr

from app.config import BACKEND_ENV_FILE, ConfigError, Settings, storage_paths
from app.intake.fake import FakeEstimator, FakeScenario
from app.intake.types import IntakeEstimator
from app.nutrition.engine import RuleBasedNutritionEngine
from app.nutrition.fake import FakeNutritionEngine
from app.nutrition.types import NutritionEngine
from app.recommender.fake_generator import FakeRecommendationGenerator
from app.recommender.fake_guideline import FakeGuidelineSearch
from app.recommender.generator_types import RecommendationGenerator
from app.recommender.guideline_types import GuidelineSearch
from app.services.fake_patient_data import FakePatientData
from app.services.ports import PatientDataPort
from app.services.runtime import AppRuntime

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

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
    api_key = _require_anthropic_key(settings, "INTAKE_ADAPTER=claude")

    from anthropic import AsyncAnthropic

    from app.intake.claude_estimator import ClaudeIntakeEstimator

    image_root = storage_paths(settings).photos_dir.resolve()
    client = AsyncAnthropic(
        api_key=api_key,
        base_url=ANTHROPIC_BASE_URL,
        timeout=60.0,
        max_retries=0,
    )
    return ClaudeIntakeEstimator(client=client, allowed_image_root=image_root)


def _read_rag_env(name: str, default: str = "") -> str:
    """환경 변수 우선, 없으면 `backend/.env`에서 RAG 전용 설정값을 읽는다."""
    env_val = os.getenv(name)
    if env_val is not None and env_val.strip():
        return env_val.strip()
    if BACKEND_ENV_FILE.exists():
        val = dotenv_values(BACKEND_ENV_FILE).get(name)
        if val and val.strip():
            return val.strip()
    return default


def _resolve_rag_path(raw: str, *, anchor: Path) -> str:
    """상대 경로 RAG 설정을 실행 위치(CWD) 또는 기준 디렉터리(`anchor`) 기준으로 해석한다."""
    candidate = Path(raw).expanduser()
    if candidate.is_absolute() or candidate.exists():
        return str(candidate)
    anchored = anchor / candidate
    if anchored.exists():
        return str(anchored)
    return str(candidate)


def _build_chroma_search(_settings: Settings) -> GuidelineSearch:
    """`GUIDELINE_SEARCH=chroma` 선택 시에만 Chroma·OpenAI SDK와 색인을 지연 로드한다."""
    from app.recommender.chroma_search import (
        DEFAULT_EMBEDDING_MODEL,
        DEFAULT_MIN_RELEVANCE_SCORE,
        ChromaGuidelineSearch,
        OpenAIEmbeddingBackend,
    )
    from app.recommender.rag_sources import DEFAULT_CHROMA_DIR

    model = _read_rag_env("RAG_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL)
    persist_dir = _resolve_rag_path(
        _read_rag_env("RAG_CHROMA_DIR", str(DEFAULT_CHROMA_DIR)),
        anchor=BACKEND_ENV_FILE.parent,
    )
    min_score = float(_read_rag_env("RAG_MIN_RELEVANCE_SCORE", str(DEFAULT_MIN_RELEVANCE_SCORE)))
    api_key = _read_rag_env("OPENAI_API_KEY")
    base_url = _read_rag_env("OPENAI_BASE_URL") or None
    backend = OpenAIEmbeddingBackend(api_key=api_key, model=model, base_url=base_url)
    return ChromaGuidelineSearch(
        persist_dir=persist_dir,
        embedding_backend=backend,
        embedding_model=model,
        min_relevance_score=min_score,
    )


def _build_bm25_search(_settings: Settings) -> GuidelineSearch:
    """`GUIDELINE_SEARCH=bm25` 선택 시에만 승인 원문에서 로컬 BM25 색인을 구성한다."""
    from app.recommender.bm25_search import Bm25GuidelineSearch
    from app.recommender.rag_sources import DEFAULT_MANIFEST_PATH, DEFAULT_SOURCES_DIR

    sources_dir = _resolve_rag_path(
        _read_rag_env("RAG_SOURCES_DIR", str(DEFAULT_SOURCES_DIR)),
        anchor=BACKEND_ENV_FILE.parent.parent,
    )
    manifest_path = _resolve_rag_path(
        _read_rag_env("RAG_MANIFEST_PATH", str(DEFAULT_MANIFEST_PATH)),
        anchor=BACKEND_ENV_FILE.parent,
    )
    try:
        min_score = float(_read_rag_env("RAG_BM25_MIN_SCORE", "0.0"))
        return Bm25GuidelineSearch.from_sources_dir(
            sources_dir,
            manifest_path=manifest_path,
            min_score=min_score,
        )
    except (ValueError, OSError) as exc:
        raise ConfigError(f"GUIDELINE_SEARCH=bm25 초기화 실패: {exc}") from exc


def _build_hybrid_search(settings: Settings) -> GuidelineSearch:
    """`GUIDELINE_SEARCH=hybrid` 선택 시에만 BM25 + Chroma RRF 하이브리드 검색기를 지연 로드한다."""
    from app.recommender.hybrid_search import (
        DEFAULT_CANDIDATE_K,
        DEFAULT_RRF_K,
        HybridGuidelineSearch,
    )

    candidate_k = int(_read_rag_env("RAG_HYBRID_CANDIDATE_K", str(DEFAULT_CANDIDATE_K)))
    rrf_k = int(_read_rag_env("RAG_HYBRID_RRF_K", str(DEFAULT_RRF_K)))
    return HybridGuidelineSearch(
        bm25_search=_build_bm25_search(settings),
        dense_search=_build_chroma_search(settings),
        candidate_k=candidate_k,
        rrf_k=rrf_k,
    )


def _build_hybrid_rerank_search(settings: Settings) -> GuidelineSearch:
    """`GUIDELINE_SEARCH=hybrid_rerank` 선택 시 하이브리드 + 로컬 ONNX BGE Reranker를 구성한다."""
    from app.recommender.reranker import (
        DEFAULT_BGE_ONNX_DIR,
        DEFAULT_MAX_TOKENS,
        DEFAULT_RERANK_CANDIDATES,
        OnnxBgeReranker,
        RerankedGuidelineSearch,
    )

    model_dir = _read_rag_env("RAG_RERANK_MODEL_DIR", str(DEFAULT_BGE_ONNX_DIR))
    max_tokens = int(_read_rag_env("RAG_RERANK_MAX_TOKENS", str(DEFAULT_MAX_TOKENS)))
    top_n = int(_read_rag_env("RAG_RERANK_TOP_N", str(DEFAULT_RERANK_CANDIDATES)))
    reranker = OnnxBgeReranker(model_dir=model_dir, max_tokens=max_tokens)
    return RerankedGuidelineSearch(
        base_search=_build_hybrid_search(settings),
        reranker=reranker,
        rerank_top_n=top_n,
    )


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


def _build_agent_recommender(settings: Settings) -> RecommendationGenerator:
    """`RECOMMENDER=agent` 선택 시 기존 `build_card_agent` 기반 생성기를 만든다."""
    from app.recommender.agent.card_generator import AgentRecommendationGenerator

    return AgentRecommendationGenerator(
        model=_build(AGENT_MODELS, "agent", settings),
        guideline_search=_build(GUIDELINE_SEARCHES, "guideline_search", settings),
    )


RECOMMENDATION_GENERATORS: dict[str, Callable[[Settings], RecommendationGenerator]] = {
    "fake": lambda settings: FakeRecommendationGenerator(),
    "agent": _build_agent_recommender,
}


def _build_fake_agent_model(settings: Settings) -> BaseChatModel:
    """`FAKE_AGENT_TOKEN_DELAY_S` 간격으로 답변 조각을 내는 가짜 채팅 모델을 만든다."""
    from app.recommender.agent.fake_model import FakeChatModel

    return FakeChatModel(token_delay_s=settings.fake_agent_token_delay_s)


def _build_real_agent_model(settings: Settings) -> BaseChatModel:
    """`AGENT_MODEL`의 `ChatAnthropic`을 만든다. 키가 없거나 비면 `ConfigError`.

    `thinking`은 직접 지정하지 않으며 라이브러리가 adaptive thinking을 넣는다. 끄거나 예산을 주면
    API가 400을 낸다. effort는 `output_config.effort`로 실린다.

    `base_url`은 `ANTHROPIC_BASE_URL`로 고정한다(이유는 상수 주석).

    `timeout`에 넣은 값(`AGENT_TURN_TIMEOUT_S`)은 httpx의 connect·read·write·pool 각각의 상한이다.
    스트리밍에서는 조각 사이 무응답 상한이며 요청 전체 상한이 아니다. 실제 상한은 대화 한 턴의
    시간 제한이다. 생성만으로는 네트워크를 쓰지 않는다.
    """
    api_key = _require_anthropic_key(settings, "AGENT=real")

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

    환자 데이터 포트에는 `runtime`을 넘긴다. 구현을 만들 때 DB 파일을 열지 않는다.
    """
    port_factory = _lookup(PATIENT_DATA_PORTS, "patient_data", settings)
    guideline_search = _build(GUIDELINE_SEARCHES, "guideline_search", settings)
    agent_model = _build(AGENT_MODELS, "agent", settings)
    rec_factory = _lookup(RECOMMENDATION_GENERATORS, "recommender", settings)
    if rec_factory is _build_agent_recommender:
        from app.recommender.agent.card_generator import AgentRecommendationGenerator

        recommendation_generator: RecommendationGenerator = AgentRecommendationGenerator(
            model=agent_model,
            guideline_search=guideline_search,
        )
    else:
        recommendation_generator = rec_factory(settings)
    return Components(
        intake_estimator=_build(INTAKE_ESTIMATORS, "intake_adapter", settings),
        nutrition_engine=build_nutrition_engine(settings),
        guideline_search=guideline_search,
        patient_data=port_factory(settings, runtime),
        recommendation_generator=recommendation_generator,
        agent_model=agent_model,
    )
