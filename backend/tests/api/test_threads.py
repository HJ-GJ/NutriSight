"""대화 스레드 API 테스트 (대화 스펙 2절 G1, 3.2 스레드 저장, 3.3 HTTP API).

스레드를 만드는 테스트는 테스트마다 새로 시작한 앱(`write_client`)을 쓴다. 대화 내용은 앱의
`chat_deps`로 가짜 모델 턴을 실제로 돌려 체크포인터에 넣는다. 턴은 앱 루프에서 돌아야 하므로
`TestClient.portal`로 부르고, 이벤트는 `TIMEOUT` 상한 안에서 받는다(sleep 경과에 기대지 않는다).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, storage_paths
from app.main import create_app
from app.recommender.agent.events import ChatEvent
from app.services.chat import start_turn
from scripts import seed as seed_cli
from tests.api.conftest import make_api_settings
from tests.services.chat_turn_support import collect
from tests.storage.demo import DEMO

PATIENT = "NS01"
OTHER_PATIENT = "NS02"
MISSING_PATIENT = "NS99"
MISSING_THREAD = "thr_missing"
QUESTION = "최근 섭취는 어떤가요?"
THREAD_FIELDS = {"thread_id", "patient_id", "created_at", "title"}


@pytest.fixture
def chat_settings(tmp_path: Path, seeded_db: Path) -> Settings:
    """가짜 모델의 조각 간격을 0으로 둔 테스트 하나용 설정."""
    return make_api_settings(tmp_path / "chat", seeded_db, fake_agent_token_delay_s=0.0)


@pytest.fixture
def chat_client(chat_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(chat_settings)) as test_client:
        yield test_client


def _create(client: TestClient, patient_id: str = PATIENT) -> dict[str, Any]:
    response = client.post(f"/api/patients/{patient_id}/threads")
    assert response.status_code == 201, response.text
    return response.json()


def _messages(client: TestClient, thread_id: str) -> dict[str, Any]:
    response = client.get(f"/api/threads/{thread_id}/messages")
    assert response.status_code == 200, response.text
    return response.json()


def _ask(client: TestClient, patient_id: str, thread_id: str) -> list[ChatEvent]:
    """앱 루프에서 가짜 모델 턴 하나를 끝까지 돌려 이벤트를 돌려준다."""
    deps = client.app.state.chat_deps  # type: ignore[attr-defined]

    async def run() -> list[ChatEvent]:
        channel = start_turn(deps, patient_id=patient_id, thread_id=thread_id, question=QUESTION)
        return await collect(channel)

    assert client.portal is not None
    return client.portal.call(run)


# ---- 생성·목록 ----


def test_create_thread_returns_201_with_thread_out(write_client: TestClient) -> None:
    body = _create(write_client)

    assert set(body) == THREAD_FIELDS
    assert body["thread_id"].startswith("thr_")
    assert body["patient_id"] == PATIENT
    assert body["title"] is None
    assert isinstance(body["created_at"], str)


def test_list_threads_newest_first_and_only_that_patient(write_client: TestClient) -> None:
    created = [_create(write_client)["thread_id"] for _ in range(3)]
    _create(write_client, OTHER_PATIENT)

    response = write_client.get(f"/api/patients/{PATIENT}/threads")

    assert response.status_code == 200
    listed = response.json()
    assert [t["thread_id"] for t in listed] == list(reversed(created))
    assert all(set(t) == THREAD_FIELDS for t in listed)
    times = [t["created_at"] for t in listed]
    assert times == sorted(times, reverse=True)


def test_list_threads_empty_for_patient_without_threads(write_client: TestClient) -> None:
    response = write_client.get(f"/api/patients/{PATIENT}/threads")

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize("method", ["get", "post"])
def test_missing_patient_is_404(write_client: TestClient, method: str) -> None:
    response = write_client.request(method.upper(), f"/api/patients/{MISSING_PATIENT}/threads")

    assert response.status_code == 404


# ---- 메시지 조회 ----


def test_missing_thread_messages_is_404(write_client: TestClient) -> None:
    response = write_client.get(f"/api/threads/{MISSING_THREAD}/messages")

    assert response.status_code == 404


def test_new_thread_has_no_messages_and_is_not_running(write_client: TestClient) -> None:
    thread = _create(write_client)

    body = _messages(write_client, thread["thread_id"])

    assert body == {
        "thread_id": thread["thread_id"],
        "patient_id": PATIENT,
        "running": False,
        "messages": [],
    }


def test_messages_report_running_while_thread_is_reserved(write_client: TestClient) -> None:
    thread_id = _create(write_client)["thread_id"]
    busy = write_client.app.state.chat_deps.busy  # type: ignore[attr-defined]

    busy.reserve(thread_id)
    try:
        assert _messages(write_client, thread_id)["running"] is True
    finally:
        busy.release(thread_id)
    assert _messages(write_client, thread_id)["running"] is False


def test_running_is_read_before_checkpoint(
    write_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 턴은 체크포인트를 쓴 뒤 예약을 푼다. 체크포인트 읽기 도중 예약이 풀려도 응답은 읽기 전
    # 상태(running=true)여야 running=false일 때 끝난 턴이 모두 messages에 있다.
    thread_id = _create(write_client)["thread_id"]
    chat = write_client.app.state.chat_deps  # type: ignore[attr-defined]
    saver = chat.checkpointer.get()
    real_aget_tuple = saver.aget_tuple

    async def releasing_aget_tuple(config: Any) -> Any:
        chat.busy.release(thread_id)
        return await real_aget_tuple(config)

    monkeypatch.setattr(saver, "aget_tuple", releasing_aget_tuple)
    chat.busy.reserve(thread_id)

    assert _messages(write_client, thread_id)["running"] is True


def test_messages_show_question_and_answer_after_turn(chat_client: TestClient) -> None:
    thread_id = _create(chat_client)["thread_id"]

    events = _ask(chat_client, PATIENT, thread_id)

    assert events[-1].name == "done"
    messages = _messages(chat_client, thread_id)["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["text"] == QUESTION
    assert messages[1]["text"]


# ---- 재시작·리셋 (G1) ----


def test_threads_and_messages_survive_restart(chat_settings: Settings) -> None:
    with TestClient(create_app(chat_settings)) as first:
        thread_id = _create(first)["thread_id"]
        assert _ask(first, PATIENT, thread_id)[-1].name == "done"
        threads_before = first.get(f"/api/patients/{PATIENT}/threads").json()
        messages_before = _messages(first, thread_id)

    with TestClient(create_app(chat_settings)) as second:
        threads_after = second.get(f"/api/patients/{PATIENT}/threads").json()
        messages_after = _messages(second, thread_id)

    assert threads_after == threads_before
    assert threads_after[0]["title"] == QUESTION
    assert messages_after == messages_before
    assert len(messages_after["messages"]) == 2


def test_reset_cli_removes_checkpoints_and_restart_has_empty_conversations(
    monkeypatch: pytest.MonkeyPatch, pipeline_db: Path
) -> None:
    monkeypatch.setenv("FAKE_AGENT_TOKEN_DELAY_S", "0")
    checkpoints_db = storage_paths(Settings()).checkpoints_db
    with TestClient(create_app(Settings())) as first:
        old_thread = _create(first)["thread_id"]
        assert _ask(first, PATIENT, old_thread)[-1].name == "done"
    assert checkpoints_db.exists()

    assert seed_cli.main(["--demo-date", DEMO.isoformat()]) == 0
    assert not checkpoints_db.exists()

    with TestClient(create_app(Settings())) as second:
        assert second.get(f"/api/patients/{PATIENT}/threads").json() == []
        assert second.get(f"/api/threads/{old_thread}/messages").status_code == 404
        thread_id = _create(second)["thread_id"]
        assert _messages(second, thread_id)["messages"] == []
        assert _ask(second, PATIENT, thread_id)[-1].name == "done"
        assert len(_messages(second, thread_id)["messages"]) == 2
