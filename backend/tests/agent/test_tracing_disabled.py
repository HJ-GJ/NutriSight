"""셸에 LangSmith 추적이 켜져 있어도 `tests/agent`의 그래프는 추적하지 않는다."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from langsmith.utils import get_env_var, tracing_is_enabled

from tests.agent.conftest import TRACING_ENV_NAMES, disable_tracing


def test_autouse_fixture_turns_tracing_env_off() -> None:
    assert {name: os.environ.get(name) for name in TRACING_ENV_NAMES} == dict.fromkeys(
        TRACING_ENV_NAMES, "false"
    )


def _enable_only(patch: pytest.MonkeyPatch, env_name: str) -> None:
    """추적 변수를 모두 지우고 `env_name`만 켠 뒤, 캐시를 비워 켜진 값을 다시 읽게 한다."""
    for name in TRACING_ENV_NAMES:
        patch.delenv(name, raising=False)
    patch.setenv(env_name, "true")
    get_env_var.cache_clear()


@pytest.mark.parametrize("env_name", TRACING_ENV_NAMES)
def test_disable_tracing_overrides_enabled_env_and_cached_value(
    monkeypatch: pytest.MonkeyPatch, env_name: str
) -> None:
    _enable_only(monkeypatch, env_name)
    assert tracing_is_enabled() is True  # 켜진 값이 캐시에 남는다

    disable_tracing(monkeypatch)

    assert tracing_is_enabled() is False


@pytest.fixture(scope="module")
def enabled_tracing_cached() -> Iterator[None]:
    """함수 범위 autouse fixture보다 먼저, 추적이 켜진 값을 `get_env_var` 캐시에 채운다."""
    with pytest.MonkeyPatch.context() as patch:
        _enable_only(patch, "LANGSMITH_TRACING")
        assert tracing_is_enabled() is True
        yield
    get_env_var.cache_clear()


def test_autouse_fixture_discards_enabled_value_already_cached(
    enabled_tracing_cached: None,
) -> None:
    assert tracing_is_enabled() is False
