"""대화 스레드(`chat_threads`) 읽기·쓰기 SQL (`docs/data-model.md`, 스펙 3.2 "스레드 저장").

SQL만 둔다. 환자 존재 확인·ID와 시각 생성·제목 정리·커밋은 서비스가 맡는다.
시각 열은 저장 문자열(`YYYY-MM-DDTHH:MM:SS.ffffff`)로 받아 그대로 쓰고 그대로 돌려준다.
메시지는 여기 두지 않는다. 체크포인터가 같은 `thread_id`로 보관한다.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

_THREAD_COLUMNS = "thread_id, patient_id, created_at, title"


@dataclass(frozen=True)
class ThreadRow:
    """대화 스레드 한 건 (`chat_threads`). 시각은 저장 문자열 그대로다."""

    thread_id: str
    patient_id: str
    created_at: str
    title: str | None  # 첫 질문을 받기 전에는 None


def _thread_from_row(row: sqlite3.Row) -> ThreadRow:
    return ThreadRow(**dict(row))


def insert_thread(conn: sqlite3.Connection, thread: ThreadRow) -> None:
    """스레드 한 건을 넣는다."""
    conn.execute(
        f"INSERT INTO chat_threads ({_THREAD_COLUMNS}) VALUES (?, ?, ?, ?)",
        (thread.thread_id, thread.patient_id, thread.created_at, thread.title),
    )


def select_thread(conn: sqlite3.Connection, thread_id: str) -> ThreadRow | None:
    """ID로 스레드를 읽는다. 없으면 `None`."""
    row = conn.execute(
        f"SELECT {_THREAD_COLUMNS} FROM chat_threads WHERE thread_id = ?", (thread_id,)
    ).fetchone()
    return _thread_from_row(row) if row is not None else None


def list_threads(conn: sqlite3.Connection, patient_id: str) -> tuple[ThreadRow, ...]:
    """그 환자의 스레드를 `created_at` 내림차순(같으면 ID 내림차순)으로."""
    rows = conn.execute(
        f"SELECT {_THREAD_COLUMNS} FROM chat_threads WHERE patient_id = ? "
        "ORDER BY created_at DESC, thread_id DESC",
        (patient_id,),
    ).fetchall()
    return tuple(_thread_from_row(row) for row in rows)


def max_thread_created_at(conn: sqlite3.Connection, patient_id: str) -> str | None:
    """그 환자 스레드의 최대 `created_at`. 스레드가 없으면 `None`."""
    row = conn.execute(
        "SELECT MAX(created_at) AS value FROM chat_threads WHERE patient_id = ?",
        (patient_id,),
    ).fetchone()
    return row["value"]


def set_title_if_null(conn: sqlite3.Connection, thread_id: str, title: str) -> int:
    """제목이 `NULL`인 스레드에만 제목을 넣고 영향 행 수를 돌려준다."""
    cursor = conn.execute(
        "UPDATE chat_threads SET title = ? WHERE thread_id = ? AND title IS NULL",
        (title, thread_id),
    )
    return cursor.rowcount
