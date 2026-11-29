"""설정 이름으로 구현을 고르고 `create_app()`이 `app.state`에 연결하는지 검증한다."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import ClassVar

import pytest

from app import wiring
from app.config import ConfigError, Settings, storage_paths
from app.intake.fake import FakeEstimator, FakeScenario
from app.intake.types import EstimationError, EstimationRequest, SlotSpec
from app.main import create_app
from app.nutrition.engine import RuleBasedNutritionEngine
from app.nutrition.fake import FakeNutritionEngine
from app.nutrition.types import NutritionEngine
from app.recommender.agent.fake_model import FakeChatModel
from app.recommender.fake_generator import FakeRecommendationGenerator
from app.recommender.fake_guideline import FakeGuidelineSearch
from app.services import sqlite_patient_data
from app.services.fake_patient_data import FakePatientData
from app.services.generation import PatientLocks
from app.services.runtime import AppRuntime
from app.services.sqlite_patient_data import SqlitePatientData
from tests.support.settings import real_agent_settings

# (설정 필드, app.state 속성, 등록부 이름)
CONTRACTS: tuple[tuple[str, str, str], ...] = (
    ("intake_adapter", "intake_estimator", "INTAKE_ESTIMATORS"),
    ("nutrition_engine", "nutrition_engine", "NUTRITION_ENGINES"),
    ("guideline_search", "guideline_search", "GUIDELINE_SEARCHES"),
    ("patient_data", "patient_data", "PATIENT_DATA_PORTS"),
    ("recommender", "recommendation_generator", "RECOMMENDATION_GENERATORS"),
)
CONTRACT_IDS = [setting for setting, *_ in CONTRACTS]
# 생성 함수가 `(settings)`만 받는 등록부. `PATIENT_DATA_PORTS`는 `(settings, runtime)`을 받는다.
SETTINGS_ONLY_CONTRACTS = tuple(c for c in CONTRACTS if c[2] != "PATIENT_DATA_PORTS")


def test_default_settings_put_default_implementations_on_app_state(
    clean_settings_env: pytest.MonkeyPatch,
) -> None:
    app = create_app(Settings(_env_file=None))

    assert isinstance(app.state.intake_estimator, FakeEstimator)
    assert isinstance(app.state.nutrition_engine, RuleBasedNutritionEngine)
    assert isinstance(app.state.guideline_search, FakeGuidelineSearch)
    assert isinstance(app.state.patient_data, SqlitePatientData)
    assert isinstance(app.state.recommendation_generator, FakeRecommendationGenerator)
    assert app.state.intake_estimator.delay_s == pytest.approx(2.0)


def test_fake_patient_data_stays_registered() -> None:
    app = create_app(Settings(_env_file=None, patient_data="fake"))

    assert isinstance(app.state.patient_data, FakePatientData)


PortArgs = tuple[Path, AppRuntime, NutritionEngine]


class SpyPort(SqlitePatientData):
    """생성 인자를 `calls`에 기록하는 SQLite 포트. `spy_port`가 테스트마다 `calls`를 바꾼다."""

    calls: ClassVar[list[PortArgs]] = []

    def __init__(self, db_path: Path, runtime: AppRuntime, engine: NutritionEngine) -> None:
        type(self).calls.append((db_path, runtime, engine))
        super().__init__(db_path, runtime, engine)


@pytest.fixture
def spy_port(monkeypatch: pytest.MonkeyPatch) -> list[PortArgs]:
    """`sqlite` 포트 생성을 `SpyPort`로 바꾸고 생성 인자 기록을 돌려준다."""
    calls: list[PortArgs] = []
    monkeypatch.setattr(SpyPort, "calls", calls)
    monkeypatch.setattr(sqlite_patient_data, "SqlitePatientData", SpyPort)
    return calls


def test_sqlite_port_uses_app_runtime_and_app_db(
    spy_port: list[PortArgs], isolated_var_dir: Path
) -> None:
    settings = Settings(_env_file=None)

    app = create_app(settings)

    assert isinstance(app.state.patient_data, SpyPort)
    [(db_path, runtime, engine)] = spy_port
    assert db_path == storage_paths(settings).app_db
    assert runtime is app.state.runtime
    assert isinstance(engine, FakeNutritionEngine)
    assert not isolated_var_dir.exists()


def test_sqlite_port_receives_engine_selected_by_setting(
    monkeypatch: pytest.MonkeyPatch, spy_port: list[PortArgs]
) -> None:
    built: list[FakeNutritionEngine] = []

    def alt_engine(settings: Settings) -> FakeNutritionEngine:
        engine = FakeNutritionEngine()
        built.append(engine)
        return engine

    monkeypatch.setitem(wiring.NUTRITION_ENGINES, "alt", alt_engine)

    app = create_app(Settings(_env_file=None, nutrition_engine="alt"))

    # 포트용 1번, `app.state`용 1번. 두 인스턴스는 공유하지 않는다(엔진은 상태가 없다는 전제).
    assert len(built) == 2
    [(_, _, port_engine)] = spy_port
    assert any(port_engine is engine for engine in built)
    assert any(app.state.nutrition_engine is engine for engine in built)


def test_nutrition_engines_register_fake_and_rule() -> None:
    assert {"fake", "rule"} <= set(wiring.NUTRITION_ENGINES)


def test_rule_engine_is_used_by_every_consumer(spy_port: list[PortArgs]) -> None:
    """앱 안의 사용처 4곳. 시드 `build_engine`은 `tests/storage/test_seed.py`가 검증한다."""
    app = create_app(Settings(_env_file=None, nutrition_engine="rule"))

    engine = app.state.nutrition_engine
    assert isinstance(engine, RuleBasedNutritionEngine)
    [(_, _, port_engine)] = spy_port
    assert isinstance(port_engine, RuleBasedNutritionEngine)
    assert app.state.recommendation_deps.engine is engine
    # 분석 작업자는 의존성을 공개하지 않아 내부 속성을 읽는다.
    assert app.state.intake_runner._deps.engine is engine


def test_runtime_is_shared_by_bus_and_recommendation_deps() -> None:
    settings = Settings(_env_file=None, recommendation_timeout_s=7.5)

    app = create_app(settings)

    runtime = app.state.runtime
    deps = app.state.recommendation_deps
    assert isinstance(runtime, AppRuntime)
    assert app.state.event_bus is runtime.bus
    assert runtime.writer.db_path == storage_paths(settings).app_db
    assert deps.runtime is runtime
    assert deps.generator is app.state.recommendation_generator
    assert deps.engine is app.state.nutrition_engine
    assert deps.db_path == storage_paths(settings).app_db
    assert isinstance(deps.locks, PatientLocks)
    assert deps.timeout_s == pytest.approx(7.5)


def test_each_app_gets_its_own_runtime() -> None:
    settings = Settings(_env_file=None)

    first = create_app(settings)
    second = create_app(settings)

    assert first.state.runtime is not second.state.runtime


def test_fake_intake_delay_follows_settings() -> None:
    app = create_app(Settings(_env_file=None, fake_intake_delay_s=0.25))

    assert app.state.intake_estimator.delay_s == pytest.approx(0.25)


def test_create_app_without_settings_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_INTAKE_DELAY_S", "0.75")

    app = create_app()

    assert app.state.intake_estimator.delay_s == pytest.approx(0.75)


@pytest.mark.parametrize(
    ("setting", "state_attr", "registry_name"),
    SETTINGS_ONLY_CONTRACTS,
    ids=[setting for setting, *_ in SETTINGS_ONLY_CONTRACTS],
)
def test_registered_alternative_is_selected_by_name(
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
    state_attr: str,
    registry_name: str,
) -> None:
    alternative = object()
    received: list[Settings] = []

    def factory(settings: Settings) -> object:
        received.append(settings)
        return alternative

    monkeypatch.setitem(getattr(wiring, registry_name), "alt", factory)
    # `sqlite` 포트는 판단 알고리즘을 따로 만들므로(스펙 3.8) `fake` 포트로 호출 횟수를 분리한다.
    settings = Settings(_env_file=None, **{"patient_data": "fake", setting: "alt"})

    app = create_app(settings)

    assert getattr(app.state, state_attr) is alternative
    assert received == [settings]


def test_registered_patient_data_alternative_receives_app_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alternative = object()
    received: list[tuple[Settings, AppRuntime]] = []

    def factory(settings: Settings, runtime: AppRuntime) -> object:
        received.append((settings, runtime))
        return alternative

    monkeypatch.setitem(wiring.PATIENT_DATA_PORTS, "alt", factory)
    settings = Settings(_env_file=None, patient_data="alt")

    app = create_app(settings)

    assert app.state.patient_data is alternative
    [(got_settings, got_runtime)] = received
    assert got_settings == settings
    assert got_runtime is app.state.runtime


def test_generator_alternative_is_used_by_recommendation_deps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alternative = FakeRecommendationGenerator(fail=True)
    monkeypatch.setitem(wiring.RECOMMENDATION_GENERATORS, "alt", lambda settings: alternative)

    app = create_app(Settings(_env_file=None, recommender="alt"))

    assert app.state.recommendation_deps.generator is alternative


@pytest.mark.parametrize("setting", [*CONTRACT_IDS, "agent"])
def test_unregistered_name_raises_config_error(setting: str) -> None:
    settings = Settings(_env_file=None, **{setting: "missing"})

    with pytest.raises(ConfigError) as excinfo:
        create_app(settings)

    message = str(excinfo.value)
    assert setting in message
    assert "missing" in message


def _request(meal_order_id: str) -> EstimationRequest:
    """칸 하나짜리 추정 요청. Fake 추정기는 사진 파일을 읽지 않는다."""
    return EstimationRequest(
        meal_order_id=meal_order_id,
        baseline_image=Path("baseline.jpg"),
        post_image=Path("post.jpg"),
        slots=(SlotSpec(slot_id="slot_1", menu_name="밥", served_g=210.0, position="왼쪽 위"),),
    )


def test_fake_intake_scenarios_are_passed_to_fake_estimator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_INTAKE_SCENARIOS", '{"o1":"error"}')
    monkeypatch.setenv("FAKE_INTAKE_DELAY_S", "0")

    app = create_app()

    estimator = app.state.intake_estimator
    assert isinstance(estimator, FakeEstimator)
    with pytest.raises(EstimationError):
        asyncio.run(estimator.estimate(_request("o1")))
    result = asyncio.run(estimator.estimate(_request("o2")))
    assert result.meal_order_id == "o2"
    assert result.raw_response == FakeScenario.SUCCESS


def test_unknown_fake_intake_scenario_raises_config_error() -> None:
    settings = Settings(_env_file=None, fake_intake_scenarios={"o1": "bogus"})

    with pytest.raises(ConfigError, match="bogus"):
        wiring.build_components(settings, AppRuntime.create(storage_paths(settings).app_db))


def test_unknown_fake_intake_scenario_from_env_raises_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_INTAKE_SCENARIOS", '{"o1":"bogus"}')

    with pytest.raises(ConfigError, match="FAKE_INTAKE_SCENARIOS"):
        create_app()


def test_agent_models_register_fake_and_real() -> None:
    assert set(wiring.AGENT_MODELS) == {"fake", "real"}


def test_fake_agent_token_delay_follows_settings() -> None:
    model = wiring.AGENT_MODELS["fake"](Settings(_env_file=None, fake_agent_token_delay_s=0.5))

    assert isinstance(model, FakeChatModel)
    assert model.token_delay_s == pytest.approx(0.5)


def test_registered_agent_model_alternative_is_selected_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alternative = FakeChatModel(token_delay_s=0.0)
    received: list[Settings] = []

    def factory(settings: Settings) -> FakeChatModel:
        received.append(settings)
        return alternative

    monkeypatch.setitem(wiring.AGENT_MODELS, "alt", factory)
    settings = Settings(_env_file=None, agent="alt")

    # 기본 `sqlite` 포트는 생성 때 DB 파일을 열지 않는다.
    components = wiring.build_components(
        settings, AppRuntime.create(storage_paths(settings).app_db)
    )

    assert components.agent_model is alternative
    assert received == [settings]


def test_create_app_rejects_real_agent_without_api_key() -> None:
    with pytest.raises(ConfigError, match=r"^AGENT=real requires ANTHROPIC_API_KEY$"):
        create_app(real_agent_settings(anthropic_api_key=None))


@pytest.mark.parametrize("api_key", ["", "   "])
def test_real_agent_with_blank_api_key_raises_config_error(api_key: str) -> None:
    with pytest.raises(ConfigError, match=r"^AGENT=real requires ANTHROPIC_API_KEY$"):
        wiring.AGENT_MODELS["real"](real_agent_settings(anthropic_api_key=api_key))


def test_real_agent_builds_chat_anthropic_from_settings() -> None:
    from langchain_anthropic import ChatAnthropic

    settings = real_agent_settings(
        anthropic_api_key="  sk-test-not-real  ",
        agent_model="claude-test-model",
        agent_effort="low",
        agent_max_tokens=1234,
        agent_turn_timeout_s=45.0,
    )

    model = wiring.AGENT_MODELS["real"](settings)

    assert isinstance(model, ChatAnthropic)
    assert model.model == "claude-test-model"
    assert model.anthropic_api_key.get_secret_value() == "sk-test-not-real"
    assert model.max_tokens == 1234
    assert model.reasoning_effort == "low"
    assert model.thinking is None
    assert model.default_request_timeout == pytest.approx(45.0)
    assert model.max_retries == 1


def test_real_agent_pins_anthropic_base_url_regardless_of_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_anthropic import ChatAnthropic

    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://base-url.invalid")
    monkeypatch.setenv("ANTHROPIC_API_URL", "https://api-url.invalid")
    monkeypatch.setenv("LANGSMITH_GATEWAY", "https://gateway.invalid")

    model = wiring.AGENT_MODELS["real"](real_agent_settings())

    assert isinstance(model, ChatAnthropic)
    assert model.anthropic_api_url == "https://api.anthropic.com"
    # `_async_client`는 비공개 속성이다. 키가 실제로 갈 호스트를 보려고 쓴다(네트워크 호출 없음).
    assert str(model._async_client.base_url).rstrip("/") == "https://api.anthropic.com"


@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_real_agent_request_payload_carries_effort_and_adaptive_thinking(effort: str) -> None:
    from langchain_anthropic import ChatAnthropic
    from langchain_core.messages import HumanMessage

    model = wiring.AGENT_MODELS["real"](real_agent_settings(agent_effort=effort))
    assert isinstance(model, ChatAnthropic)
    assert model.model == "claude-opus-5-5"

    # `_get_request_payload`는 langchain-anthropic의 비공개 메서드다. 네트워크 없이 요청 본문을
    # 보려고 쓴다. 라이브러리 버전을 올려 이름·형태가 바뀌면 이 테스트를 함께 고친다.
    payload = model._get_request_payload([HumanMessage("안녕하세요")])

    assert payload["output_config"]["effort"] == effort
    assert payload["thinking"]["type"] == "adaptive"
    assert "budget_tokens" not in payload["thinking"]
    assert payload["max_tokens"] == 8000


def test_importing_app_main_does_not_load_langchain_anthropic(
    clean_settings_env: pytest.MonkeyPatch,
) -> None:
    # `clean_settings_env`가 `AGENT`를 지운 환경(기본값 `fake`)을 하위 프로세스가 물려받는다.
    # 하위 프로세스는 conftest를 거치지 않으므로 `app.main` import 전에 dotenv 읽기를 꺼
    # `backend/.env`를 막는다.
    code = (
        "import sys\n"
        "from app.config import Settings\n"
        "Settings.model_config['env_file'] = None\n"
        "assert Settings.model_config.get('env_file') is None, 'dotenv must be disabled'\n"
        "import app.main\n"
        "assert 'langchain_anthropic' not in sys.modules\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(wiring.__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
