"""대화 그래프·카드 구조화 출력 그래프 조립과 모델 호출 오류 경계 (대화 스펙 3.5, 계획 D10).

`SYSTEM_PROMPT`는 환자·날짜·카드와 무관한 상수다. 바꾸면 기존 스레드의 요청 접두부가 맞지 않는다.
그래프는 비동기 경로(`astream`·`ainvoke`)로만 실행한다.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain.agents.structured_output import ProviderStrategy
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph

from app.recommender.agent.card_schema import CardOutput
from app.recommender.agent.tools import PatientScope, build_read_tools

# 한 턴의 모델·도구 단계 합계 상한. 그래프 config에 붙어 호출 측이 따로 넘기지 않아도 적용된다.
RECURSION_LIMIT = 20

SYSTEM_PROMPT = """\
당신은 요양병원 의사의 처방 검토를 돕는 보조자다. 영양 섭취 기록과 추천 카드를 함께 검토한다.

- 한국어로 짧고 분명하게 답한다.
- 환자 정보(섭취 기록, 경고, 추천 카드)는 도구로만 확인한다. 조회하지 않은 값은 말하지 않는다.
- 도구는 이 대화의 담당 환자에만 묶여 있다. 다른 환자의 정보는 다루지 않는다.
- 권고의 근거는 가이드라인 검색 결과에서만 인용하고 문서 ID와 절을 함께 적는다.
- 근거를 찾지 못했거나 requires_clinical_review가 참이면 단정하지 않는다. \
의료진 확인이 필요하다고 답한다.
- 카드를 고치기 전에 현재 카드를 조회하고, 조회 결과를 본 다음 응답에서 카드를 고친다. \
조회와 수정을 한 응답에서 함께 부르지 않는다.
- 추천 카드의 초안까지만 만든다. 처방 확정은 의사가 화면에서 한다.
"""


# 카드 생성 그래프(`build_card_agent`) 전용. 대화용 `SYSTEM_PROMPT`의 카드 수정 지시를 넣지 않는다.
# 환자·날짜·카드를 넣지 않는다.
CARD_SYSTEM_PROMPT = """\
당신은 요양병원 의사의 처방 검토를 돕는 보조자다. 담당 환자의 영양 추천 카드 한 장을 새로 만든다.

- 한국어로 쓴다.
- 환자 정보(섭취 기록, 경고)는 조회 도구로만 확인한다. 조회하지 않은 값은 쓰지 않는다.
- 권고의 근거는 가이드라인 검색 결과에서만 인용하고 문서 ID와 절을 함께 적는다.
- 근거를 찾지 못했거나 requires_clinical_review가 참이면 단정하지 않는다. \
의료진 확인이 필요하다는 내용을 cautions에 적는다.
- 결과는 구조화 출력으로만 낸다. 본문에 따로 설명을 붙이지 않는다.
- 추천 카드의 초안까지만 만든다. 처방 확정은 의사가 화면에서 한다.
"""


class ModelCallError(Exception):
    """모델 호출이 실패했다. 원래 예외는 `__cause__`에만 있다."""


class ModelErrorBoundary(AgentMiddleware[Any, Any, Any]):
    """모델 호출 예외만 `ModelCallError`로 감싸 그래프·체크포인터 예외와 구분한다.

    요청과 응답은 바꾸지 않는다. `CancelledError`는 `BaseException`이라 그대로 올라간다.
    """

    async def awrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any]:
        try:
            return await handler(request)
        except Exception as err:
            # 원래 예외 문자열에는 요청 본문이 섞일 수 있어 종류만 옮긴다.
            raise ModelCallError(type(err).__name__) from err


def _bounded_agent(
    model: BaseChatModel,
    tools: Sequence[BaseTool],
    system_prompt: str,
    *,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    response_format: ProviderStrategy[Any] | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """모델 호출 오류 경계(`ModelErrorBoundary`)와 단계 상한(`RECURSION_LIMIT`)을 붙인 에이전트."""
    agent = create_agent(
        model,
        tools=list(tools),
        system_prompt=system_prompt,
        checkpointer=checkpointer,
        response_format=response_format,
        middleware=[ModelErrorBoundary()],
    )
    return agent.with_config(recursion_limit=RECURSION_LIMIT)


def build_chat_agent(
    model: BaseChatModel,
    tools: Sequence[BaseTool],
    checkpointer: BaseCheckpointSaver[Any],
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """한 턴의 도구로 대화 그래프를 만든다. 구조화 출력은 쓰지 않는다.

    단계 상한 `RECURSION_LIMIT`를 그래프 config에 둔다. 호출 측 config(`thread_id` 등)와 합쳐지고,
    호출 측이 `recursion_limit`를 넘기면 그 값이 이긴다.
    """
    return _bounded_agent(model, tools, SYSTEM_PROMPT, checkpointer=checkpointer)


def build_card_agent(
    model: BaseChatModel, scope: PatientScope
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """`scope` 환자의 카드 한 장을 구조화 출력(`CardOutput`)으로 내는 그래프를 만든다.

    체크포인터는 없다. 도구는 읽기 도구(요약·검색, `build_read_tools`)만 붙인다.
    `draft_prescription`은 기존 카드를 고치게 되므로 받지 않는다. 프롬프트는 `CARD_SYSTEM_PROMPT`다.

    `ProviderStrategy`는 `tool_choice`를 강제하지 않고 `output_config.format`으로 스키마를 보낸다.
    `ToolStrategy`가 보내는 `tool_choice` `any`는 5.5 모델이 거부한다(스펙 1.1). 결과는
    `structured_response`이며 `CardOutput.to_generated_card()`로 바꾼다. 앱에 등록하지 않는다.
    구조화 출력 파싱은 `ModelErrorBoundary` 안에서 돌아, 모델이 스키마에 맞지 않는 본문을 내면
    `ModelCallError`(원인 `StructuredOutputValidationError`)가 된다.
    """
    return _bounded_agent(
        model,
        build_read_tools(scope),
        CARD_SYSTEM_PROMPT,
        response_format=ProviderStrategy(CardOutput),
    )
