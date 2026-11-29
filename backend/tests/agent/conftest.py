"""대화 에이전트 테스트 공통 설정.

LangChain은 실행마다 LangSmith 추적 여부를 환경 변수로 정한다. 개발자 셸에 추적이 켜져 있어도
테스트가 대화 내용을 외부로 보내지 않게 끈다.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from langsmith.utils import get_env_var

# `langsmith.utils.tracing_is_enabled`가 읽는 이름 전체(네임스페이스 2개 × 변수 2개).
TRACING_ENV_NAMES: tuple[str, ...] = (
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING_V2",
    "LANGSMITH_TRACING",
    "LANGCHAIN_TRACING",
)


def disable_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    """추적 환경 변수를 끄고, 먼저 읽혀 캐시된 값(`get_env_var`의 `lru_cache`)을 버린다."""
    for name in TRACING_ENV_NAMES:
        monkeypatch.setenv(name, "false")
    get_env_var.cache_clear()


@pytest.fixture(autouse=True)
def tracing_disabled(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """`tests/agent`의 모든 테스트에서 추적을 끈다. 끝나면 캐시를 비워 원래 값을 다시 읽게 한다."""
    disable_tracing(monkeypatch)
    yield
    get_env_var.cache_clear()
