"""대화 스레드 생성·목록·조회·제목 서비스 (스펙 3.2 "스레드 저장").

스레드 존재와 환자 소속의 기준은 `chat_threads`다. 메시지는 체크포인터가 같은 `thread_id`로
보관하며 이 모듈은 다루지 않는다.
서비스는 연결을 열거나 닫지 않고 커밋하지 않는다. 스레드 쓰기는 이벤트를 발행하지 않으므로
`WriteResult.events`는 항상 비어 있다.
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime

from app.services.clock import next_timestamp
from app.services.patients import require_patient
from app.services.ports import PatientDataError
from app.services.unit_of_work import WriteResult
from app.storage import threads as thread_store
from app.storage.threads import ThreadRow

THREAD_ID_PREFIX = "thr_"
TITLE_MAX = 40  # 제목 글자 수 상한


class ThreadNotFoundError(PatientDataError):
    """대화 스레드가 없다."""


def create_thread(
    conn: sqlite3.Connection, patient_id: str, now: datetime
) -> WriteResult[ThreadRow]:
    """그 환자의 새 스레드를 제목 없이 만든다. 없는 환자 → `PatientNotFoundError`.

    ID는 `thr_` + uuid4 hex. `created_at`은 `now`와 그 환자 스레드의 최대 `created_at + 1µs` 중
    큰 값이다(시계 역행 보정).
    """
    require_patient(conn, patient_id)
    _, created_at = next_timestamp(now, thread_store.max_thread_created_at(conn, patient_id))
    thread = ThreadRow(
        thread_id=f"{THREAD_ID_PREFIX}{uuid.uuid4().hex}",
        patient_id=patient_id,
        created_at=created_at,
        title=None,
    )
    thread_store.insert_thread(conn, thread)
    return WriteResult(thread)


def list_threads(conn: sqlite3.Connection, patient_id: str) -> tuple[ThreadRow, ...]:
    """그 환자의 스레드를 생성 시각 내림차순으로 돌려준다. 없는 환자 → `PatientNotFoundError`."""
    require_patient(conn, patient_id)
    return thread_store.list_threads(conn, patient_id)


def get_thread(conn: sqlite3.Connection, thread_id: str) -> ThreadRow:
    """ID로 스레드를 읽는다. 없으면 `ThreadNotFoundError`."""
    thread = thread_store.select_thread(conn, thread_id)
    if thread is None:
        raise ThreadNotFoundError(f"대화 스레드가 없다: {thread_id}")
    return thread


def set_first_title(conn: sqlite3.Connection, thread_id: str, text: str) -> WriteResult[None]:
    """제목이 없는 스레드에만 첫 질문으로 제목을 넣는다. 이미 제목이 있으면 그대로 둔다.

    연속 공백(줄바꿈·탭 포함)을 한 칸으로 줄이고 앞뒤 공백을 뗀 뒤 앞 `TITLE_MAX`자를 쓴다.
    정리한 결과가 비면 쓰지 않아 다음 질문이 제목이 된다.
    스레드 존재는 호출자가 먼저 확인한다(없는 스레드면 아무 행도 바뀌지 않는다).
    """
    title = " ".join(text.split())[:TITLE_MAX]
    if title:
        thread_store.set_title_if_null(conn, thread_id, title)
    return WriteResult(None)
