"""앱 lifespan을 테스트 루프에서 직접 돌리는 도우미 (종료 정책·체크포인터 수명 테스트 공용).

종료 순서를 한 루프 안에서 결정적으로 보기 위해 lifespan 컨텍스트(`app.router.lifespan_context`)를
직접 연다. fixture(`app_db`, `running`)는 쓰는 테스트 모듈이 이름 그대로 import한다.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path

import pytest
from fastapi import FastAPI

from app.config import Settings, storage_paths
from app.services.chat import CheckpointerSlot
from app.storage.app_lock import AppLock
from tests.conftest import install_app_db
from tests.services.generation import TIMEOUT
from tests.storage.demo import DEMO


@pytest.fixture
def app_db(monkeypatch: pytest.MonkeyPatch, isolated_var_dir: Path, seeded_db: Path) -> Path:
    """`DEMO_DATE`를 시연일로 고정하고 시드 DB를 `VAR_DIR/app.db`로 복사한다."""
    monkeypatch.setenv("DEMO_DATE", DEMO.isoformat())
    return install_app_db(isolated_var_dir, seeded_db)


def lifespan_cm(app: FastAPI) -> AbstractAsyncContextManager[None]:
    return app.router.lifespan_context(app)


async def start_fails(app: FastAPI) -> None:
    """시작만 한다. 시작이 실패해야 하는 테스트에서 `pytest.raises` 안에서 부른다."""
    await lifespan_cm(app).__aenter__()


class Running:
    """`__aenter__`·`__aexit__`를 나눠 부르는 lifespan. 종료는 한 번만 한다."""

    def __init__(self, app: FastAPI) -> None:
        self._cm = lifespan_cm(app)
        self._started = False
        self._stopped = False

    async def start(self) -> None:
        await self._cm.__aenter__()
        self._started = True

    def stop(self) -> Awaitable[bool | None]:
        """종료 코루틴을 돌려준다. 부르는 순간 종료한 것으로 표시해 정리에서 다시 닫지 않는다."""
        if not self._started or self._stopped:
            return asyncio.sleep(0)
        self._stopped = True
        return self._cm.__aexit__(None, None, None)


@pytest.fixture
async def running() -> AsyncIterator[list[Running]]:
    """테스트가 만든 `Running`을 모은다. 테스트가 중간에 실패해도 닫지 않은 것을 닫는다."""
    started: list[Running] = []
    yield started
    for item in started:
        await asyncio.wait_for(item.stop(), TIMEOUT * 2)


async def start_app(app: FastAPI, running: list[Running]) -> Running:
    item = Running(app)
    running.append(item)
    await item.start()
    return item


def record_lock_release(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, on_release: Callable[[], None]
) -> None:
    """이 앱의 잠금을 놓기 직전에 `on_release`를 부른다.

    lifespan은 시작 때 잡은 잠금의 `release`를 정리 대상으로 묶으므로 시작 전에 부른다.
    """
    real_release = AppLock.release

    def recording_release(self: AppLock) -> None:
        if self._fd is not None and self._path == storage_paths(settings).app_lock:
            on_release()
        real_release(self)

    monkeypatch.setattr(AppLock, "release", recording_release)


def record_checkpointer_close(
    slot: CheckpointerSlot, monkeypatch: pytest.MonkeyPatch, on_close: Callable[[], None]
) -> None:
    """열린 체크포인터의 연결을 닫기 직전에 `on_close`를 부른다. lifespan 시작 뒤에 부른다."""
    conn = slot.get().conn  # type: ignore[attr-defined]
    real_close = conn.close

    async def recording_close() -> None:
        on_close()
        await real_close()

    monkeypatch.setattr(conn, "close", recording_close)
