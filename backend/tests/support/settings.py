"""실제 채팅 모델 설정을 만드는 테스트 도우미.

`test_wiring.py`와 `tests/agent/payloads.py`가 함께 쓴다.
"""

from __future__ import annotations

from app.config import Settings


def real_agent_settings(**overrides: object) -> Settings:
    """`AGENT=real`과 가짜 키를 넣은 설정. 나머지는 기본값이다. dotenv는 읽지 않는다."""
    return Settings(
        _env_file=None,
        **{"agent": "real", "anthropic_api_key": "sk-test-not-real", **overrides},
    )
