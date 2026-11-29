"""서비스 예외를 HTTP 오류로 바꾸는 라우터 도우미 (스펙 3.3 오류 코드).

전역 예외 처리기를 두지 않고 각 라우터가 `with http_errors():` 안에서 서비스를 부른다.
추천 카드 409의 `detail`은 화면이 구분하는 고정 값 `"stale"`·`"not_editable"`, 대화 실행 중
409는 `"thread_busy"`다. 사진
파이프라인의 404·409·413·422는 예외 메시지를 `detail`로 쓴다(화면은 상태 코드로만 구분한다).
그 밖의 예외는 그대로 올린다(FastAPI가 500으로 응답한다).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import HTTPException, status

from app.api.uploads import EmptyUploadError, UploadTooLargeError
from app.intake.image import InvalidImageError
from app.services.chat import ThreadBusyError
from app.services.meals import (
    MealOrderNotFoundError,
    MealPlanNotFoundError,
    MealWriteConflictError,
    PhotoNotFoundError,
)
from app.services.ports import (
    PatientNotFoundError,
    RecommendationNotEditableError,
    RecommendationNotFoundError,
)
from app.services.recommendations import StaleRecommendationError, UnknownItemError
from app.services.threads import ThreadNotFoundError

STALE_DETAIL = "stale"
NOT_EDITABLE_DETAIL = "not_editable"
THREAD_BUSY_DETAIL = "thread_busy"
# 종료 중 503의 `detail`. `http_errors`에 넣지 않고 대화 질문 라우트만 쓴다. 사진·전량 기록·추천
# 생성 라우트도 `run_shielded`로 `RuntimeClosedError`를 올리므로, 여기 넣으면 그 응답(현재 500)까지
# 바뀐다.
SHUTTING_DOWN_DETAIL = "shutting_down"


@contextmanager
def http_errors() -> Iterator[None]:
    """블록 안 서비스 예외를 `HTTPException`으로 바꾼다. 원래 예외는 `__cause__`로 남긴다."""
    try:
        yield
    except (
        PatientNotFoundError,
        RecommendationNotFoundError,
        MealPlanNotFoundError,
        MealOrderNotFoundError,
        PhotoNotFoundError,
        ThreadNotFoundError,
    ) as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(err)) from err
    except RecommendationNotEditableError as err:
        raise HTTPException(status.HTTP_409_CONFLICT, NOT_EDITABLE_DETAIL) from err
    except StaleRecommendationError as err:
        raise HTTPException(status.HTTP_409_CONFLICT, STALE_DETAIL) from err
    except ThreadBusyError as err:
        raise HTTPException(status.HTTP_409_CONFLICT, THREAD_BUSY_DETAIL) from err
    except MealWriteConflictError as err:
        raise HTTPException(status.HTTP_409_CONFLICT, str(err)) from err
    except UploadTooLargeError as err:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, str(err)) from err
    except (UnknownItemError, InvalidImageError, EmptyUploadError) as err:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(err)) from err
