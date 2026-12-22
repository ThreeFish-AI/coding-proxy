"""``antigravity_gateway`` 透传通道测试.

覆盖：

- 配置：env 覆写优先级、config.default.yaml 与 Pydantic 内置默认双写同步；
- v1internal 信封解析：请求信封（model / requestId → session_key、
  首个 user 回合文本、同行客户端标题）、非流式响应（裸 /
  ``{response: ...}`` 包裹两形态）、SSE 流式累加；
- 会话标题推导：``<USER_REQUEST>`` 壳内文本成题，其余形态 fail-closed；
- 路径分类：冒号方法与 ``%3A`` 编码形态；
- 端到端（httpx.MockTransport + FastAPI TestClient）：字节级透传
  （body / query / 认证头 / hop-by-hop 清洗）、usage 落账参数
  （vendor / client_category / session_key / model）、上游异常 → 502、
  ``enabled=False`` → 404；
- 会话标题写入：响应后记账路径四个分支都写标题、写失败不影响透传、
  落库后经 ``/api/dashboard/sessions`` 可见、豁免前缀随 app 注入；
- 在途计数：生成请求按 model 计入 monitor 槽位并覆盖整个 SSE 流，
  各收尾路径归零，经 ``/api/status`` 的 ``passthrough`` 输出。
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coding.proxy.antigravity_gateway.config import AntigravityGatewayConfig
from coding.proxy.antigravity_gateway.envelope import (
    V1InternalStreamAccumulator,
    extract_v1internal_usage,
    parse_request_envelope,
)
from coding.proxy.antigravity_gateway.handler import (
    CLIENT_CATEGORY,
    VENDOR_LABEL,
    AntigravityGatewayHandler,
)
from coding.proxy.antigravity_gateway.routes import (
    register_antigravity_gateway_routes,
)
from coding.proxy.antigravity_gateway.title import derive_session_title
from coding.proxy.config.schema import ProxyConfig
from coding.proxy.passthrough_kernel import ExtractionResult
from coding.proxy.server.app import create_app

# ── 配置 ───────────────────────────────────────────────────────


def test_config_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "ANTIGRAVITY_GATEWAY_BASE_URL", "https://cloudcode-pa.googleapis.com"
    )
    cfg = AntigravityGatewayConfig()
    assert cfg.base_url == "https://cloudcode-pa.googleapis.com"


def test_config_blank_env_keeps_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTIGRAVITY_GATEWAY_BASE_URL", "   ")
    cfg = AntigravityGatewayConfig()
    assert cfg.base_url == "https://daily-cloudcode-pa.googleapis.com"


def test_default_config_yaml_matches_pydantic_builtin() -> None:
    """config.default.yaml 与 Pydantic 内置默认双写同步守护（同 native_api 模式）."""
    yaml_path = (
        Path(__file__).parent.parent
        / "src"
        / "coding"
        / "proxy"
        / "config"
        / "config.default.yaml"
    )
    data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    section = data["antigravity_gateway"]
    cfg = AntigravityGatewayConfig()
    assert section["enabled"] is cfg.enabled
    assert section["base_url"] == cfg.base_url
    assert section["timeout_ms"] == cfg.timeout_ms
    assert section["connect_timeout_ms"] == cfg.connect_timeout_ms


# ── 信封解析 ───────────────────────────────────────────────────


_CONV_ID = "3f2a1b0c-9d8e-4f7a-b6c5-d4e3f2a1b0c9"
_USER_TEXT = "修复登录页在深色模式下的对比度"
# 真机 transcript 形态：用户原文包在 USER_REQUEST 壳内，壳后跟客户端注入块
_SHELL_TEXT = (
    f"<USER_REQUEST>\n{_USER_TEXT}\n</USER_REQUEST>\n"
    "<ADDITIONAL_METADATA>\nThe current local time is: 2026-12-03 10:00:00\n"
    "</ADDITIONAL_METADATA>\n"
    "<USER_SETTINGS_CHANGE>\nYou are in planning mode.\n</USER_SETTINGS_CHANGE>"
)


def _envelope_body(
    *,
    model: str = "gemini-3.8-flash",
    request_id: str = "agent/antigravity/abc123def4567890/7",
    contents: list[dict[str, Any]] | None = None,
    request_type: str = "agent",
    referenced_title: str = "",
) -> bytes:
    """``referenced_title``：systemInstruction 里先出现一行「被引用会话」描述
    （``Conversation ID: <other>, Title: <title>``，scope item 形态），再出现自我标识行."""
    scope_item = (
        f"Conversation ID: 11111111-2222-3333-4444-555555555555, Title: {referenced_title}\n"
        if referenced_title
        else ""
    )
    return json.dumps(
        {
            "project": "aicode-consumers",
            "requestId": request_id,
            "model": model,
            "userAgent": "antigravity",
            "requestType": request_type,
            "request": {
                "contents": contents if contents is not None else [],
                "systemInstruction": {
                    "parts": [
                        {
                            "text": "<user_information>"
                            f"{scope_item}Conversation ID: {_CONV_ID}</user_information>"
                        }
                    ]
                },
                "sessionId": "-3750763034362895579",
            },
        }
    ).encode()


def _shell_body(**kwargs: Any) -> bytes:
    """首个 user 回合带壳的信封：其后是 model 回合与工具结果回合."""
    return _envelope_body(
        contents=[
            {"role": "user", "parts": [{"text": _SHELL_TEXT}]},
            {"role": "model", "parts": [{"text": "我来看一下", "thought": True}]},
            {
                "role": "user",
                "parts": [{"functionResponse": {"name": "view", "response": {}}}],
            },
        ],
        **kwargs,
    )


def test_parse_request_envelope() -> None:
    env = parse_request_envelope(_envelope_body())
    assert env.matched is True
    assert env.model == "gemini-3.8-flash"
    assert env.session_key == "3f2a1b0c-9d8e-4f7a-b6c5-d4e3f2a1b0c9"
    assert env.request_id == "agent/antigravity/abc123def4567890/7"


def test_parse_request_envelope_non_envelope_body() -> None:
    env = parse_request_envelope(b'{"foo": 1}')
    assert env.matched is False
    assert env.model == ""
    assert env.session_key == ""
    env = parse_request_envelope(b"not-json")
    assert env.matched is False
    env = parse_request_envelope(None)
    assert env.matched is False
    # 有 model、无 request 键：matched=False，但 model / 会话 key 照样带出
    env = parse_request_envelope(
        b'{"model": "gemini-3.8-flash", "requestId": "agent/x/1", "contents": []}'
    )
    assert env.matched is False
    assert env.model == "gemini-3.8-flash"
    assert env.session_key == "x"


def test_parse_request_envelope_non_agent_request_id() -> None:
    # Conversation ID 标签（①级）优先于 requestId 派生，requestId 形态无关
    env = parse_request_envelope(_envelope_body(request_id="other/shape/1"))
    assert env.matched is True
    assert env.session_key == "3f2a1b0c-9d8e-4f7a-b6c5-d4e3f2a1b0c9"


def test_extract_v1internal_usage_wrapped() -> None:
    body = {
        "response": {
            "responseId": "resp-1",
            "modelVersion": "gemini-3.8-flash",
            "usageMetadata": {
                "promptTokenCount": 11,
                "candidatesTokenCount": 7,
                "cachedContentTokenCount": 3,
                "thoughtsTokenCount": 5,
                "totalTokenCount": 26,
            },
        },
        "traceId": "trace-1",
    }
    r = extract_v1internal_usage(body)
    assert r.input_tokens == 11
    assert r.output_tokens == 7
    assert r.cache_read_tokens == 3
    assert r.request_id == "resp-1"
    assert r.model_served == "gemini-3.8-flash"
    assert r.extra_usage == {"thoughts_tokens": 5, "total_token_count": 26}
    assert r.evidence_kind == "v1internal_usage_metadata"


def test_extract_v1internal_usage_bare() -> None:
    body = {
        "responseId": "resp-2",
        "modelVersion": "gemini-4-argon",
        "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 2},
    }
    r = extract_v1internal_usage(body)
    assert r.input_tokens == 4
    assert r.output_tokens == 2
    assert r.model_served == "gemini-4-argon"


def test_extract_v1internal_usage_no_usage() -> None:
    r = extract_v1internal_usage({"responseId": "r", "modelVersion": "m"})
    assert r.input_tokens == 0
    assert r.request_id == "r"


def test_stream_accumulator_wrapped_frames() -> None:
    acc = V1InternalStreamAccumulator()
    frames = [
        {"response": {"responseId": "resp-s", "candidates": []}, "traceId": "t0"},
        {
            "response": {
                "modelVersion": "gemini-3.8-flash",
                "usageMetadata": {
                    "promptTokenCount": 42,
                    "candidatesTokenCount": 13,
                    "thoughtsTokenCount": 17,
                },
            },
            "traceId": "t1",
        },
    ]
    acc.feed("\n\n".join(f"data: {json.dumps(f)}" for f in frames).encode() + b"\n\n")
    extraction, _evidence = acc.finalize(vendor=VENDOR_LABEL, model_served="fallback")
    assert extraction.input_tokens == 42
    assert extraction.output_tokens == 13
    assert extraction.extra_usage == {"thoughts_tokens": 17}
    assert extraction.request_id == "resp-s"
    assert extraction.model_served == "gemini-3.8-flash"


def test_stream_accumulator_bare_and_garbage() -> None:
    acc = V1InternalStreamAccumulator()
    acc.feed(b"data: [DONE]\n\n")
    acc.feed(b"data: not-json\n\n")
    acc.feed(
        b"data: "
        + json.dumps(
            {
                "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 6},
                "responseId": "rb",
                "modelVersion": "m2",
            }
        ).encode()
        + b"\n\n"
    )
    extraction, _ = acc.finalize(vendor=VENDOR_LABEL, model_served="")
    assert extraction.input_tokens == 5
    assert extraction.output_tokens == 6
    assert extraction.model_served == "m2"


def test_stream_accumulator_event_split_across_chunks() -> None:
    """事件跨网络 chunk 边界切断不丢 usage；末尾无空行由 finalize 冲刷."""
    payload = {
        "response": {
            "responseId": "rs",
            "modelVersion": "gemini-4-carbon",
            "usageMetadata": {"promptTokenCount": 88, "candidatesTokenCount": 33},
        },
        "traceId": "ts",
    }
    event = ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode()
    acc = V1InternalStreamAccumulator()
    acc.feed(event[:17])
    acc.feed(event[17:])
    extraction, _ = acc.finalize(vendor=VENDOR_LABEL, model_served="")
    assert extraction.input_tokens == 88
    assert extraction.output_tokens == 33

    acc2 = V1InternalStreamAccumulator()
    third = max(1, len(event) // 3)
    acc2.feed(event[:third])
    acc2.feed(event[third : 2 * third])
    acc2.feed(event[2 * third :].rstrip(b"\n\n"))
    extraction2, _ = acc2.finalize(vendor=VENDOR_LABEL, model_served="")
    assert extraction2.input_tokens == 88


# ── 路径分类 ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/v1internal:generateContent", "generate_content"),
        ("v1internal:streamGenerateContent", "generate_content"),
        ("/v1internal:countTokens", "count_tokens"),
        ("/v1internal:fetchAvailableModels", "model.list"),
        ("/v1internal:loadCodeAssist", "load_code_assist"),
        ("/v1internal:listExperiments", "list_experiments"),
        ("/v1internal%3AgenerateContent", "generate_content"),
        ("/v1internal:unknownVerb", "unknown"),
        ("/something/else", "unknown"),
    ],
)
def test_classify_v1internal_path(path: str, expected: str) -> None:
    from coding.proxy.antigravity_gateway.operation import classify_v1internal_path

    assert classify_v1internal_path("POST", path) == expected


# ── 端到端（MockTransport + TestClient + stub recorder） ───────


class _StubRecorder:
    """捕获 record() / set_session_title() 调用参数的 UsageRecorder 替身."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.title_calls: list[tuple[str, str]] = []

    @staticmethod
    def build_usage_info(usage: dict[str, Any]) -> dict[str, Any]:
        return usage

    async def record(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)

    async def set_session_title(self, session_key: str, title: str) -> bool:
        self.title_calls.append((session_key, title))
        return True


def _make_app(
    route,
    *,
    config: AntigravityGatewayConfig | None = None,
    title_exempt_prefixes: list[str] | None = None,
) -> Iterator[tuple[TestClient, list[httpx.Request], _StubRecorder]]:
    captured: list[httpx.Request] = []
    recorder = _StubRecorder()

    def _inner(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return route(request)

    cfg = config or AntigravityGatewayConfig(
        enabled=True, base_url="https://daily-cloudcode-pa.googleapis.com"
    )
    handler = AntigravityGatewayHandler(
        cfg,
        usage_recorder=recorder,  # type: ignore[arg-type]
        transport=httpx.MockTransport(_inner),
        title_exempt_prefixes=title_exempt_prefixes,
    )
    app = FastAPI()
    app.state.antigravity_handler = handler
    register_antigravity_gateway_routes(app, handler)

    with TestClient(app) as client:
        yield client, captured, recorder


def test_nonstream_passthrough_and_record() -> None:
    upstream_body = {
        "response": {
            "responseId": "resp-e2e",
            "modelVersion": "gemini-3.8-flash",
            "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 4},
        },
        "traceId": "t",
    }

    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=upstream_body)

    for client, captured, recorder in _make_app(route):
        r = client.post(
            "/api/antigravity/v1internal:generateContent?alt=json",
            content=_envelope_body(),
            headers={"authorization": "Bearer ya29.test-token"},
        )
        assert r.status_code == 200
        assert r.json() == upstream_body  # 字节级（JSON 等价）透传

        assert len(captured) == 1
        upstream = captured[0]
        assert (
            str(upstream.url)
            == "https://daily-cloudcode-pa.googleapis.com/v1internal:generateContent?alt=json"
        )
        assert upstream.headers.get("authorization") == "Bearer ya29.test-token"
        assert upstream.headers.get("accept-encoding") == "identity"
        # 请求体未改写
        assert json.loads(upstream.content) == json.loads(_envelope_body())

        assert len(recorder.calls) == 1
        call = recorder.calls[0]
        assert call["vendor"] == VENDOR_LABEL
        assert call["client_category"] == CLIENT_CATEGORY
        assert call["operation"] == "generate_content"
        assert call["session_key"] == "3f2a1b0c-9d8e-4f7a-b6c5-d4e3f2a1b0c9"
        assert call["model_served"] == "gemini-3.8-flash"
        assert call["usage"]["input_tokens"] == 9
        assert call["usage"]["output_tokens"] == 4


def test_stream_passthrough_and_record() -> None:
    frames = [
        b'data: {"response": {"responseId": "resp-s1", "candidates": [{"content": {"parts": [{"text": "hi"}]}}]}, "traceId": "t0"}\n\n',
        b'data: {"response": {"modelVersion": "gemini-3.8-flash", "usageMetadata": {"promptTokenCount": 42, "candidatesTokenCount": 13, "thoughtsTokenCount": 17}}, "traceId": "t1"}\n\n',
        b"data: [DONE]\n\n",
    ]
    sse_body = b"".join(frames)

    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=sse_body,
            headers={"content-type": "text/event-stream"},
        )

    for client, captured, recorder in _make_app(route):
        with client.stream(
            "POST",
            "/api/antigravity/v1internal:streamGenerateContent?alt=sse",
            content=_envelope_body(),
        ) as resp:
            assert resp.status_code == 200
            received = b"".join(resp.iter_raw())
        assert received == sse_body  # SSE 字节级透传

        assert len(recorder.calls) == 1
        call = recorder.calls[0]
        assert call["operation"] == "generate_content"
        assert call["session_key"] == "3f2a1b0c-9d8e-4f7a-b6c5-d4e3f2a1b0c9"
        assert call["usage"]["input_tokens"] == 42
        assert call["usage"]["output_tokens"] == 13
        assert call["extra_usage"] == {"thoughts_tokens": 17}
        assert call["model_served"] == "gemini-3.8-flash"
        # 流式 evidence 归档非空（usage 帧 → _usage_evidence → log_evidence）
        assert call["evidence_records"], "streaming usage evidence must not be empty"
        assert call["evidence_records"][0]["vendor"] == VENDOR_LABEL


def test_upstream_unreachable_records_failure() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    for client, captured, recorder in _make_app(route):
        r = client.post(
            "/api/antigravity/v1internal:generateContent",
            content=_envelope_body(),
        )
        assert r.status_code == 502
        assert r.json()["error"]["type"] == "api_error"
        assert len(recorder.calls) == 1
        call = recorder.calls[0]
        assert call["success"] is False
        assert call["client_category"] == CLIENT_CATEGORY
        assert call["session_key"] == "3f2a1b0c-9d8e-4f7a-b6c5-d4e3f2a1b0c9"
        assert call["extra_usage"]["failure_reason"]


def test_disabled_returns_404() -> None:
    def route(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("upstream must not be reached when disabled")

    cfg = AntigravityGatewayConfig(enabled=False)
    for client, captured, recorder in _make_app(route, config=cfg):
        r = client.post("/api/antigravity/v1internal:generateContent", content=b"{}")
        assert r.status_code == 404
        assert r.json()["error"]["type"] == "not_found"
        assert captured == []
        assert recorder.calls == []


def test_upstream_error_status_passthrough() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"code": 403, "message": "denied"}})

    for client, captured, recorder in _make_app(route):
        r = client.post(
            "/api/antigravity/v1internal:generateContent", content=_envelope_body()
        )
        assert r.status_code == 403
        assert r.json()["error"]["message"] == "denied"
        assert recorder.calls[0]["success"] is False


def test_non_envelope_request_still_relays() -> None:
    """非信封请求体（如 loadCodeAssist 等其他 v1internal 端点）照常透传."""

    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"metadata": {}})

    for client, captured, recorder in _make_app(route):
        r = client.post(
            "/api/antigravity/v1internal:loadCodeAssist", content=b'{"meta": true}'
        )
        assert r.status_code == 200
        call = recorder.calls[0]
        assert call["session_key"] == ""
        assert call["model_served"] == "unknown"
        assert call["operation"] == "load_code_assist"


def test_parse_request_envelope_session_fallbacks() -> None:
    # 无 Conversation ID → agent/antigravity/{sid}/{seq} 第三段
    env = parse_request_envelope(
        _envelope_body(request_id="agent/antigravity/feedface00112233/9").replace(
            b'"contents": [], "systemInstruction": {"parts": [{"text": "<user_information>Conversation ID: 3f2a1b0c-9d8e-4f7a-b6c5-d4e3f2a1b0c9</user_information>"}]}, "sessionId": "-3750763034362895579"',
            b'"contents": []',
        )
    )
    assert env.session_key == "feedface00112233"
    # 原生抓包形态 agent/{uuid}
    env2 = parse_request_envelope(
        _envelope_body(request_id="agent/8d3f2a10-1234-4abc-9def-aabbccddeeff").replace(
            b'"contents": [], "systemInstruction": {"parts": [{"text": "<user_information>Conversation ID: 3f2a1b0c-9d8e-4f7a-b6c5-d4e3f2a1b0c9</user_information>"}]}, "sessionId": "-3750763034362895579"',
            b'"contents": []',
        )
    )
    assert env2.session_key == "8d3f2a10-1234-4abc-9def-aabbccddeeff"


def test_extract_v1internal_usage_count_tokens() -> None:
    r = extract_v1internal_usage(
        {"response": {"totalTokens": 11}, "traceId": "tc", "metadata": {}}
    )
    assert r.input_tokens == 11
    assert r.evidence_kind == "v1internal_count_tokens"


def test_stream_accumulator_multiline_and_crlf_frames() -> None:
    """真实流存在 pretty-printed 多行 data 帧 + CRLF 行尾（bili #3331）."""
    acc = V1InternalStreamAccumulator()
    payload = {
        "response": {
            "responseId": "resp-m",
            "modelVersion": "gemini-4-argon",
            "usageMetadata": {"promptTokenCount": 77, "candidatesTokenCount": 21},
        },
        "traceId": "tm",
        "metadata": {},
    }
    pretty = json.dumps(payload, indent=2)
    chunk = ("data: " + pretty.replace("\n", "\ndata: ") + "\r\n\r\n").encode()
    acc.feed(chunk)
    extraction, _ = acc.finalize(vendor=VENDOR_LABEL, model_served="")
    assert extraction.input_tokens == 77
    assert extraction.output_tokens == 21
    assert extraction.model_served == "gemini-4-argon"
    assert extraction.request_id == "resp-m"


def test_classify_control_plane_endpoints() -> None:
    from coding.proxy.antigravity_gateway.operation import classify_v1internal_path

    assert classify_v1internal_path("POST", "/v1internal:fetchUserInfo") == "user.info"
    assert (
        classify_v1internal_path("POST", "/v1internal:retrieveUserQuotaSummary")
        == "quota.summary"
    )
    assert (
        classify_v1internal_path("POST", "/v1internal:fetchAdminControls")
        == "admin_controls"
    )
    assert (
        classify_v1internal_path("POST", "/v1internal:writeTrajectoryAcls")
        == "write_trajectory_acls"
    )


@pytest.mark.asyncio
async def test_usage_recorder_evidence_gate_for_antigravity() -> None:
    """client_category='antigravity' 的 evidence 全量归档 gate（真 UsageRecorder 驱动）."""
    from unittest.mock import AsyncMock

    from coding.proxy.model.vendor import UsageInfo
    from coding.proxy.routing.usage_recorder import UsageRecorder

    token_logger = AsyncMock()
    token_logger.log = AsyncMock()
    token_logger.log_evidence = AsyncMock()
    recorder = UsageRecorder(token_logger=token_logger, pricing_table=None)

    evidence = [
        {
            "vendor": VENDOR_LABEL,
            "request_id": "r",
            "model_served": "m",
            "evidence_kind": "v1internal_usage_metadata",
            "raw_usage_json": "{}",
            "parsed_input_tokens": 1,
            "parsed_output_tokens": 2,
            "parsed_cache_creation_tokens": 0,
            "parsed_cache_read_tokens": 0,
            "cache_signal_present": False,
            "source_field_map_json": "{}",
        }
    ]
    await recorder.record(
        vendor=VENDOR_LABEL,
        model_requested="m",
        model_served="m",
        usage=UsageInfo(input_tokens=1, output_tokens=2, request_id="r"),
        duration_ms=5,
        success=True,
        failover=False,
        evidence_records=evidence,
        client_category=CLIENT_CATEGORY,
        operation="generate_content",
        endpoint="/v1internal:generateContent",
    )
    token_logger.log.assert_awaited_once()
    token_logger.log_evidence.assert_awaited_once_with(**evidence[0])


def test_nonstream_aread_failure_records_failure() -> None:
    """非流式读体阶段断连：502 + failure 落账（与 send 阶段同口径）."""

    class _BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[override]
            yield b'{"response": {"resp'
            raise httpx.ReadError("connection reset mid-body")

    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_BrokenStream())

    for client, captured, recorder in _make_app(route):
        r = client.post(
            "/api/antigravity/v1internal:generateContent",
            content=_envelope_body(),
        )
        assert r.status_code == 502
        assert r.json()["error"]["type"] == "api_error"
        assert len(recorder.calls) == 1
        call = recorder.calls[0]
        assert call["success"] is False
        assert call["client_category"] == CLIENT_CATEGORY
        assert call["session_key"] == "3f2a1b0c-9d8e-4f7a-b6c5-d4e3f2a1b0c9"
        assert "connection reset" in call["extra_usage"]["failure_reason"]


# ── 信封：首个 user 回合文本与客户端标题 ───────────────────────


def test_envelope_collects_first_user_content_texts() -> None:
    env = parse_request_envelope(_shell_body())
    assert env.session_key == _CONV_ID
    # 只取首个 user Content 的 text part；model 回合与 functionResponse 回合不进候选
    assert env.user_texts == (_SHELL_TEXT,)
    assert env.request_type == "agent"
    assert env.content_roles == ()
    assert hash(env)  # frozen dataclass + tuple 字段保持可哈希


def test_envelope_treats_missing_role_as_user() -> None:
    """Gemini 的 role 可省略，省略即 user 语义."""
    body = _envelope_body(
        contents=[
            {"parts": [{"text": "  "}, {"text": _SHELL_TEXT}]},
            {
                "role": "user",
                "parts": [{"text": "<USER_REQUEST>后续回合</USER_REQUEST>"}],
            },
        ]
    )
    env = parse_request_envelope(body)
    # 纯空白 part 丢弃；第二个 user Content 不看
    assert env.user_texts == (_SHELL_TEXT,)


def test_envelope_ignores_model_content_and_later_user_turns() -> None:
    body = _envelope_body(
        contents=[
            {
                "role": "model",
                "parts": [{"text": "<USER_REQUEST>model 说的</USER_REQUEST>"}],
            },
            {
                "role": "USER",
                "parts": [{"text": "<USER_REQUEST>开篇意图</USER_REQUEST>"}],
            },
            {"role": "user", "parts": [{"text": "<USER_REQUEST>继续</USER_REQUEST>"}]},
        ]
    )
    env = parse_request_envelope(body)
    assert env.user_texts == ("<USER_REQUEST>开篇意图</USER_REQUEST>",)


def test_envelope_skips_parts_without_usable_text() -> None:
    body = _envelope_body(
        contents=[
            {
                "role": "user",
                "parts": [
                    {"functionResponse": {"name": "view", "response": {}}},
                    {"inlineData": {"mimeType": "image/png", "data": "AA=="}},
                    {"text": 42},
                    "not-a-part",
                    {"text": _USER_TEXT},
                ],
            }
        ]
    )
    env = parse_request_envelope(body)
    assert env.user_texts == (_USER_TEXT,)


_CONV_LINE = {"parts": [{"text": "Conversation ID: " + _CONV_ID}]}


@pytest.mark.parametrize(
    ("inner_request", "expected_key"),
    [
        # request 非 dict：会话 key 落到 requestId 派生（agent/x/1 → x）
        ("not-a-dict", "x"),
        # contents 缺失
        ({"systemInstruction": _CONV_LINE}, _CONV_ID),
        # contents 非 list
        (
            {
                "contents": {"role": "user", "parts": [{"text": _SHELL_TEXT}]},
                "systemInstruction": _CONV_LINE,
            },
            _CONV_ID,
        ),
        # parts 非 list
        (
            {
                "contents": [{"role": "user", "parts": "not-a-list"}],
                "systemInstruction": _CONV_LINE,
            },
            _CONV_ID,
        ),
    ],
)
def test_envelope_malformed_shapes_yield_no_texts(
    inner_request: Any, expected_key: str
) -> None:
    """contents 缺失 / 非 list / parts 非 list 时不成题，也不抛异常."""
    body = json.dumps(
        {"model": "m", "requestId": "agent/x/1", "request": inner_request}
    )
    env = parse_request_envelope(body.encode())
    assert env.session_key == expected_key
    assert env.user_texts == ()


def test_envelope_reports_roles_when_session_has_no_user_text() -> None:
    """带会话 key 却没有 user 文本时带出 role 分布（DEBUG 取证用）."""
    body = _envelope_body(
        contents=[
            {"role": "model", "parts": [{"text": "x"}]},
            {"role": "Function", "parts": [{"text": "y"}]},
            {"parts": []},
        ]
    )
    env = parse_request_envelope(body)
    assert env.user_texts == ()
    assert env.content_roles == ("model", "function", "<unset>")
    # 无会话 key 的辅助请求（控制面等）不取 role 分布
    helper = parse_request_envelope(
        json.dumps(
            {
                "model": "m",
                "requestId": "req/1",
                "request": {"contents": [{"role": "user", "parts": [{"text": "t"}]}]},
            }
        ).encode()
    )
    assert helper.session_key == ""
    assert helper.user_texts == ("t",)
    assert helper.content_roles == ()


def test_envelope_ignores_referenced_conversation_title_line() -> None:
    """``Conversation ID: <uuid>, Title: <title>`` 只用于描述被引用的其它会话（scope item），
    不是本会话的自带标题：会话身份取无 Title 的自我标识行，标题不采（#326 静态取证）。"""
    env = parse_request_envelope(_shell_body(referenced_title="Login Contrast Fix"))
    assert env.session_key == _CONV_ID
    assert not hasattr(env, "client_title")
    # 只有带 Title 的行时不得据其成键
    only = json.dumps(
        {
            "requestId": "agent/x/1",
            "request": {
                "systemInstruction": {
                    "parts": [
                        {
                            "text": "Conversation ID: 11111111-2222-3333-4444-555555555555, Title: Other"
                        }
                    ]
                }
            },
        }
    ).encode()
    assert parse_request_envelope(only).session_key == "x"  # 回退到 requestId 派生


def test_envelope_carries_request_type_for_debug_evidence() -> None:
    env = parse_request_envelope(_shell_body(request_type="REQUEST_TYPE_CASCADE"))
    assert env.request_type == "REQUEST_TYPE_CASCADE"
    assert parse_request_envelope(_shell_body(request_type="")).request_type == ""


# ── 标题准入规则（fail-closed） ─────────────────────────────────


def test_title_takes_user_request_inner_text_only() -> None:
    """只取壳内原文：本地时间、模式策略等注入块与标签都不进标题."""
    result = derive_session_title([_SHELL_TEXT])
    assert result.title == _USER_TEXT
    assert result.skipped == ()
    # 壳与注入块分属两个 part 时同样只认壳
    metadata = "<ADDITIONAL_METADATA>The current local time is: 2026-12-03</ADDITIONAL_METADATA>"
    result = derive_session_title(
        [f"<USER_REQUEST>\n{_USER_TEXT}\n</USER_REQUEST>", metadata]
    )
    assert result.title == _USER_TEXT


def test_title_empty_or_unclosed_shell_is_skipped() -> None:
    assert derive_session_title(["<USER_REQUEST>\n   \n</USER_REQUEST>"]) == (
        "",
        ("EMPTY_SHELL",),
    )
    assert derive_session_title([f"<USER_REQUEST>\n{_USER_TEXT}\n"]) == (
        "",
        ("UNCLOSED_SHELL",),
    )


def test_title_shell_must_open_the_text() -> None:
    """壳不在开头时不取壳内文，整条按裸文本处理."""
    assert derive_session_title([f"ok <USER_REQUEST>{_USER_TEXT}</USER_REQUEST>"]) == (
        "",
        ("BARE_TEXT",),
    )


def test_title_lookalike_tags_are_not_shells() -> None:
    assert derive_session_title([f"<USER_REQUESTS>{_USER_TEXT}</USER_REQUESTS>"]) == (
        "",
        ("XML_BLOCK:USER_REQUESTS",),
    )
    assert derive_session_title([f"<USER_REQUEST-X>{_USER_TEXT}</USER_REQUEST-X>"]) == (
        "",
        ("XML_BLOCK:USER_REQUEST-X",),
    )


def test_title_open_tag_may_carry_attributes() -> None:
    result = derive_session_title(
        [f'<USER_REQUEST lang="zh">{_USER_TEXT}</USER_REQUEST>']
    )
    assert result.title == _USER_TEXT


def test_title_two_shells_in_one_part_take_first_closed_shell() -> None:
    """同一 text part 出现两个壳：只取第一个闭合壳，不把中段标签字面量与第二个壳截进标题
    （#329 review 复核形态③：此前首个开标签到最后一个闭标签，标题带标签字面量）."""
    result = derive_session_title(
        [
            "<USER_REQUEST>第一个请求</USER_REQUEST>说明文字<USER_REQUEST>第二个请求</USER_REQUEST>"
        ]
    )
    assert result.title == "第一个请求"
    # 原文里引用了闭合标签字面量：按第一个闭合标签截断（宁可短，不带标签字面量）
    result = derive_session_title(
        ["<USER_REQUEST>explain </USER_REQUEST> means\n</USER_REQUEST>"]
    )
    assert result.title == "explain"
    # 第一个壳为空时不跳到第二个壳（空壳即不成题）
    result = derive_session_title(
        ["<USER_REQUEST>  </USER_REQUEST><USER_REQUEST>x</USER_REQUEST>"]
    )
    assert result == ("", ("EMPTY_SHELL",))


def test_title_unknown_xml_block_is_skipped() -> None:
    assert derive_session_title(
        ["<environment_context><cwd>/Users/someone/proj</cwd></environment_context>"]
    ) == ("", ("XML_BLOCK:environment_context",))


def test_title_bare_text_is_skipped() -> None:
    assert derive_session_title(["You are a conversation title generator."]) == (
        "",
        ("BARE_TEXT",),
    )
    system_message = (
        "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n"
        "<SYSTEM_MESSAGE>\nSkill loaded.\n</SYSTEM_MESSAGE>"
    )
    assert derive_session_title([system_message]) == ("", ("BARE_TEXT:system_message",))


def test_title_compacted_history_never_titles() -> None:
    """压缩后首见的会话整条不成题：其后的壳只是当轮请求，成题即被中段文本永久占位."""
    compacted = (
        "<COMPACTED_HISTORY>\nSteps up to STEP_10 were compacted to fit the context "
        "window. Preserved below: the initial user request…\n</COMPACTED_HISTORY>"
    )
    shell = "<USER_REQUEST>继续</USER_REQUEST>"
    for texts in ([compacted, shell], [compacted], [shell, compacted]):
        assert derive_session_title(texts) == ("", ("COMPACTED_HISTORY_BLOCK",))


def test_title_exempt_prefix_applies() -> None:
    assert derive_session_title([_SHELL_TEXT], ["修复登录"]) == (
        "",
        ("EXEMPT_OR_SANITIZED",),
    )
    assert derive_session_title([_SHELL_TEXT], ["不会命中"]).title == _USER_TEXT


def test_title_inherits_length_cap_and_whitespace_folding() -> None:
    long_inner = "很长的需求描述" * 200
    result = derive_session_title([f"<USER_REQUEST>\n{long_inner}\n</USER_REQUEST>"])
    assert len(result.title) == 600
    result = derive_session_title(
        ["<USER_REQUEST>\n第一行  换行\n\t第二行 🚀\n</USER_REQUEST>"]
    )
    assert result.title == "第一行 换行 第二行 🚀"


def test_title_keeps_inner_tag_text_as_is() -> None:
    """壳内以标签开头的原文照单成题（与 cc 链路共用推导器，不做专属清洗）."""
    result = derive_session_title(
        [f'<USER_REQUEST>\n<SKILL name="x">技能</SKILL> {_USER_TEXT}\n</USER_REQUEST>']
    )
    assert result.title == f'<SKILL name="x">技能</SKILL> {_USER_TEXT}'


# ── handler：响应后写标题 ──────────────────────────────────────

_HANDLER_LOGGER = "coding.proxy.antigravity_gateway.handler"


def _ok_route(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "response": {
                "responseId": "resp-ok",
                "modelVersion": "gemini-4-hydrogen",
                "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 4},
            },
            "traceId": "t",
        },
    )


def test_nonstream_writes_session_title() -> None:
    for client, captured, recorder in _make_app(_ok_route):
        r = client.post(
            "/api/antigravity/v1internal:generateContent", content=_shell_body()
        )
        assert r.status_code == 200
    assert recorder.title_calls == [(_CONV_ID, _USER_TEXT)]
    assert recorder.calls[0]["session_key"] == _CONV_ID


def test_stream_writes_session_title() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=(
                b'data: {"response": {"responseId": "resp-s", "usageMetadata": '
                b'{"promptTokenCount": 42, "candidatesTokenCount": 13}}, "traceId": "t"}\n\n'
            ),
            headers={"content-type": "text/event-stream"},
        )

    for client, captured, recorder in _make_app(route):
        with client.stream(
            "POST",
            "/api/antigravity/v1internal:streamGenerateContent?alt=sse",
            content=_shell_body(),
        ) as resp:
            assert resp.status_code == 200
            resp.read()
    assert recorder.title_calls == [(_CONV_ID, _USER_TEXT)]


@pytest.mark.parametrize("failure", ["connect", "aread"])
def test_upstream_failure_still_writes_session_title(failure: str) -> None:
    """上游不可达与读体断连都落 502：会话照常进 Sessions 页，标题也要在."""

    class _BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):  # type: ignore[override]
            yield b'{"response": {"resp'
            raise httpx.ReadError("connection reset mid-body")

    def route(request: httpx.Request) -> httpx.Response:
        if failure == "connect":
            raise httpx.ConnectError("refused")
        return httpx.Response(200, stream=_BrokenStream())

    for client, captured, recorder in _make_app(route):
        r = client.post(
            "/api/antigravity/v1internal:generateContent", content=_shell_body()
        )
        assert r.status_code == 502
    assert recorder.title_calls == [(_CONV_ID, _USER_TEXT)]
    assert len(recorder.calls) == 1


def test_no_title_without_conversation_id_or_user_text() -> None:
    for client, captured, recorder in _make_app(_ok_route):
        # 非信封体
        r = client.post(
            "/api/antigravity/v1internal:loadCodeAssist", content=b'{"meta": true}'
        )
        assert r.status_code == 200
        # 有 user 文本（裸模板或壳内文）但没有 Conversation ID 的辅助请求
        for text in (
            "You are a conversation title generator.",
            f"<USER_REQUEST>{_USER_TEXT}</USER_REQUEST>",
        ):
            r = client.post(
                "/api/antigravity/v1internal:streamGenerateContent",
                content=_envelope_body(
                    request_id="req/1",
                    contents=[{"role": "user", "parts": [{"text": text}]}],
                ).replace(
                    b"<user_information>Conversation ID: "
                    + _CONV_ID.encode()
                    + b"</user_information>",
                    b"",
                ),
            )
            assert r.status_code == 200
        # 带会话 key 但没有 user 文本
        r = client.post(
            "/api/antigravity/v1internal:countTokens", content=_envelope_body()
        )
        assert r.status_code == 200
    assert len(recorder.calls) == 4
    assert recorder.title_calls == []


def test_exempt_prefixes_reach_gateway_handler(
    caplog: pytest.LogCaptureFixture,
) -> None:
    for client, captured, recorder in _make_app(
        _ok_route, title_exempt_prefixes=[" 修复登录 ", "", "修复登录"]
    ):
        with caplog.at_level(logging.DEBUG):
            r = client.post(
                "/api/antigravity/v1internal:generateContent", content=_shell_body()
            )
        assert r.status_code == 200
    assert recorder.title_calls == []
    assert len(recorder.calls) == 1

    # 本模块只记原因码；候选前 60 字符由共用推导器按 cc 链路既有口径记 DEBUG
    def logs_from(logger_name: str) -> list[str]:
        return [rec.getMessage() for rec in caplog.records if rec.name == logger_name]

    handler_logs = logs_from(_HANDLER_LOGGER)
    assert any("reason=EXEMPT_OR_SANITIZED" in m for m in handler_logs)
    assert not any(_USER_TEXT in m for m in handler_logs)
    deriver_logs = logs_from("coding.proxy.routing.session_title")
    assert any(
        "skipped by exempt prefix" in m and _USER_TEXT in m for m in deriver_logs
    )


def test_title_write_failure_does_not_affect_passthrough(
    caplog: pytest.LogCaptureFixture,
) -> None:
    for client, captured, recorder in _make_app(_ok_route):
        recorder.set_session_title = AsyncMock(  # type: ignore[method-assign]
            side_effect=sqlite3.OperationalError("database is locked")
        )
        with caplog.at_level(logging.WARNING, logger=_HANDLER_LOGGER):
            r = client.post(
                "/api/antigravity/v1internal:generateContent", content=_shell_body()
            )
        assert r.status_code == 200
        assert r.json()["response"]["responseId"] == "resp-ok"
        assert len(recorder.calls) == 1
    warnings = [rec for rec in caplog.records if rec.levelno == logging.WARNING]
    assert len(warnings) == 1
    # 只留异常类型名与会话 key 前缀，不落标题正文
    assert "OperationalError" in warnings[0].getMessage()
    assert _USER_TEXT not in warnings[0].getMessage()


def test_recorder_without_title_method_still_relays(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _NoTitleRecorder(_StubRecorder):
        @property
        def set_session_title(self):  # type: ignore[override]
            raise AttributeError("set_session_title")

    recorder = _NoTitleRecorder()
    handler = AntigravityGatewayHandler(
        AntigravityGatewayConfig(enabled=True),
        usage_recorder=recorder,  # type: ignore[arg-type]
        transport=httpx.MockTransport(_ok_route),
    )
    app = FastAPI()
    register_antigravity_gateway_routes(app, handler)
    with (
        TestClient(app) as client,
        caplog.at_level(logging.WARNING, logger=_HANDLER_LOGGER),
    ):
        r = client.post(
            "/api/antigravity/v1internal:generateContent", content=_shell_body()
        )
        assert r.status_code == 200
    assert len(recorder.calls) == 1
    assert any(
        "session title write failed" in rec.getMessage() for rec in caplog.records
    )


@pytest.mark.asyncio
async def test_cancelled_error_propagates_from_title_write() -> None:
    class _CancelRecorder(_StubRecorder):
        async def set_session_title(self, session_key: str, title: str) -> bool:
            raise asyncio.CancelledError()

    recorder = _CancelRecorder()
    handler = AntigravityGatewayHandler(
        AntigravityGatewayConfig(enabled=True),
        usage_recorder=recorder,  # type: ignore[arg-type]
    )
    envelope = parse_request_envelope(_shell_body())
    with pytest.raises(asyncio.CancelledError):
        await handler._record_usage(
            operation="generate_content",
            endpoint="/v1internal:streamGenerateContent",
            duration_ms=1,
            status=200,
            extraction=ExtractionResult(model_served="m"),
            evidence_records=None,
            envelope=envelope,
        )
    assert recorder.calls == []


def test_client_disconnect_mid_stream_still_writes_title() -> None:
    """取消生成（GeneratorExit）时 finally 仍结算：用量与标题都不丢."""

    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b'data: {"response": {"candidates": []}}\n\n' * 50,
            headers={"content-type": "text/event-stream"},
        )

    for client, captured, recorder in _make_app(route):
        with client.stream(
            "POST",
            "/api/antigravity/v1internal:streamGenerateContent?alt=sse",
            content=_shell_body(),
        ) as resp:
            next(resp.iter_raw())
    assert recorder.title_calls == [(_CONV_ID, _USER_TEXT)]
    assert len(recorder.calls) == 1


def test_title_skip_reasons_logged_at_debug(
    caplog: pytest.LogCaptureFixture,
) -> None:
    compacted = (
        "<COMPACTED_HISTORY>Steps up to STEP_10 were compacted.</COMPACTED_HISTORY>"
    )
    for client, captured, recorder in _make_app(_ok_route):
        with caplog.at_level(logging.DEBUG, logger=_HANDLER_LOGGER):
            client.post(
                "/api/antigravity/v1internal:generateContent",
                content=_envelope_body(
                    contents=[{"role": "user", "parts": [{"text": compacted}]}]
                ),
            )
            # 只有 model 回合：没有 user 文本，带出 role 分布
            client.post(
                "/api/antigravity/v1internal:generateContent",
                content=_envelope_body(
                    contents=[{"role": "model", "parts": [{"text": "x"}]}]
                ),
            )
            client.post(
                "/api/antigravity/v1internal:generateContent",
                content=_shell_body(referenced_title="Login Contrast Fix"),
            )
    messages = [rec.getMessage() for rec in caplog.records]
    assert any(
        "reason=COMPACTED_HISTORY_BLOCK" in m
        and _CONV_ID[:12] in m
        and compacted not in m
        for m in messages
    )
    assert any(
        "reason=NO_USER_CONTENT roles=model request_type=agent" in m for m in messages
    )
    assert any("request_type=agent" in m for m in messages)
    # 被 "Title:" 行描述的是别的会话：既不改会话身份，也不进日志
    assert not any("Login Contrast Fix" in m for m in messages)


def test_session_key_prefix_is_log_safe(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """②③级回退 key 取自客户端 requestId：入日志的前缀不留换行等控制字符."""
    body = json.dumps(
        {
            "model": "m",
            "requestId": "agent/abc\nFORGED-LINE admin=x/1",
            "request": {"contents": [{"role": "model", "parts": [{"text": "x"}]}]},
        }
    ).encode()
    for client, captured, recorder in _make_app(_ok_route):
        with caplog.at_level(logging.DEBUG, logger=_HANDLER_LOGGER):
            r = client.post("/api/antigravity/v1internal:generateContent", content=body)
        assert r.status_code == 200
    # 落账 key 不变，只有日志形态被净化
    assert recorder.calls[0]["session_key"] == "abc\nFORGED-LINE admin=x"
    messages = [rec.getMessage() for rec in caplog.records]
    assert any("session=abc?FORGED-L reason=NO_USER_CONTENT" in m for m in messages)
    assert not any("\n" in m for m in messages)


# ── 落库集成与 app 接线 ────────────────────────────────────────


def _gateway_config(**extra: Any) -> ProxyConfig:
    return ProxyConfig(
        vendors=[{"vendor": "anthropic", "enabled": True}],
        antigravity_gateway={"enabled": True},
        **extra,
    )


def test_sessions_api_returns_gateway_title() -> None:
    """真实 UsageRecorder + TokenLogger：标题落 session_meta，Sessions API 可见."""
    app = create_app(_gateway_config())
    # handler 的 httpx client 懒建，首请求前注入 transport 即可，无需改产品代码
    app.state.antigravity_handler._transport = httpx.MockTransport(_ok_route)
    with TestClient(app, base_url="http://127.0.0.1:3392") as client:
        r = client.post(
            "/api/antigravity/v1internal:generateContent", content=_shell_body()
        )
        assert r.status_code == 200
        sessions = client.get("/api/dashboard/sessions?hours=24&limit=20").json()[
            "sessions"
        ]
    assert [(s["session_key"], s["title"]) for s in sessions] == [
        (_CONV_ID, _USER_TEXT)
    ]


def test_app_wires_exempt_prefixes_into_gateway_handler() -> None:
    app = create_app(
        _gateway_config(
            session_policies={"title_exempt_prefixes": [" # 目标 ", "", "# 目标"]}
        )
    )
    assert app.state.antigravity_handler._title_exempt_prefixes == ("# 目标",)


# ── #329：压缩后首见与 sub-agent 形态 ───────────────────────────────

_COMPACTION_PREAMBLE = (
    "<COMPACTED_HISTORY>\nSteps up to STEP_10 were compacted to fit the context window. "
    "Preserved below: the initial user request, the latest agent checkpoint summary, "
    "user messages, and a one-line log of the agent's actions. Tool outputs and agent "
    "reasoning from this range are omitted.\n"
)
_SUBAGENT_TEXT = (
    "The following is a <SYSTEM_MESSAGE> not actually sent by the user. It is provided "
    "by the system as important information to pay attention to.\n\n<SYSTEM_MESSAGE>\n"
    "[Message] timestamp=2026-09-30T07:37:10Z sender=db12190c-9c51-4f39-8908-dbd5cc23f246 "
    "priority=MESSAGE_PRIORITY_HIGH content=分析 guided-learn 与 preening-substrate 的差距并给出蓝图\n"
    "具体要求：\n1. 识别设计模式\n</SYSTEM_MESSAGE>"
)


def test_title_compacted_history_with_initial_user_request_shell() -> None:
    """压缩块内带 <INITIAL_USER_REQUEST> 且内文是壳：取壳内文成题（客户端 buildCompactedHistory 模板）."""
    text = (
        _COMPACTION_PREAMBLE
        + "<INITIAL_USER_REQUEST>\n<USER_REQUEST>\n修复登录页对比度\n</USER_REQUEST>\n"
        "</INITIAL_USER_REQUEST>\n<LATEST_AGENT_CHECKPOINT>\n…\n</LATEST_AGENT_CHECKPOINT>\n"
        "<USER_MESSAGES>\n继续\n</USER_MESSAGES>\n</COMPACTED_HISTORY>"
    )
    result = derive_session_title([text])
    assert result.title == "修复登录页对比度"
    assert result.skipped == ()


def test_title_compacted_history_initial_request_bare_is_skipped() -> None:
    """<INITIAL_USER_REQUEST> 内文不是壳：沿用同一准入规则，不成题并留原因码."""
    text = (
        _COMPACTION_PREAMBLE
        + "<INITIAL_USER_REQUEST>\n裸文本的首请求\n</INITIAL_USER_REQUEST>\n"
        "</COMPACTED_HISTORY>"
    )
    assert derive_session_title([text]) == (
        "",
        ("COMPACTED_HISTORY_BLOCK", "INITIAL_USER_REQUEST:NO_SHELL"),
    )
    # 没有 INITIAL 块 / 未闭合：整条不成题
    assert derive_session_title([_COMPACTION_PREAMBLE + "</COMPACTED_HISTORY>"]) == (
        "",
        ("COMPACTED_HISTORY_BLOCK",),
    )
    assert derive_session_title(
        [
            _COMPACTION_PREAMBLE
            + "<INITIAL_USER_REQUEST>\n<USER_REQUEST>x</USER_REQUEST>"
        ]
    ) == ("", ("COMPACTED_HISTORY_BLOCK", "INITIAL_USER_REQUEST_UNCLOSED"))


def test_title_compacted_anywhere_in_first_turn_blocks() -> None:
    """review 复核形态①②：压缩块落在壳内、或裸文本说明在前再接壳，都不成题（标题不是压缩摘要 / 中段请求）."""
    inside_shell = (
        "<USER_REQUEST>\n"
        + _COMPACTION_PREAMBLE
        + "</COMPACTED_HISTORY>\n</USER_REQUEST>"
    )
    assert derive_session_title([inside_shell]) == ("", ("COMPACTED_HISTORY_BLOCK",))
    bare_then_shell = (
        "以下是之前对话的摘要。\n" + _COMPACTION_PREAMBLE + "</COMPACTED_HISTORY>"
        "\n<USER_REQUEST>中段的某个请求</USER_REQUEST>"
    )
    assert derive_session_title([bare_then_shell]) == ("", ("COMPACTED_HISTORY_BLOCK",))
    # 压缩 part 之后紧跟的壳（当轮请求）也不会被采用：整条首回合不成题
    assert (
        derive_session_title(
            [
                _COMPACTION_PREAMBLE + "</COMPACTED_HISTORY>",
                "<USER_REQUEST>当轮请求</USER_REQUEST>",
            ]
        ).title
        == ""
    )


def test_title_subagent_dispatch_message_body_is_title() -> None:
    """sub-agent 轨迹首条 user 文本 = 固定说明 + <SYSTEM_MESSAGE>[Message] … sender=<父会话> content=<任务>：
    模板头部精确命中时任务正文成题；头部不符仍是 BARE_TEXT:system_message."""
    result = derive_session_title([_SUBAGENT_TEXT])
    assert result.title.startswith("分析 guided-learn 与 preening-substrate 的差距")
    assert result.skipped == ()
    # sender 不是 uuid / 字段顺序不同 → 不命中，不放宽裸文本
    forged = _SUBAGENT_TEXT.replace(
        "sender=db12190c-9c51-4f39-8908-dbd5cc23f246", "sender=root"
    )
    assert derive_session_title([forged]) == ("", ("BARE_TEXT:system_message",))
    # 豁免前缀同样作用于 sub-agent 正文
    assert derive_session_title([_SUBAGENT_TEXT], ["分析 guided-learn"]) == (
        "",
        ("SUBAGENT_MESSAGE", "EXEMPT_OR_SANITIZED"),
    )
    # 空正文
    empty = (
        _SUBAGENT_TEXT[: _SUBAGENT_TEXT.index("content=") + len("content=")]
        + "\n</SYSTEM_MESSAGE>"
    )
    assert derive_session_title([empty]) == ("", ("SUBAGENT_MESSAGE:EMPTY",))


def test_subagent_and_compacted_titles_reach_session_meta(
    caplog: pytest.LogCaptureFixture,
) -> None:
    for client, captured, recorder in _make_app(_ok_route):
        client.post(
            "/api/antigravity/v1internal:generateContent",
            content=_envelope_body(
                contents=[{"role": "user", "parts": [{"text": _SUBAGENT_TEXT}]}],
                request_type="REQUEST_TYPE_CASCADE",
            ),
        )
        assert recorder.title_calls[-1][1].startswith("分析 guided-learn")
        client.post(
            "/api/antigravity/v1internal:generateContent",
            content=_envelope_body(
                contents=[
                    {
                        "role": "user",
                        "parts": [
                            {
                                "text": _COMPACTION_PREAMBLE
                                + "<INITIAL_USER_REQUEST><USER_REQUEST>压缩前的首请求</USER_REQUEST></INITIAL_USER_REQUEST></COMPACTED_HISTORY>"
                            }
                        ],
                    }
                ]
            ),
        )
        assert recorder.title_calls[-1][1] == "压缩前的首请求"


def test_gateway_generate_marks_vendor_activity() -> None:
    """生成类请求成功抵达 → 打 antigravity 活动点（订阅状态据此决定是否探测额度）；
    控制面透传（如 fetchAvailableModels）与上游 4xx 不打点。"""
    from coding.proxy.routing.subscription_signals import (
        get_vendor_idle_seconds,
        reset_vendor_activity,
    )

    reset_vendor_activity()
    try:
        for client, captured, _recorder in _make_app(
            lambda request: httpx.Response(200, json={"response": {}})
        ):
            client.post(
                "/api/antigravity/v1internal:fetchAvailableModels",
                content=b"{}",
                headers={"authorization": "Bearer t"},
            )
            assert get_vendor_idle_seconds("antigravity") is None
            client.post(
                "/api/antigravity/v1internal:generateContent?alt=json",
                content=_envelope_body(),
                headers={"authorization": "Bearer t"},
            )
            assert get_vendor_idle_seconds("antigravity") < 1.0
        reset_vendor_activity()
        for client, captured, _recorder in _make_app(
            lambda request: httpx.Response(403, json={"error": "forbidden"})
        ):
            client.post(
                "/api/antigravity/v1internal:generateContent?alt=json",
                content=_envelope_body(),
                headers={"authorization": "Bearer t"},
            )
            assert get_vendor_idle_seconds("antigravity") is None
    finally:
        reset_vendor_activity()


# ── 在途计数（Model Calling 实时状态） ─────────────────────────


def _in_use(handler: AntigravityGatewayHandler, model: str) -> int:
    return handler.get_diagnostics()["concurrency"][model]["in_use"]


def _sse_frames(count: int) -> list[bytes]:
    return [b'data: {"response": {"candidates": []}}\n\n'] * count


def test_nonstream_generate_is_counted_while_upstream_pending() -> None:
    seen: list[dict[str, Any]] = []
    holder: dict[str, AntigravityGatewayHandler] = {}

    def route(request: httpx.Request) -> httpx.Response:
        seen.append(holder["h"].get_diagnostics())
        return _ok_route(request)

    for client, captured, recorder in _make_app(route):
        handler = holder["h"] = client.app.state.antigravity_handler
        assert handler.get_diagnostics() == {}
        r = client.post(
            "/api/antigravity/v1internal:generateContent", content=_envelope_body()
        )
        assert r.status_code == 200
        assert seen == [
            {
                "concurrency": {
                    "gemini-3.8-flash": {
                        "mode": "monitor",
                        "in_use": 1,
                        "pending": 0,
                        "peak_pending_recent": 0,
                        "limit": None,
                        "available": None,
                    }
                }
            }
        ]
        # 完成后归零，行保留（与 vendor 的 monitor 槽位同口径）
        assert _in_use(handler, "gemini-3.8-flash") == 0


def test_stream_generate_counted_for_whole_stream_without_double_count() -> None:
    during: list[int] = []
    holder: dict[str, AntigravityGatewayHandler] = {}

    async def body():
        yield _sse_frames(1)[0]
        # 流已交给 StreamingResponse：dispatch 的槽位已释放，只剩生成器那一个
        during.append(_in_use(holder["h"], "gemini-3.8-flash"))
        yield b"data: [DONE]\n\n"

    def route(request: httpx.Request) -> httpx.Response:
        during.append(_in_use(holder["h"], "gemini-3.8-flash"))
        return httpx.Response(
            200, content=body(), headers={"content-type": "text/event-stream"}
        )

    for client, captured, recorder in _make_app(route):
        holder["h"] = client.app.state.antigravity_handler
        with client.stream(
            "POST",
            "/api/antigravity/v1internal:streamGenerateContent?alt=sse",
            content=_envelope_body(),
        ) as resp:
            resp.read()
        assert during == [1, 1]
        assert _in_use(holder["h"], "gemini-3.8-flash") == 0
        assert len(recorder.calls) == 1


def test_stream_disconnect_releases_in_flight() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"".join(_sse_frames(50)),
            headers={"content-type": "text/event-stream"},
        )

    for client, captured, recorder in _make_app(route):
        with client.stream(
            "POST",
            "/api/antigravity/v1internal:streamGenerateContent?alt=sse",
            content=_envelope_body(),
        ) as resp:
            next(resp.iter_raw())
        assert _in_use(client.app.state.antigravity_handler, "gemini-3.8-flash") == 0


@pytest.mark.asyncio
async def test_stream_never_iterated_does_not_leak() -> None:
    """流开始前客户端就断开：生成器一次都没跑，在途数也不能多 1."""
    from starlette.requests import Request

    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"".join(_sse_frames(2)),
            headers={"content-type": "text/event-stream"},
        )

    handler = AntigravityGatewayHandler(
        AntigravityGatewayConfig(enabled=True),
        usage_recorder=_StubRecorder(),  # type: ignore[arg-type]
        transport=httpx.MockTransport(route),
    )
    body = _envelope_body()

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": body, "more_body": False}

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "scheme": "http",
            "server": ("127.0.0.1", 3392),
            "path": "/api/antigravity/v1internal:streamGenerateContent",
            "query_string": b"alt=sse",
            "headers": [(b"host", b"127.0.0.1:3392")],
        },
        receive,
    )
    resp = await handler.dispatch("v1internal:streamGenerateContent", request)
    assert resp.media_type == "text/event-stream"
    assert _in_use(handler, "gemini-3.8-flash") == 0
    await resp.body_iterator.aclose()  # type: ignore[attr-defined]
    assert _in_use(handler, "gemini-3.8-flash") == 0
    await handler.aclose()


@pytest.mark.parametrize("failure", ["connect", "aread", "status"])
def test_failed_generate_releases_in_flight(failure: str) -> None:
    class _BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            raise httpx.ReadError("reset")
            yield b""  # pragma: no cover

    def route(request: httpx.Request) -> httpx.Response:
        if failure == "connect":
            raise httpx.ConnectError("refused")
        if failure == "aread":
            return httpx.Response(200, stream=_BrokenStream())
        return httpx.Response(429, json={"error": {"code": 429}})

    for client, captured, recorder in _make_app(route):
        r = client.post(
            "/api/antigravity/v1internal:generateContent", content=_envelope_body()
        )
        assert r.status_code == (429 if failure == "status" else 502)
        assert _in_use(client.app.state.antigravity_handler, "gemini-3.8-flash") == 0


def test_control_plane_and_unknown_model_counting() -> None:
    for client, captured, recorder in _make_app(_ok_route):
        handler = client.app.state.antigravity_handler
        client.post("/api/antigravity/v1internal:loadCodeAssist", content=b"{}")
        client.post("/api/antigravity/v1internal:fetchAvailableModels", content=b"{}")
        assert handler.get_diagnostics() == {}, "控制面不计入在途"
        # 生成请求取不到信封 model：归到 unknown，不丢计数
        client.post("/api/antigravity/v1internal:generateContent", content=b"{}")
        assert list(handler.get_diagnostics()["concurrency"]) == ["unknown"]


def test_status_lists_gateway_as_passthrough_not_tier() -> None:
    app = create_app(_gateway_config())
    app.state.antigravity_handler._transport = httpx.MockTransport(_ok_route)
    with TestClient(app, base_url="http://127.0.0.1:3392") as client:
        assert client.get("/api/status").json()["passthrough"] == []
        client.post(
            "/api/antigravity/v1internal:generateContent", content=_envelope_body()
        )
        status = client.get("/api/status").json()
    assert status["passthrough"] == [
        {
            "name": VENDOR_LABEL,
            "diagnostics": {
                "concurrency": {
                    "gemini-3.8-flash": {
                        "mode": "monitor",
                        "in_use": 0,
                        "pending": 0,
                        "peak_pending_recent": 0,
                        "limit": None,
                        "available": None,
                    }
                }
            },
        }
    ]
    assert VENDOR_LABEL not in [t["name"] for t in status["tiers"]]


def test_status_passthrough_empty_without_gateway() -> None:
    app = create_app(ProxyConfig(vendors=[{"vendor": "anthropic", "enabled": True}]))
    with TestClient(app, base_url="http://127.0.0.1:3392") as client:
        assert client.get("/api/status").json()["passthrough"] == []
