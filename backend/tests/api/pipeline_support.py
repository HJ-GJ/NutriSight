"""사진 쓰기 API 통합 테스트가 함께 쓰는 앱 시작·이미지·이벤트·태스크 도우미.

시드 DB(D=2026-12-05)를 `VAR_DIR/app.db`로 복사해 쓴다(`app_db` fixture는 각 테스트 파일이
`tests.jobs.support`·`install_app_db`로 만든다). 앱은 테스트 루프에서 lifespan을 직접 돌리고
`httpx.AsyncClient` + `ASGITransport`로 요청한다. 그래서 요청 태스크를 취소해 클라이언트 끊김을
흉내 내고, 워커 대기열(`join`)과 앱 소유 태스크를 같은 루프에서 기다릴 수 있다. 기다림은 모두
`TIMEOUT` 상한을 두고 실제 시간 경과(sleep)에 기대지 않는다.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import httpx
from fastapi import FastAPI
from PIL import Image

from app.config import Settings, storage_paths
from app.events.bus import Event
from app.jobs.runner import IntakeJobRunner
from app.main import create_app
from app.nutrition.fake import FakeNutritionEngine
from app.nutrition.types import AlertResult, AlertRules, DailyIntake
from app.services.chat import ChatDeps
from app.services.meals import PHOTO_STATUS_CHANGED_EVENT
from app.services.runtime import AppRuntime
from tests.jobs.support import TIMEOUT, fetch_all
from tests.storage.demo import DEMO

BASE_URL = "http://testserver"
DEMO_TEXT = DEMO.isoformat()
BREAKFAST_BASELINE_URL = f"/api/meals/{DEMO_TEXT}/breakfast/baseline"


class AlertFailingEngine(FakeNutritionEngine):
    """경고 판정에서 예외를 내는 엔진(스펙 3.6 기록 반영 실패)."""

    def evaluate_alert(
        self, history: tuple[DailyIntake, ...], rules: AlertRules, on: date
    ) -> AlertResult:
        raise RuntimeError("alert exploded")


# 이미지 ----------------------------------------------------------------------


def image_bytes(fmt: str = "JPEG", size: tuple[int, int] = (16, 12)) -> bytes:
    """단색 RGB 이미지를 `fmt` 형식으로 인코딩한 바이트."""
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 120, 40)).save(buffer, format=fmt)
    return buffer.getvalue()


def noisy_jpeg(size: tuple[int, int] = (128, 128)) -> bytes:
    """압축이 잘 안 되는(용량이 큰) JPEG 바이트."""
    buffer = io.BytesIO()
    Image.effect_noise(size, 100).convert("RGB").save(buffer, format="JPEG", quality=95)
    return buffer.getvalue()


def file_part(data: bytes, name: str = "tray.jpg") -> dict[str, tuple[str, bytes, str]]:
    return {"file": (name, data, "application/octet-stream")}


def post_form(patient_id: str = "NS01", on: str = DEMO_TEXT, meal: str = "breakfast") -> dict:
    return {"patient_id": patient_id, "date": on, "meal": meal}


# 앱 ------------------------------------------------------------------------


@dataclass
class RunningApp:
    """lifespan을 실행한 앱과 클라이언트, 발행 이벤트 기록."""

    app: FastAPI
    client: httpx.AsyncClient
    events: list[Event] = field(default_factory=list)

    @property
    def runtime(self) -> AppRuntime:
        return self.app.state.runtime

    @property
    def chat_deps(self) -> ChatDeps:
        return self.app.state.chat_deps

    @property
    def app_db(self) -> Path:
        return storage_paths(self.app.state.settings).app_db

    @property
    def runner(self) -> IntakeJobRunner:
        return self.app.state.intake_runner

    @property
    def photos_dir(self) -> Path:
        return storage_paths(self.app.state.settings).photos_dir

    def photo_states(self, photo_id: str) -> list[tuple[str, str | None]]:
        """그 사진의 `photo.status_changed` 이벤트 `(status, stage)`, 발행 순서."""
        return [
            (str(e.data["status"]), None if e.data["stage"] is None else str(e.data["stage"]))
            for e in self.events
            if e.name == PHOTO_STATUS_CHANGED_EVENT and e.data["photo_id"] == photo_id
        ]

    async def join(self) -> None:
        """대기열에 넣은 사진이 모두 처리될 때까지 기다린다."""
        await asyncio.wait_for(self.runner.join(), TIMEOUT)

    async def drain(self) -> None:
        """워커가 아닌 앱 소유 태스크(쓰기 흐름·훅)가 새로 생기지 않을 때까지 모두 기다린다."""
        async with asyncio.timeout(TIMEOUT):
            while pending := self.runtime.tasks.tasks - set(self.runner.workers):
                await asyncio.gather(*pending, return_exceptions=True)

    async def settle(self) -> None:
        """쓰기 흐름·훅과 대기열 처리가 모두 끝날 때까지 기다린다."""
        await self.drain()
        await self.join()
        await self.drain()


@asynccontextmanager
async def running_app(
    settings: Settings | None = None, *, raise_app_exceptions: bool = True
) -> AsyncIterator[RunningApp]:
    """새 앱을 만들어 lifespan을 돌리고 클라이언트를 연다. 블록이 끝나면 앱을 종료한다."""
    app = create_app(settings if settings is not None else Settings())
    running = RunningApp(app=app, client=httpx.AsyncClient())
    real_publish = running.runtime.bus.publish

    def recording_publish(event: Event) -> None:
        running.events.append(event)
        real_publish(event)

    running.runtime.bus.publish = recording_publish  # type: ignore[method-assign]
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
            running.client = client
            yield running


# DB·파일 조회 -------------------------------------------------------------------


def photo_ids(db: Path) -> list[str]:
    return [row[0] for row in fetch_all(db, "SELECT photo_id FROM photos ORDER BY photo_id")]


def photo_files(photos_dir: Path) -> list[str]:
    """사진 디렉토리의 파일 이름(임시 파일 포함), 이름 순. 디렉토리가 없으면 빈 목록."""
    if not photos_dir.is_dir():
        return []
    return sorted(path.name for path in photos_dir.iterdir())


async def wait_thread_event(event: object) -> None:
    """`threading.Event`가 설정될 때까지 루프를 막지 않고 기다린다."""
    is_set = await asyncio.to_thread(event.wait, TIMEOUT)  # type: ignore[attr-defined]
    assert is_set, "기다린 스레드 이벤트가 시간 안에 설정되지 않았다"
