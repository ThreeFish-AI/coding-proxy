"""上游用量的记账：缓存命中的 token 只记一遍，写成 ``null`` 也照样交付。

OpenAI / Gemini 口径的输入总数已经包含缓存命中部分，记账的输入要扣掉它，
原始用量保持原样。从用户碰得到的入口验：原生 API 透传、Antigravity 旁路、
各供应商经 ``/v1/messages``（供应商是真的，只把上游换成 ``MockTransport``）。
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coding.proxy.antigravity_gateway.config import AntigravityGatewayConfig
from coding.proxy.antigravity_gateway.handler import AntigravityGatewayHandler
from coding.proxy.antigravity_gateway.routes import (
    register_antigravity_gateway_routes,
)
from coding.proxy.config.schema import (
    AntigravityConfig,
    CopilotConfig,
    FailoverConfig,
    KimiConfig,
)
from coding.proxy.native_api import NativeProxyHandler
from coding.proxy.native_api.config import NativeApiConfig, NativeProviderConfig
from coding.proxy.native_api.routes import register_native_api_routes
from coding.proxy.routing.model_mapper import ModelMapper
from coding.proxy.routing.router import RequestRouter
from coding.proxy.routing.tier import VendorTier
from coding.proxy.server.routes import register_core_routes
from coding.proxy.vendors.antigravity import AntigravityVendor
from coding.proxy.vendors.copilot import CopilotVendor
from coding.proxy.vendors.kimi import KimiVendor


class _Recorder:
    """替身记账器：只留下 record() 收到的参数。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    @staticmethod
    def build_usage_info(usage: dict[str, Any]) -> dict[str, Any]:
        return usage

    async def record(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)

    async def set_session_title(self, session_key: str, title: str) -> bool:
        return True

    @property
    def tokens(self) -> tuple[int, int]:
        usage = self.calls[-1]["usage"]
        return usage["input_tokens"], usage["cache_read_tokens"]


# ── 上游用量的三种写法 ───────────────────────────────────────


def _chat(total: int, cached: int | None) -> dict:
    usage = {"prompt_tokens": total, "completion_tokens": 2}
    if cached is not None:
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
    return {"usage": usage}


def _responses(total: int, cached: int | None) -> dict:
    usage = {"input_tokens": total, "output_tokens": 2}
    if cached is not None:
        usage["input_tokens_details"] = {"cached_tokens": cached}
    return {"usage": usage}


def _gemini(total: int, cached: int | None) -> dict:
    meta = {"promptTokenCount": total, "candidatesTokenCount": 2}
    if cached is not None:
        meta["cachedContentTokenCount"] = cached
    return {"usageMetadata": meta}


def _v1internal(total: int, cached: int | None) -> dict:
    return {"response": _gemini(total, cached)}


def _flat_cached(total: int, cached: int | None) -> dict:
    usage = {"prompt_tokens": total, "completion_tokens": 2}
    if cached is not None:
        usage["cached_tokens"] = cached
    return {"usage": usage}


def _anthropic(total: int, cached: int | None) -> dict:
    usage = {"input_tokens": total, "output_tokens": 2}
    if cached is not None:
        usage["cache_read_input_tokens"] = cached
    return {"usage": usage}


def _sse(*frames: dict) -> bytes:
    return b"".join(b"data: " + json.dumps(f).encode() + b"\n\n" for f in frames)


def _reply(body: bytes | dict):
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(body, dict):
            return httpx.Response(200, json=body)
        return httpx.Response(
            200, content=body, headers={"content-type": "text/event-stream"}
        )

    return handler


# ── 原生 API 透传 ────────────────────────────────────────────


def _post_native(path: str, upstream: bytes | dict) -> _Recorder:
    recorder = _Recorder()
    provider = NativeProviderConfig(enabled=True, base_url="https://up.invalid")
    handler = NativeProxyHandler(
        NativeApiConfig(openai=provider, gemini=provider, anthropic=provider),
        usage_recorder=recorder,  # type: ignore[arg-type]
        transport=httpx.MockTransport(_reply(upstream)),
    )
    app = FastAPI()
    register_native_api_routes(app, handler)
    with TestClient(app) as client:
        assert client.post(path, json={}).status_code == 200
    return recorder


_NATIVE = {
    "openai_chat": ("/api/openai/v1/chat/completions", _chat),
    "openai_completion": ("/api/openai/v1/completions", _chat),
    "openai_responses": ("/api/openai/v1/responses", _responses),
    "gemini": ("/api/gemini/v1beta/models/g:generateContent", _gemini),
    "openai_unregistered": ("/api/openai/v1/something_new", _flat_cached),
    "gemini_unregistered": ("/api/gemini/v1beta/models/g:somethingNew", _gemini),
}


@pytest.mark.parametrize(("path", "usage"), _NATIVE.values(), ids=_NATIVE)
def test_native_passthrough_counts_cached_tokens_once(path, usage):
    recorder = _post_native(path, usage(100, 60))

    assert recorder.tokens == (40, 60)
    raw = json.loads(recorder.calls[-1]["evidence_records"][0]["raw_usage_json"])
    assert 100 in raw.values()


@pytest.mark.parametrize(("path", "usage"), _NATIVE.values(), ids=_NATIVE)
@pytest.mark.parametrize(
    ("total", "cached", "expected"),
    [(100, None, (100, 0)), (100, 100, (0, 100)), (100, 120, (0, 120))],
    ids=["no_cache", "all_cached", "cached_exceeds_total"],
)
def test_native_passthrough_input_edges(path, usage, total, cached, expected):
    assert _post_native(path, usage(total, cached)).tokens == expected


def test_native_anthropic_input_already_excludes_cache():
    recorder = _post_native("/api/anthropic/v1/messages", _anthropic(100, 60))

    assert recorder.tokens == (100, 60)


# ── 流式：后面的帧可能不带缓存字段，也可能全部命中缓存 ──────

_FRAMES = {
    "every_frame_cached": ([(100, 60), (100, 60)], (40, 60)),
    "cache_then_missing": ([(100, 60), (100, None)], (40, 60)),
    "cache_appears_later": ([(100, None), (100, 60)], (40, 60)),
    "all_cached_later": ([(100, None), (100, 100)], (0, 100)),
    "input_grows": ([(100, 60), (120, 60)], (60, 60)),
    "no_cache": ([(100, None)], (100, 0)),
}

_NATIVE_STREAMS = {
    "openai_chat": ("/api/openai/v1/chat/completions", _chat),
    "gemini": ("/api/gemini/v1beta/models/g:streamGenerateContent", _gemini),
}


@pytest.mark.parametrize(("frames", "expected"), _FRAMES.values(), ids=_FRAMES)
@pytest.mark.parametrize(
    ("path", "usage"), _NATIVE_STREAMS.values(), ids=_NATIVE_STREAMS
)
def test_native_stream_counts_cached_tokens_once(path, usage, frames, expected):
    recorder = _post_native(path, _sse(*(usage(*f) for f in frames)))

    assert recorder.tokens == expected
    evidence = recorder.calls[-1]["evidence_records"][-1]
    assert (
        evidence["parsed_input_tokens"],
        evidence["parsed_cache_read_tokens"],
    ) == expected


# ── Antigravity 旁路 ─────────────────────────────────────────


def _post_antigravity(method: str, upstream: bytes | dict) -> _Recorder:
    recorder = _Recorder()
    handler = AntigravityGatewayHandler(
        AntigravityGatewayConfig(enabled=True, base_url="https://up.invalid"),
        usage_recorder=recorder,  # type: ignore[arg-type]
        transport=httpx.MockTransport(_reply(upstream)),
    )
    app = FastAPI()
    app.state.antigravity_handler = handler
    register_antigravity_gateway_routes(app, handler)
    with TestClient(app) as client:
        response = client.post(f"/api/antigravity/v1internal:{method}", json={})
        assert response.status_code == 200
    return recorder


@pytest.mark.parametrize(
    ("total", "cached", "expected"),
    [(100, 60, (40, 60)), (100, None, (100, 0)), (100, 120, (0, 120))],
    ids=["partly_cached", "no_cache", "cached_exceeds_total"],
)
def test_antigravity_counts_cached_tokens_once(total, cached, expected):
    recorder = _post_antigravity("generateContent", _v1internal(total, cached))

    assert recorder.tokens == expected


@pytest.mark.parametrize(("frames", "expected"), _FRAMES.values(), ids=_FRAMES)
def test_antigravity_stream_counts_cached_tokens_once(frames, expected):
    body = _sse(*(_v1internal(*f) for f in frames))

    recorder = _post_antigravity("streamGenerateContent?alt=sse", body)

    assert recorder.tokens == expected


# ── 各供应商经 /v1/messages ─────────────────────────────────


class _TokenLogger:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def log(self, **row: Any) -> None:
        self.rows.append(row)


async def _token() -> str:
    return "fake"


def _mocked(vendor, upstream):
    vendor._client = httpx.AsyncClient(
        transport=httpx.MockTransport(upstream), base_url="https://up.invalid"
    )
    return vendor


def _kimi(upstream) -> KimiVendor:
    """走供应商基类收发的代表（anthropic、zhipu、minimax 等同一条路）。"""
    vendor = KimiVendor(KimiConfig(api_key="fake"), ModelMapper([]), FailoverConfig())
    return _mocked(vendor, upstream)


def _copilot(upstream) -> CopilotVendor:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "claude-opus-4.6"}]})
        return upstream(request)

    vendor = CopilotVendor(CopilotConfig(github_token="fake"), FailoverConfig())
    vendor._token_manager.get_token = _token
    return _mocked(vendor, handler)


def _antigravity(upstream) -> AntigravityVendor:
    vendor = AntigravityVendor(AntigravityConfig(), FailoverConfig(), ModelMapper([]))
    vendor._token_manager.get_token = _token
    vendor._project_discovery_attempted = True
    return _mocked(vendor, upstream)


def _send(vendors: list, *, stream: bool = False) -> tuple[httpx.Response, dict]:
    """按 vendors 的顺序建层级发一次请求 → (响应, 落库的那一行，没落库则空)"""
    logger = _TokenLogger()
    app = FastAPI()
    router = RequestRouter([VendorTier(vendor=v) for v in vendors], token_logger=logger)  # type: ignore[arg-type]
    register_core_routes(app, router)
    with TestClient(app) as client:
        response = client.post(
            "/v1/messages",
            json={"model": "claude-opus-4-6", "stream": stream, "messages": []},
        )
    assert response.status_code == 200
    return response, logger.rows[-1] if logger.rows else {}


def _completion(usage: dict) -> dict:
    """OpenAI 非流式响应体。"""
    message = {"role": "assistant", "content": "ok"}
    return {"choices": [{"message": message, "finish_reason": "stop"}], "usage": usage}


# ── 只有 prompt_tokens 时，输入同样要减缓存 ─────────────────

_OPENAI_SHAPES = {
    "cache_top_level": (
        {"prompt_tokens": 120, "cache_read_input_tokens": 40},
        (80, 40),
    ),
    "cache_nested": (
        {"prompt_tokens": 120, "prompt_tokens_details": {"cached_tokens": 40}},
        (80, 40),
    ),
    "no_cache": ({"prompt_tokens": 120}, (120, 0)),
}
_SHAPES = _OPENAI_SHAPES | {
    "anthropic": ({"input_tokens": 80, "cache_read_input_tokens": 40}, (80, 40)),
}


@pytest.mark.parametrize(("usage", "expected"), _SHAPES.values(), ids=_SHAPES)
def test_message_input_excludes_cache(usage, expected):
    body = {"id": "m1", "content": [], "usage": {**usage, "output_tokens": 2}}

    _, row = _send([_kimi(_reply(body))])

    assert (row["input_tokens"], row["cache_read_tokens"]) == expected


@pytest.mark.parametrize(("usage", "expected"), _SHAPES.values(), ids=_SHAPES)
def test_stream_message_start_input_excludes_cache(usage, expected):
    body = _sse(
        {"type": "message_start", "message": {"id": "m1", "usage": usage}},
        {"type": "message_delta", "usage": {"output_tokens": 2}},
    )

    _, row = _send([_kimi(_reply(body))], stream=True)

    assert (row["input_tokens"], row["cache_read_tokens"]) == expected


@pytest.mark.parametrize(
    ("usage", "expected"), _OPENAI_SHAPES.values(), ids=_OPENAI_SHAPES
)
def test_copilot_message_input_excludes_cache(usage, expected):
    body = _completion({**usage, "completion_tokens": 2})

    response, row = _send([_copilot(_reply(body))])

    assert (row["input_tokens"], row["cache_read_tokens"]) == expected
    assert response.json()["usage"]["input_tokens"] == expected[0]


# ── 用量写成 null：照样交付，不算这家失败 ───────────────────


def test_message_with_null_usage_stays_on_the_first_vendor():
    asked: list[httpx.Request] = []

    def backup(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json={"id": "backup", "content": []})

    body = {"id": "first", "content": [], "usage": None}

    response, row = _send([_kimi(_reply(body)), _kimi(backup)])

    assert response.json() == body
    assert asked == []
    assert (row["input_tokens"], row["output_tokens"]) == (0, 0)


def test_copilot_message_with_null_cached_tokens():
    usage = {
        "prompt_tokens": 120,
        "completion_tokens": 2,
        "prompt_tokens_details": {"cached_tokens": None},
    }

    _, row = _send([_copilot(_reply(_completion(usage)))])

    assert (row["input_tokens"], row["cache_read_tokens"]) == (120, 0)


def test_copilot_stream_with_null_usage_frames():
    """部分 OpenAI 兼容上游在中间帧发 ``"usage": null``。"""
    frame = {"choices": [{"delta": {"content": "ok"}}], "usage": None}
    last = {"choices": [], **_chat(100, 60)}
    body = _sse(frame, frame, last) + b"data: [DONE]\n\n"

    response, row = _send([_copilot(_reply(body))], stream=True)

    assert "event: error" not in response.text
    assert response.text.count('"text_delta"') == 2
    assert (row["input_tokens"], row["cache_read_tokens"]) == (40, 60)


@pytest.mark.parametrize("stream", [False, True], ids=["message", "stream"])
def test_antigravity_with_null_usage_metadata(stream):
    reply = {
        "candidates": [
            {"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}
        ],
        "usageMetadata": None,
    }

    response, row = _send(
        [_antigravity(_reply(_sse(reply) if stream else reply))], stream=stream
    )

    assert "event: error" not in response.text
    assert '"ok"' in response.text
    assert (row["input_tokens"], row["output_tokens"]) == (0, 0)


# ── Copilot 流：OpenAI 流转成 Anthropic 事件后还会再读一遍 ──


def _copilot_stream(*usages: dict | None) -> tuple[dict, dict]:
    """→ (发给客户端的 message_delta 用量, 落库的那一行)

    每个 usage 随一帧内容下发，None 表示这一帧不带用量。
    """
    frames = []
    for usage in usages:
        frame: dict[str, Any] = {"choices": [{"delta": {"content": "ok"}}]}
        if usage is not None:
            frame.update(usage)
        frames.append(frame)
    sse = _sse(*frames) + b"data: [DONE]\n\n"

    response, row = _send([_copilot(_reply(sse))], stream=True)
    delta = next(
        json.loads(line[6:])["usage"]
        for line in response.text.splitlines()
        if line.startswith("data: ") and '"message_delta"' in line
    )
    return delta, row


def test_copilot_stream_counts_cached_tokens_once():
    delta, row = _copilot_stream(None, _chat(100, 60))

    assert (delta["input_tokens"], delta["cache_read_input_tokens"]) == (40, 60)
    assert (row["input_tokens"], row["cache_read_tokens"]) == (40, 60)


@pytest.mark.parametrize(
    "usages",
    [
        (None, _chat(100, 100)),
        # 用量先于缓存数到达：message_start 不能先把总数报出去
        (_chat(100, None), _chat(100, 100)),
    ],
    ids=["usage_at_end", "cache_reported_later"],
)
def test_copilot_stream_all_cached_records_zero_input(usages):
    delta, row = _copilot_stream(*usages)

    assert delta["cache_read_input_tokens"] == 100
    assert (row["input_tokens"], row["cache_read_tokens"]) == (0, 100)


def test_copilot_stream_keeps_net_input_when_a_later_frame_omits_cache():
    _, row = _copilot_stream(_chat(100, 60), _chat(100, None))

    assert (row["input_tokens"], row["cache_read_tokens"]) == (40, 60)


def test_copilot_stream_without_cache_keeps_the_full_input():
    delta, row = _copilot_stream(None, _chat(100, None))

    assert delta["input_tokens"] == 100
    assert (row["input_tokens"], row["cache_read_tokens"]) == (100, 0)
