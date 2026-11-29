"""앱에 ASGI 메시지를 직접 보내는 요청 도우미 (SSE 라우트 테스트용).

`httpx.ASGITransport`는 응답 본문을 끝까지 모은 뒤 돌려주므로 끝나지 않는 스트림, 중간 끊김,
읽지 않는 클라이언트를 흉내 낼 수 없다. `AsgiCall`은 요청 하나의 `receive`·`send`를 직접 만든다.

- `receive`: 첫 호출은 요청 본문 전체, 그 뒤로는 `disconnect()`가 불릴 때까지 기다렸다가
  `http.disconnect`를 준다.
- `send`: 받은 메시지를 큐에 모은다. `gate`(`SendGate`)를 주면 정해진 개수 뒤의 `send`가
  `gate.release`가 켜질 때까지 멈춘다(읽지 않는 느린 소비자).

기다림은 모두 `TIMEOUT` 상한을 둔다.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from tests.jobs.support import TIMEOUT

AsgiApp = Callable[..., Awaitable[None]]


class SendGate:
    """`allow`개의 `send`는 통과시키고, 그 뒤 `send`는 `release`가 켜질 때까지 멈춘다.

    멈춘 `send`가 생기면 `blocked`가 켜진다.
    """

    def __init__(self, allow: int) -> None:
        self.allow = allow
        self.blocked = asyncio.Event()
        self.release = asyncio.Event()
        self._passed = 0

    async def pass_through(self) -> None:
        """통과할 차례면 바로, 아니면 `release`가 켜질 때까지 기다린다."""
        if self._passed >= self.allow and not self.release.is_set():
            self.blocked.set()
            await asyncio.wait_for(self.release.wait(), TIMEOUT)
        self._passed += 1


class AsgiCall:
    """앱에 요청 하나를 보내고 받은 메시지를 큐에 모은다. `disconnect()`로 끊는다."""

    def __init__(
        self,
        path: str,
        *,
        method: str = "GET",
        body: bytes = b"",
        content_type: str | None = None,
        gate: SendGate | None = None,
    ) -> None:
        headers = [(b"host", b"testserver"), (b"accept", b"text/event-stream")]
        if content_type is not None:
            headers.append((b"content-type", content_type.encode()))
        if body:
            headers.append((b"content-length", str(len(body)).encode()))
        self.scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 1),
            "server": ("testserver", 80),
        }
        self.sent: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._body = body
        self._gate = gate
        self._requested = False
        self._disconnected = asyncio.Event()

    @classmethod
    def post_json(cls, path: str, payload: bytes, *, gate: SendGate | None = None) -> AsgiCall:
        """JSON 본문(`payload`, 이미 인코딩한 바이트)을 보내는 POST 요청."""
        return cls(path, method="POST", body=payload, content_type="application/json", gate=gate)

    def start(self, app: AsgiApp) -> asyncio.Future[None]:
        """`app`에 이 요청을 보내는 태스크를 띄운다. 정리는 `stop`(또는 `running`)으로 한다."""
        return asyncio.ensure_future(app(self.scope, self.receive, self.send))

    async def stop(self, task: asyncio.Future[None]) -> None:
        """끊고, 아직 돌면 취소한 뒤 끝날 때까지 기다린다(단언이 실패해도 태스크를 남기지 않는다).

        이미 끝난 태스크는 결과만 거둔다(예외는 테스트 본문의 `await`가 이미 드러냈다).
        """
        self.disconnect()
        if self._gate is not None:
            self._gate.release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    @asynccontextmanager
    async def running(self, app: AsgiApp) -> AsyncIterator[asyncio.Future[None]]:
        """`start`로 띄운 태스크를 내주고, 블록을 나갈 때 `stop`으로 정리한다."""
        task = self.start(app)
        try:
            yield task
        finally:
            await self.stop(task)

    async def receive(self) -> dict[str, Any]:
        if not self._requested:
            self._requested = True
            return {"type": "http.request", "body": self._body, "more_body": False}
        await self._disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(self, message: dict[str, Any]) -> None:
        if self._gate is not None:
            await self._gate.pass_through()
        await self.sent.put(message)

    def disconnect(self) -> None:
        self._disconnected.set()

    async def next_message(self) -> dict[str, Any]:
        return await asyncio.wait_for(self.sent.get(), TIMEOUT)

    async def read_until(self, marker: bytes) -> bytes:
        """`marker`가 나올 때까지 본문 조각을 이어 돌려준다(응답 시작 메시지는 건너뛴다)."""
        body = b""
        async with asyncio.timeout(TIMEOUT):
            while marker not in body:
                body += (await self.next_message()).get("body", b"")
        return body

    def drain_body(self) -> bytes:
        """지금까지 큐에 모인 본문 조각을 모두 꺼내 잇는다."""
        body = b""
        while not self.sent.empty():
            body += self.sent.get_nowait().get("body", b"")
        return body
