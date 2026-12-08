"""研究角色把 schema 以 json_schema 传给模型;端点不支持时依序降级 json_object → 不带。

背景(2026-12-08):只给 json_object 时,本机 oMLX Qwen3.6-35B 4bit 8 次有 7 次把 prompt 里的
RoleReport schema 原样抄回,收盘复盘 4 档全部 validation_failed。
"""
import asyncio
from types import SimpleNamespace

import httpx
import pytest
from openai import BadRequestError

from src.modules.research.orchestration.gateway import ResearchModelGateway

SCHEMA = {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}
_REQUEST = httpx.Request("POST", "http://test")


def _run(create, *, tools=(), schema=SCHEMA):
    response = SimpleNamespace(model="m", usage=None, choices=[
        SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content='{"summary": "ok"}', tool_calls=[]))])
    sent = []

    async def recording(**kwargs):
        sent.append({k: v for k, v in kwargs.items()})
        return await create(response, **kwargs)

    sdk = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=recording)))
    candidate = SimpleNamespace(model="local-model", client=SimpleNamespace(with_options=lambda **kw: sdk))
    client = SimpleNamespace(_iter_candidates=lambda: [(candidate, "local")])

    async def permit():
        return None

    reply = asyncio.run(ResearchModelGateway(client).complete(
        role="manager", messages=[{"role": "system", "content": "x"}], tools=list(tools), schema=schema,
        max_output_tokens=1000, timeout=10, before_attempt=permit))
    return reply, sent


async def _ok(response, **kwargs):
    return response


def _reject(*kinds):
    async def create(response, **kwargs):
        if (kwargs.get("response_format") or {}).get("type") in kinds:
            raise BadRequestError("Invalid response_format: json_schema is not supported",
                                  response=httpx.Response(400, request=_REQUEST), body=None)
        return response
    return create


def test_role_schema_is_sent_as_json_schema():
    _, sent = _run(_ok)
    assert sent[0]["response_format"] == {
        "type": "json_schema", "json_schema": {"name": "RoleReport", "schema": SCHEMA, "strict": False}}


def test_without_schema_keeps_json_object():
    _, sent = _run(_ok, schema={})
    assert sent[0]["response_format"] == {"type": "json_object"}


def test_tools_request_has_no_response_format():
    _, sent = _run(_ok, tools=[{"type": "function"}])
    assert "response_format" not in sent[0]


def test_rejected_json_schema_falls_back_to_json_object():
    reply, sent = _run(_reject("json_schema"))
    assert [s["response_format"]["type"] for s in sent] == ["json_schema", "json_object"]
    assert reply.content == '{"summary": "ok"}'


def test_rejected_json_modes_fall_back_to_plain_request():
    reply, sent = _run(_reject("json_schema", "json_object"))
    assert [(s.get("response_format") or {}).get("type") for s in sent] == ["json_schema", "json_object", None]
    assert reply.content == '{"summary": "ok"}'
