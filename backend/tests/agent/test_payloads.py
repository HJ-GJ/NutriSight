"""모의 전송 도우미 자체의 계약 (계획 Story 9).

모의 전송은 langchain-anthropic의 공개 필드(`http_client`·`http_async_client`)로 넣는다. 넣은 전송이
실제로 요청을 받고, 키를 보낼 호스트가 `wiring.ANTHROPIC_BASE_URL` 그대로인지 확인한다.
"""

from __future__ import annotations

import httpx2
from langchain_core.messages import HumanMessage

from app import wiring
from tests.agent.payloads import mocked_real_model, text_reply

MESSAGES_PATH = "/v1/messages"


def test_transport_is_injected_through_public_http_client_fields() -> None:
    model, _ = mocked_real_model([])

    assert isinstance(model.http_async_client, httpx2.AsyncClient)
    assert isinstance(model.http_client, httpx2.Client)
    assert model.anthropic_api_url == wiring.ANTHROPIC_BASE_URL


async def test_async_request_reaches_mock_at_pinned_base_url() -> None:
    model, mock = mocked_real_model([text_reply("sig-1", "답")])

    await model.ainvoke([HumanMessage("안녕하세요")])

    assert mock.urls == [f"{wiring.ANTHROPIC_BASE_URL}{MESSAGES_PATH}"]


def test_sync_request_reaches_mock_at_pinned_base_url() -> None:
    model, mock = mocked_real_model([text_reply("sig-1", "답")])

    model.invoke([HumanMessage("안녕하세요")])

    assert mock.urls == [f"{wiring.ANTHROPIC_BASE_URL}{MESSAGES_PATH}"]


async def test_request_body_is_utf8_without_escapes() -> None:
    model, mock = mocked_real_model([text_reply("sig-1", "답")])

    await model.ainvoke([HumanMessage("안녕하세요")])

    assert "안녕하세요".encode() in mock.raw[0]
    assert b"\\u" not in mock.raw[0]
