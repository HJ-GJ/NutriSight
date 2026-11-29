"""대화 스레드 서비스 테스트 (스펙 3.2 "스레드 저장").

빈 스키마 DB에 환자를 직접 넣고, 쓰기는 `run_in_db(mode="write")`로 감싸 실제 트랜잭션
경계에서 확인한다.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.services.clock import format_app_timestamp
from app.services.ports import PatientDataError, PatientNotFoundError
from app.services.threads import (
    TITLE_MAX,
    ThreadNotFoundError,
    create_thread,
    get_thread,
    list_threads,
    set_first_title,
)
from app.services.unit_of_work import WriteResult, run_in_db
from app.storage.db import connect
from app.storage.threads import ThreadRow, insert_thread, set_title_if_null
from tests.services.cards import NOW, NOW_TEXT
from tests.storage.rows import PATIENT_ID, insert_patient

OTHER_PATIENT = "NS08"
MISSING_PATIENT = "NS99"
THREAD_ID_PATTERN = re.compile(r"thr_[0-9a-f]{32}")
T1 = "2026-12-05T09:00:00.000001"
T2 = "2026-12-05T09:00:00.000002"


@pytest.fixture
def patient_db(db_path: Path) -> Path:
    """환자 NS07·NS08만 있는 DB."""
    with connect(db_path) as conn:
        insert_patient(conn)
        insert_patient(conn, patient_id=OTHER_PATIENT, display_name=OTHER_PATIENT)
    return db_path


def _create(db: Path, *, patient_id: str = PATIENT_ID, now: datetime = NOW) -> ThreadRow:
    return run_in_db(db, lambda conn: create_thread(conn, patient_id, now), mode="write").value


def _list(db: Path, patient_id: str = PATIENT_ID) -> tuple[ThreadRow, ...]:
    return run_in_db(db, lambda conn: list_threads(conn, patient_id), mode="read")


def _get(db: Path, thread_id: str) -> ThreadRow:
    return run_in_db(db, lambda conn: get_thread(conn, thread_id), mode="read")


def _set_title(db: Path, thread_id: str, text: str) -> WriteResult[None]:
    return run_in_db(db, lambda conn: set_first_title(conn, thread_id, text), mode="write")


def _insert_thread(
    db: Path, thread_id: str, created_at: str, *, patient_id: str = PATIENT_ID
) -> None:
    """스레드 행을 직접 넣는다(서비스를 거치지 않는 준비용)."""
    with connect(db) as conn:
        insert_thread(conn, ThreadRow(thread_id, patient_id, created_at, title=None))


# ---- create_thread -------------------------------------------------------------


def test_create_thread_generates_prefixed_hex_id(patient_db: Path) -> None:
    assert THREAD_ID_PATTERN.fullmatch(_create(patient_db).thread_id)


def test_create_thread_generates_distinct_ids(patient_db: Path) -> None:
    assert _create(patient_db).thread_id != _create(patient_db).thread_id


def test_create_thread_stores_returned_row_with_null_title(patient_db: Path) -> None:
    created = _create(patient_db)

    assert created == ThreadRow(
        thread_id=created.thread_id, patient_id=PATIENT_ID, created_at=NOW_TEXT, title=None
    )
    assert _get(patient_db, created.thread_id) == created


def test_create_thread_returns_no_events(patient_db: Path) -> None:
    result = run_in_db(patient_db, lambda conn: create_thread(conn, PATIENT_ID, NOW), mode="write")

    assert result.events == ()


@pytest.mark.parametrize("second_now", [NOW, NOW - timedelta(hours=1)], ids=["same", "backward"])
def test_create_thread_bumps_created_at_when_clock_does_not_advance(
    patient_db: Path, second_now: datetime
) -> None:
    _create(patient_db)

    second = _create(patient_db, now=second_now)

    assert second.created_at == format_app_timestamp(NOW + timedelta(microseconds=1))


def test_create_thread_uses_now_when_clock_advances(patient_db: Path) -> None:
    later = NOW + timedelta(seconds=5)
    _create(patient_db)

    assert _create(patient_db, now=later).created_at == format_app_timestamp(later)


def test_create_thread_repeated_at_same_now_keeps_increasing(patient_db: Path) -> None:
    created = [_create(patient_db).created_at for _ in range(3)]

    assert created == [format_app_timestamp(NOW + timedelta(microseconds=n)) for n in range(3)]


def test_create_thread_ignores_other_patients_created_at(patient_db: Path) -> None:
    _create(patient_db, patient_id=OTHER_PATIENT)

    assert _create(patient_db).created_at == NOW_TEXT


def test_create_thread_missing_patient_raises(patient_db: Path) -> None:
    with pytest.raises(PatientNotFoundError):
        _create(patient_db, patient_id=MISSING_PATIENT)


# ---- list_threads --------------------------------------------------------------


def test_list_threads_orders_by_created_at_then_id_descending(patient_db: Path) -> None:
    _insert_thread(patient_db, "thr_b", T1)
    _insert_thread(patient_db, "thr_a", T2)
    _insert_thread(patient_db, "thr_c", T1)

    assert [row.thread_id for row in _list(patient_db)] == ["thr_a", "thr_c", "thr_b"]


def test_list_threads_excludes_other_patients(patient_db: Path) -> None:
    mine = _create(patient_db)
    other = _create(patient_db, patient_id=OTHER_PATIENT)

    assert _list(patient_db) == (mine,)
    assert _list(patient_db, OTHER_PATIENT) == (other,)


def test_list_threads_without_threads_returns_empty(patient_db: Path) -> None:
    assert _list(patient_db) == ()


def test_list_threads_missing_patient_raises(patient_db: Path) -> None:
    with pytest.raises(PatientNotFoundError):
        _list(patient_db, MISSING_PATIENT)


# ---- get_thread ----------------------------------------------------------------


def test_get_thread_returns_requested_thread(patient_db: Path) -> None:
    first = _create(patient_db)
    _create(patient_db)

    assert _get(patient_db, first.thread_id) == first


@pytest.mark.parametrize("thread_id", ["thr_missing", ""])
def test_get_thread_missing_raises(patient_db: Path, thread_id: str) -> None:
    _create(patient_db)

    with pytest.raises(ThreadNotFoundError):
        _get(patient_db, thread_id)


def test_thread_not_found_error_is_patient_data_error() -> None:
    assert issubclass(ThreadNotFoundError, PatientDataError)


# ---- set_first_title -----------------------------------------------------------


def test_title_max_is_40() -> None:
    assert TITLE_MAX == 40


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("단백질이 왜 부족한가요?", "단백질이 왜 부족한가요?"),
        ("  단백질이 \n\n 왜\t부족한가요?  ", "단백질이 왜 부족한가요?"),
        ("가" * 39, "가" * 39),
        ("가" * 40, "가" * 40),
        ("가" * 41, "가" * 40),
        # 자르기 전에 공백을 줄인다: 줄인 뒤 40자 이하라 잘리지 않는다.
        ("가" * 20 + " " * 30 + "나" * 19, "가" * 20 + " " + "나" * 19),
    ],
    ids=["plain", "whitespace", "39", "40", "41", "collapse_before_cut"],
)
def test_set_first_title_collapses_whitespace_and_truncates(
    patient_db: Path, text: str, expected: str
) -> None:
    thread = _create(patient_db)

    _set_title(patient_db, thread.thread_id, text)

    assert _get(patient_db, thread.thread_id).title == expected


def test_set_first_title_keeps_existing_title(patient_db: Path) -> None:
    thread = _create(patient_db)
    _set_title(patient_db, thread.thread_id, "첫 질문")

    _set_title(patient_db, thread.thread_id, "두 번째 질문")

    assert _get(patient_db, thread.thread_id).title == "첫 질문"


def test_set_first_title_changes_only_target_title(patient_db: Path) -> None:
    target = _create(patient_db)
    untouched = _create(patient_db)

    _set_title(patient_db, target.thread_id, "첫 질문")

    assert _get(patient_db, target.thread_id) == replace(target, title="첫 질문")
    assert _get(patient_db, untouched.thread_id) == untouched


def test_set_first_title_returns_no_value_and_no_events(patient_db: Path) -> None:
    thread = _create(patient_db)

    first = _set_title(patient_db, thread.thread_id, "첫 질문")
    second = _set_title(patient_db, thread.thread_id, "두 번째 질문")

    assert (first, second) == (WriteResult(None, ()), WriteResult(None, ()))


def test_set_first_title_missing_thread_changes_nothing(patient_db: Path) -> None:
    thread = _create(patient_db)

    _set_title(patient_db, "thr_missing", "첫 질문")

    assert _list(patient_db) == (thread,)


@pytest.mark.parametrize("blank", ["", " \t\n", "\x1f"])
def test_set_first_title_blank_text_leaves_title_for_next_question(
    patient_db: Path, blank: str
) -> None:
    thread = _create(patient_db)

    _set_title(patient_db, thread.thread_id, blank)
    assert _get(patient_db, thread.thread_id).title is None

    _set_title(patient_db, thread.thread_id, "첫 질문")
    assert _get(patient_db, thread.thread_id).title == "첫 질문"


def test_set_title_if_null_returns_affected_row_count(patient_db: Path) -> None:
    thread_id = _create(patient_db).thread_id

    with connect(patient_db) as conn:
        counts = [
            set_title_if_null(conn, thread_id, "첫 질문"),
            set_title_if_null(conn, thread_id, "두 번째 질문"),
            set_title_if_null(conn, "thr_missing", "첫 질문"),
        ]

    assert counts == [1, 0, 0]
