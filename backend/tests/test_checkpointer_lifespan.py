"""대화 체크포인터 수명 테스트 (대화 스펙 3.6 "체크포인터 수명", 계획 D5).

lifespan이 `ensure_storage` 뒤에 `AsyncSqliteSaver`를 열고, 정리는 런타임 종료(대화 턴 취소 포함)
→ 체크포인터 닫기 → 잠금 해제 순서인지 본다. 런타임 종료가 실패하는 경우는
`tests/test_shutdown.py`의 정리 실패 테스트가 함께 본다. 기다림은 모두 `TIMEOUT` 상한을 둔다.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI

from app import wiring
from app.config import Settings, storage_paths
from app.main import create_app
from app.services import threads as thread_service
from app.services.chat import CheckpointerSlot, start_turn
from tests.app_lock import assert_lock_free
from tests.lifespan_support import (
    Running,
    lifespan_cm,
    record_checkpointer_close,
    record_lock_release,
    start_app,
    start_fails,
)
from tests.lifespan_support import app_db as app_db  # fixture 재사용
from tests.lifespan_support import running as running  # fixture 재사용
from tests.services.chat_turn_support import HangingModel, collect
from tests.services.generation import PATIENT, TIMEOUT, wait_set

HANGING = "hanging"


def _record_runtime_close(app: FastAPI, monkeypatch: pytest.MonkeyPatch, order: list[str]) -> None:
    """런타임 종료의 마지막 단계(쓰기 실행기 종료)가 끝난 순간을 `order`에 남긴다."""
    writer = app.state.runtime.writer
    real_shutdown = writer.shutdown

    def recording_shutdown() -> None:
        real_shutdown()
        order.append("runtime")

    monkeypatch.setattr(writer, "shutdown", recording_shutdown)


async def test_checkpointer_is_open_while_running_and_cleared_after_stop(app_db: Path) -> None:
    settings = Settings()
    app = create_app(settings)
    slot: CheckpointerSlot = app.state.chat_deps.checkpointer

    with pytest.raises(RuntimeError):
        slot.get()
    async with lifespan_cm(app):
        saver = slot.get()
        assert await saver.aget_tuple({"configurable": {"thread_id": "thr_none"}}) is None
        assert storage_paths(settings).checkpoints_db.exists()

    with pytest.raises(RuntimeError):
        slot.get()


async def test_shutdown_order_is_runtime_then_checkpointer_then_lock(
    app_db: Path, monkeypatch: pytest.MonkeyPatch, running: list[Running]
) -> None:
    settings = Settings()
    app = create_app(settings)
    order: list[str] = []
    record_lock_release(monkeypatch, settings, lambda: order.append("lock"))
    lifespan = await start_app(app, running)
    _record_runtime_close(app, monkeypatch, order)
    slot = app.state.chat_deps.checkpointer
    record_checkpointer_close(slot, monkeypatch, lambda: order.append("checkpointer"))

    await asyncio.wait_for(lifespan.stop(), TIMEOUT)

    assert order == ["runtime", "checkpointer", "lock"]
    assert_lock_free(settings)


async def test_checkpointer_open_failure_closes_runtime_and_releases_lock(app_db: Path) -> None:
    settings = Settings()
    # 체크포인트 파일 자리에 디렉토리가 있으면 SQLite가 열지 못한다.
    storage_paths(settings).checkpoints_db.mkdir()
    app = create_app(settings)

    with pytest.raises(sqlite3.OperationalError):
        await start_fails(app)

    assert app.state.runtime.closed
    assert_lock_free(settings)
    with pytest.raises(RuntimeError):
        app.state.chat_deps.checkpointer.get()


async def test_shutdown_cancels_running_turn_before_closing_checkpointer(
    app_db: Path, monkeypatch: pytest.MonkeyPatch, running: list[Running]
) -> None:
    model = HangingModel()
    monkeypatch.setitem(wiring.AGENT_MODELS, HANGING, lambda settings: model)
    settings = Settings(agent=HANGING)
    app = create_app(settings)
    lifespan = await start_app(app, running)
    deps = app.state.chat_deps
    runtime = app.state.runtime
    thread = await runtime.writer.run_write(
        lambda conn: thread_service.create_thread(conn, PATIENT, runtime.clock.now())
    )
    # 체크포인터가 닫히는 순간 남아 있던 앱 소유 태스크(대화 턴 포함)를 기록한다.
    tasks_at_close: list[frozenset[asyncio.Task[object]]] = []
    record_checkpointer_close(
        deps.checkpointer, monkeypatch, lambda: tasks_at_close.append(runtime.tasks.tasks)
    )
    channel = start_turn(deps, patient_id=PATIENT, thread_id=thread.thread_id, question="섭취는?")
    await wait_set(model.entered)

    await asyncio.wait_for(lifespan.stop(), TIMEOUT)

    events = await collect(channel)
    assert [event.name for event in events if event.name in {"done", "error"}] == []
    assert tasks_at_close == [frozenset()]
    assert not deps.busy.is_running(thread.thread_id)
    assert_lock_free(settings)
