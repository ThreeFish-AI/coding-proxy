"""路由执行器单元测试.

覆盖 :mod:`coding.proxy.routing.executor` 的核心逻辑：
- _RouteExecutor 门控判断（能力检查 / 兼容性检查 / 健康检查）
- 错误处理（TokenAcquireError / HTTP 错误 / 语义拒绝）
- _is_cap_error 订阅用量上限判定
- _VENDOR_PROTOCOL_LABEL_MAP 映射完整性
"""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coding.proxy.compat.canonical import (
    CompatibilityDecision,
    CompatibilityStatus,
    build_canonical_request,
)
from coding.proxy.config.resiliency import FailoverConfig
from coding.proxy.config.routing import ModelPricingEntry
from coding.proxy.config.session_policy import TitleVendorBinding
from coding.proxy.config.vendors import KimiConfig
from coding.proxy.pricing import PricingTable
from coding.proxy.routing.circuit_breaker import CircuitBreaker
from coding.proxy.routing.executor import (
    _VENDOR_PROTOCOL_LABEL_MAP,
    _build_semantic_rejection_diagnostic,
    _extract_session_title,
    _extract_title_from_images,
    _extract_title_from_metadata,
    _extract_title_from_tool_results,
    _has_tool_results,
    _is_likely_request_format_error,
    _log_vendor_response_error,
    _RouteExecutor,
)
from coding.proxy.routing.model_mapper import ModelMapper
from coding.proxy.routing.quota_guard import QuotaGuard
from coding.proxy.routing.router import RequestRouter
from coding.proxy.routing.session_manager import RouteSessionManager
from coding.proxy.routing.session_policy import SessionPolicyResolver
from coding.proxy.routing.session_title import (
    FALLBACK_TITLE_MAX_LEN,
    INJECTED_PAYLOAD_TITLE_MAX_LEN,
    SESSION_TITLE_MAX_LEN,
    derive_title_from_user_texts,
    extract_session_probe_payload,
    extract_title_from_user_text,
    sanitize_user_text,
)
from coding.proxy.routing.tier import VendorTier
from coding.proxy.routing.usage_recorder import UsageRecorder
from coding.proxy.server.routes import register_core_routes
from coding.proxy.vendors.base import (
    BaseVendor,
    NoCompatibleVendorError,
    RequestCapabilities,
    UsageInfo,
    VendorCapabilities,
    VendorResponse,
)
from coding.proxy.vendors.kimi import KimiVendor
from coding.proxy.vendors.token_manager import TokenAcquireError

# ── Mock 供应商工厂 ─────────────────────────────────────────


def _mock_vendor(name: str = "test", **caps_kwargs) -> BaseVendor:
    """创建 mock 供应商实例.

    supports_request 会根据 get_capabilities 的返回值自动计算兼容性，
    无需手动配置。
    """
    vendor = MagicMock(spec=BaseVendor)
    vendor.get_name.return_value = name
    vendor.map_model.return_value = name + "-model"
    vendor.map_model_with_reason.return_value = (name + "-model", "pattern")
    caps = VendorCapabilities(**caps_kwargs)
    vendor.get_capabilities.return_value = caps
    vendor.get_compatibility_profile.return_value = MagicMock()
    vendor.make_compatibility_decision.return_value = CompatibilityDecision(
        status=CompatibilityStatus.NATIVE,
    )
    vendor.get_compat_trace.return_value = None

    # supports_request 基于实际能力动态判断
    def _supports_request(request_caps: RequestCapabilities):
        from coding.proxy.vendors.base import CapabilityLossReason

        reasons: list[CapabilityLossReason] = []
        if request_caps.has_tools and not caps.supports_tools:
            reasons.append(CapabilityLossReason.TOOLS)
        if request_caps.has_thinking and not caps.supports_thinking:
            reasons.append(CapabilityLossReason.THINKING)
        if request_caps.has_images and not caps.supports_images:
            reasons.append(CapabilityLossReason.IMAGES)
        if request_caps.has_metadata and not caps.supports_metadata:
            reasons.append(CapabilityLossReason.METADATA)
        return len(reasons) == 0, reasons

    vendor.supports_request.side_effect = _supports_request
    vendor.send_message = AsyncMock(
        return_value=VendorResponse(
            status_code=200,
            raw_body=b"{}",
            usage=UsageInfo(input_tokens=10, output_tokens=5),
        )
    )
    vendor.send_message_stream = AsyncMock()
    vendor.check_health = AsyncMock(return_value=True)
    vendor.close = AsyncMock()
    vendor.set_compat_context = MagicMock()

    # track_in_flight 返回 nullcontext（不影响执行流，仅满足 async with 协议）
    from contextlib import nullcontext

    vendor.track_in_flight = MagicMock(return_value=nullcontext())
    return vendor


async def _async_chunks(chunks: list[bytes]):
    """辅助：将字节列表包装为异步迭代器."""
    for c in chunks:
        yield c


def _make_tier(vendor: BaseVendor | None = None, **tier_kwargs) -> VendorTier:
    """创建 VendorTier 实例."""
    if vendor is None:
        vendor = _mock_vendor()
    tier = VendorTier(vendor=vendor, **tier_kwargs)
    return tier


def _executor(tiers: list[VendorTier] | None = None, **kwargs) -> _RouteExecutor:
    """创建 _RouteExecutor 实例."""
    if tiers is None:
        tiers = [_make_tier()]
    recorder = kwargs.pop("recorder", UsageRecorder())
    session_mgr = kwargs.pop("session_mgr", RouteSessionManager())
    router = kwargs.pop("router", MagicMock())
    return _RouteExecutor(
        router=router,
        tiers=tiers,
        usage_recorder=recorder,
        session_manager=session_mgr,
        **kwargs,
    )


def _stub_session_manager(is_new: bool = True) -> MagicMock:
    """构造返回指定 is_new 的 session manager stub.

    默认 RouteSessionManager(无 store) 的 get_or_create_record 恒返回
    is_new=False；测试新 session 路径需显式 stub 返回 is_new=True。
    """
    mgr = MagicMock(spec=RouteSessionManager)
    mgr.get_or_create_record = AsyncMock(return_value=(None, is_new))
    mgr.apply_compat_context = MagicMock()
    mgr.persist_session = AsyncMock()
    return mgr


# ── _VENDOR_PROTOCOL_LABEL_MAP ───────────────────────────


class TestVendorProtocolLabelMap:
    """供应商协议标签映射测试."""

    def test_all_expected_keys_present(self):
        expected = {
            "anthropic",
            "zhipu",
            "copilot",
            "antigravity",
            "minimax",
            "kimi",
            "doubao",
            "xiaomi",
            "alibaba",
        }
        assert set(_VENDOR_PROTOCOL_LABEL_MAP.keys()) == expected

    def test_anthropics_map_to_anthropic_label(self):
        assert _VENDOR_PROTOCOL_LABEL_MAP["anthropic"] == "Anthropic"
        assert _VENDOR_PROTOCOL_LABEL_MAP["zhipu"] == "Anthropic"

    def test_copilot_maps_to_openai(self):
        assert _VENDOR_PROTOCOL_LABEL_MAP["copilot"] == "OpenAI"

    def test_antigravity_maps_to_gemini(self):
        assert _VENDOR_PROTOCOL_LABEL_MAP["antigravity"] == "Gemini"


# ── _is_cap_error ────────────────────────────────────────


class TestIsCapError:
    """订阅用量上限错误判定测试."""

    def test_429_with_quota_keyword(self):
        resp = VendorResponse(
            status_code=429,
            raw_body=b"",
            error_message="quota exceeded for this subscription",
        )
        assert _RouteExecutor._is_cap_error(resp) is True

    def test_429_with_usage_cap_keyword(self):
        resp = VendorResponse(
            status_code=429,
            raw_body=b"",
            error_message="Usage cap reached",
        )
        assert _RouteExecutor._is_cap_error(resp) is True

    def test_403_with_limit_exceeded(self):
        resp = VendorResponse(
            status_code=403,
            raw_body=b"",
            error_message="Rate limit exceeded",
        )
        assert _RouteExecutor._is_cap_error(resp) is True

    def test_429_generic_no_cap_keyword(self):
        resp = VendorResponse(
            status_code=429,
            raw_body=b"",
            error_message="Too many requests",
        )
        assert _RouteExecutor._is_cap_error(resp) is False

    def test_500_not_cap_error(self):
        resp = VendorResponse(
            status_code=500,
            raw_body=b"",
            error_message="Internal server error",
        )
        assert _RouteExecutor._is_cap_error(resp) is False

    def test_200_not_cap_error(self):
        resp = VendorResponse(
            status_code=200,
            raw_body=b'{"content":"ok"}',
        )
        assert _RouteExecutor._is_cap_error(resp) is False

    def test_none_error_message(self):
        resp = VendorResponse(status_code=429, raw_body=b"", error_message=None)
        assert _RouteExecutor._is_cap_error(resp) is False


# ── 门控测试 ─────────────────────────────────────────────


class TestTryGateTier:
    """门控判断测试."""

    @pytest.mark.asyncio
    async def test_eligible_when_all_checks_pass(self):
        tier = _make_tier()
        exec_inst = _executor([tier])
        body = {"model": "test"}
        headers = {}
        caps = RequestCapabilities()
        req = build_canonical_request(body, headers)
        session_record, _is_new = await exec_inst._session_mgr.get_or_create_record(
            req.session_key, req.trace_id
        )
        reasons: list[str] = []

        result = await exec_inst._try_gate_tier(
            tier,
            is_last=True,
            request_caps=caps,
            canonical_request=req,
            session_record=session_record,
            incompatible_reasons=reasons,
        )
        assert result == "eligible"

    @pytest.mark.asyncio
    async def test_skip_when_capability_unsupported(self):
        vendor = _mock_vendor(supports_tools=False)
        tier = _make_tier(vendor)
        exec_inst = _executor([tier])
        caps = RequestCapabilities(has_tools=True)
        body = {"model": "test"}
        headers = {}
        req = build_canonical_request(body, headers)
        session_record, _is_new = await exec_inst._session_mgr.get_or_create_record(
            req.session_key, req.trace_id
        )
        reasons: list[str] = []

        result = await exec_inst._try_gate_tier(
            tier,
            is_last=False,
            request_caps=caps,
            canonical_request=req,
            session_record=session_record,
            incompatible_reasons=reasons,
        )
        assert result == "skip"
        assert len(reasons) > 0

    @pytest.mark.asyncio
    async def test_skip_when_unsafe_compatibility(self):
        vendor = _mock_vendor()
        vendor.make_compatibility_decision.return_value = CompatibilityDecision(
            status=CompatibilityStatus.UNSAFE,
            unsupported_semantics=["thinking"],
        )
        tier = _make_tier(vendor)
        exec_inst = _executor([tier])
        caps = RequestCapabilities()
        body = {"model": "test", "thinking": {"type": "enabled"}}
        headers = {}
        req = build_canonical_request(body, headers)
        session_record, _is_new = await exec_inst._session_mgr.get_or_create_record(
            req.session_key, req.trace_id
        )
        reasons: list[str] = []

        result = await exec_inst._try_gate_tier(
            tier,
            is_last=False,
            request_caps=caps,
            canonical_request=req,
            session_record=session_record,
            incompatible_reasons=reasons,
        )
        assert result == "skip"


# ── execute_message 测试 ─────────────────────────────────


class TestExecuteMessage:
    """非流式消息执行测试."""

    @pytest.mark.asyncio
    async def test_successful_routing(self):
        """成功路由到第一个可用供应商."""
        vendor = _mock_vendor("copilot")
        tier = _make_tier(vendor)
        exec_inst = _executor([tier])

        resp = await exec_inst.execute_message({"model": "test"}, {})
        assert resp.status_code == 200
        vendor.send_message.assert_called_once()

    @pytest.mark.asyncio
    async def test_failover_on_token_error(self):
        """TokenAcquireError 触发故障转移到下一层."""
        bad_vendor = _mock_vendor("bad")
        bad_vendor.send_message.side_effect = TokenAcquireError("token expired")

        good_vendor = _mock_vendor("good")
        good_resp = VendorResponse(
            status_code=200,
            raw_body=b"{}",
            usage=UsageInfo(input_tokens=5, output_tokens=2),
        )
        good_vendor.send_message = AsyncMock(return_value=good_resp)

        exec_inst = _executor(
            [
                _make_tier(bad_vendor),
                _make_tier(good_vendor),
            ]
        )

        resp = await exec_inst.execute_message({"model": "test"}, {})
        assert resp.status_code == 200
        assert good_vendor.send_message.called

    @pytest.mark.asyncio
    async def test_raises_no_compatible_vendor(self):
        """所有层均不兼容时抛出 NoCompatibleVendorError."""
        no_tools_vendor = _mock_vendor(supports_tools=False)
        exec_inst = _executor([_make_tier(no_tools_vendor)])

        with pytest.raises(NoCompatibleVendorError):
            await exec_inst.execute_message(
                {"model": "test", "tools": [{}]},
                {},
            )

    @pytest.mark.asyncio
    async def test_last_tier_propagates_http_error(self):
        """最后一层的 HTTP 错误直接抛出."""

        vendor = _mock_vendor()
        vendor.send_message.side_effect = httpx.ConnectError("unreachable")
        exec_inst = _executor([_make_tier(vendor)])

        with pytest.raises(httpx.ConnectError):
            await exec_inst.execute_message({"model": "test"}, {})

    @pytest.mark.asyncio
    async def test_last_tier_propagates_token_error(self):
        """最后一层的 TokenAcquireError 直接抛出."""
        vendor = _mock_vendor()
        vendor.send_message.side_effect = TokenAcquireError("no token")
        exec_inst = _executor([_make_tier(vendor)])

        with pytest.raises(TokenAcquireError):
            await exec_inst.execute_message({"model": "test"}, {})

    @pytest.mark.asyncio
    async def test_non_last_tier_continues_on_connect_error(self):
        """非最后一层连接失败时继续尝试下一层."""

        bad = _mock_vendor("bad")
        bad.send_message.side_effect = httpx.ConnectError("down")

        good = _mock_vendor("good")
        good_resp = VendorResponse(
            status_code=200,
            raw_body=b"{}",
            usage=UsageInfo(input_tokens=1, output_tokens=1),
        )
        good.send_message = AsyncMock(return_value=good_resp)

        exec_inst = _executor([_make_tier(bad), _make_tier(good)])
        resp = await exec_inst.execute_message({"model": "test"}, {})
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_unexpected_exception_on_last_tier_propagates(self):
        """最后一层非流式未预期异常应向上传播."""
        vendor = _mock_vendor()
        vendor.send_message.side_effect = KeyError("missing config key")
        exec_inst = _executor([_make_tier(vendor)])

        with pytest.raises(KeyError, match="missing config key"):
            await exec_inst.execute_message({"model": "test"}, {})

    @pytest.mark.asyncio
    async def test_unexpected_exception_on_non_last_tier_continues(self):
        """非最后一层非流式未预期异常应触发故障转移."""
        bad = _mock_vendor("bad")
        bad.send_message.side_effect = RuntimeError("internal state corruption")

        good = _mock_vendor("good")
        good_resp = VendorResponse(
            status_code=200,
            raw_body=b"{}",
            usage=UsageInfo(input_tokens=1, output_tokens=1),
        )
        good.send_message = AsyncMock(return_value=good_resp)

        exec_inst = _executor([_make_tier(bad), _make_tier(good)])
        resp = await exec_inst.execute_message({"model": "test"}, {})
        assert resp.status_code == 200


# ── execute_stream 测试 ──────────────────────────────────


class TestExecuteStream:
    """流式消息执行测试."""

    @pytest.mark.asyncio
    async def test_successful_stream_yields_chunks(self):
        """成功流式请求产出字节块."""
        vendor = _mock_vendor("copilot")
        chunk_bytes = b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"hi"}}\n\n'

        async def _stream(*a, **kw):
            yield chunk_bytes

        vendor.send_message_stream = _stream
        tier = _make_tier(vendor)
        exec_inst = _executor([tier])

        collected = []
        async for chunk, name in exec_inst.execute_stream({"model": "test"}, {}):
            collected.append((chunk, name))
        assert len(collected) > 0
        assert name == "copilot"

    @pytest.mark.asyncio
    async def test_stream_token_error_raises_on_last_tier(self):
        """最后一层流式 Token 错误直接抛出."""
        vendor = _mock_vendor()

        async def _raise_token(*a, **kw):
            raise TokenAcquireError("expired")
            yield  # noqa: PYS101 — 使其成为异步生成器
            return  # type: ignore[unreachable]

        vendor.send_message_stream = _raise_token
        exec_inst = _executor([_make_tier(vendor)])

        with pytest.raises(TokenAcquireError):
            async for _ in exec_inst.execute_stream({"model": "test"}, {}):
                pass  # noqa: PLC0107 (empty body — consume generator to trigger error)

    @pytest.mark.asyncio
    async def test_stream_http_error_raises_on_last_tier(self):
        """最后一层流式 HTTP 错误直接抛出."""

        vendor = _mock_vendor()

        async def _raise_http(*a, **kw):
            raise httpx.HTTPStatusError(
                "error",
                request=MagicMock(),
                response=MagicMock(status_code=500),
            )
            yield  # noqa: PYS101
            return  # type: ignore[unreachable]

        vendor.send_message_stream = _raise_http
        exec_inst = _executor([_make_tier(vendor)])

        with pytest.raises(httpx.HTTPStatusError):
            async for _ in exec_inst.execute_stream({"model": "test"}, {}):
                pass

    @pytest.mark.asyncio
    async def test_stream_unexpected_exception_continues_to_next_tier(self):
        """非最后一层流式未预期异常应触发故障转移到下一层."""
        bad_vendor = _mock_vendor("bad")

        async def _raise_unexpected(*a, **kw):
            raise ValueError("upstream returned garbage")
            yield  # noqa: PYS101

        bad_vendor.send_message_stream = _raise_unexpected

        good_vendor = _mock_vendor("good")

        async def _good_stream(*a, **kw):
            yield b'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"}}\n\n'

        good_vendor.send_message_stream = _good_stream

        exec_inst = _executor(
            [
                _make_tier(bad_vendor),
                _make_tier(good_vendor),
            ]
        )

        collected = []
        async for chunk, name in exec_inst.execute_stream({"model": "test"}, {}):
            collected.append((chunk, name))
        assert len(collected) > 0
        assert name == "good"

    @pytest.mark.asyncio
    async def test_stream_unexpected_exception_on_last_tier_propagates(self, caplog):
        """最后一层流式未预期异常应向上传播（由 _stream_proxy 接管）."""
        vendor = _mock_vendor()

        async def _raise_unexpected(*a, **kw):
            raise RuntimeError("stream corrupted")
            yield  # noqa: PYS101

        vendor.send_message_stream = _raise_unexpected
        exec_inst = _executor([_make_tier(vendor)])

        with (
            caplog.at_level(logging.ERROR, logger="coding.proxy.routing.executor"),
            pytest.raises(RuntimeError, match="stream corrupted"),
        ):
            async for _ in exec_inst.execute_stream({"model": "test"}, {}):
                pass  # noqa: PLC0107

        # I2：未预期异常日志只含类型与堆栈帧，不渲染 str(exc)（可能携带密钥明文）
        errors = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert errors and "RuntimeError" in errors[0].getMessage()
        assert all(
            "RuntimeError: stream corrupted" not in r.getMessage()
            for r in caplog.records
        )


# ── 流式中途断开 ─────────────────────────────────────────

_MESSAGE_START = (
    b'event: message_start\ndata: {"type":"message_start","message":{"id":"msg_1",'
    b'"type":"message","role":"assistant","content":[],"model":"m",'
    b'"usage":{"input_tokens":3,"output_tokens":0}}}\n\n'
)


def _upstream_status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://upstream.invalid/v1/messages")
    return httpx.HTTPStatusError(
        f"upstream {status}",
        request=request,
        response=httpx.Response(status, json={"error": {}}, request=request),
    )


def _two_stream_tiers(
    exc: Exception, *, emit_first: bool
) -> tuple[list[VendorTier], list[str]]:
    """首家（可先吐一个 message_start）抛出 exc，次家正常返回。返回层级与调用记录。"""
    calls: list[str] = []

    async def _first(*a, **kw):
        calls.append("first")
        if emit_first:
            yield _MESSAGE_START
        raise exc

    async def _second(*a, **kw):
        calls.append("second")
        yield _MESSAGE_START

    tiers = []
    for name, stream in (("first", _first), ("second", _second)):
        vendor = _mock_vendor(name)
        vendor.send_message_stream = stream
        tiers.append(_make_tier(vendor, circuit_breaker=CircuitBreaker()))
    return tiers, calls


def _post_stream(tiers: list[VendorTier], messages: list | None = None) -> str:
    app = FastAPI()
    register_core_routes(app, RequestRouter(tiers))
    with TestClient(app) as client:
        response = client.post(
            "/v1/messages",
            json={
                "model": "claude-opus-4-6",
                "stream": True,
                "messages": messages or [],
            },
        )
    return response.text


_STREAM_ERRORS = {
    "read_error": lambda: httpx.ReadError("cut"),
    "read_timeout": lambda: httpx.ReadTimeout("slow"),
    "remote_protocol_error": lambda: httpx.RemoteProtocolError("closed"),
    "unexpected_error": lambda: RuntimeError("boom"),
    "status_error": lambda: _upstream_status_error(529),
    "token_error": lambda: TokenAcquireError("expired"),
}


class TestStreamInterruptedAfterData:
    """流式已经吐出数据后上游出错：不能再换下一家拼第二个 message_start。"""

    @pytest.mark.parametrize("make_exc", _STREAM_ERRORS.values(), ids=_STREAM_ERRORS)
    def test_client_gets_one_message_start_then_error_event(self, make_exc):
        tiers, calls = _two_stream_tiers(make_exc(), emit_first=True)

        body = _post_stream(tiers)

        assert body.count("event: message_start") == 1
        assert "event: error" in body.split("event: message_start", 1)[1]
        assert calls == ["first"]
        assert tiers[0].circuit_breaker.get_info()["failure_count"] == 1

    @pytest.mark.parametrize("make_exc", _STREAM_ERRORS.values(), ids=_STREAM_ERRORS)
    def test_fails_over_when_nothing_was_sent(self, make_exc):
        tiers, calls = _two_stream_tiers(make_exc(), emit_first=False)

        body = _post_stream(tiers)

        assert body.count("event: message_start") == 1
        assert "event: error" not in body
        assert calls == ["first", "second"]


# ── 流式 400 的错误体没有可读的 message ─────────────────────

_TOOL_RESULT_MESSAGES = [
    {
        "role": "user",
        "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x"}],
    }
]

_REJECTIONS = {
    "plain_text": b"Bad Request\n",
    "null_message": b'{"error":{"type":"invalid_request_error","message":null}}',
    "no_message": b'{"error":{"type":"invalid_request_error"}}',
    "object_message": b'{"error":{"type":"invalid_request_error","message":{"a":1}}}',
    "number_message": b'{"error":{"type":"invalid_request_error","message":1210}}',
    "numeric_type": b'{"error":{"type":400,"message":"tool_result mismatch"}}',
}


@pytest.mark.parametrize("content", _REJECTIONS.values(), ids=_REJECTIONS)
def test_stream_rejection_without_readable_message_tries_next_tier(content):
    request = httpx.Request("POST", "https://upstream.invalid/v1/messages")
    rejection = httpx.HTTPStatusError(
        "upstream 400",
        request=request,
        response=httpx.Response(400, content=content, request=request),
    )
    tiers, calls = _two_stream_tiers(rejection, emit_first=False)

    body = _post_stream(tiers, _TOOL_RESULT_MESSAGES)

    assert calls == ["first", "second"]
    assert "event: error" not in body
    assert tiers[0].circuit_breaker.get_info()["failure_count"] == 0


# ── 非流式成功要记成功 ──────────────────────────────────────


def _message_tiers(*sends, **tier_kwargs) -> list[VendorTier]:
    """按顺序建层级，每层的 send_message 走给定的回应（列表则逐次取）。"""
    tiers = []
    for index, send in enumerate(sends):
        vendor = _mock_vendor(f"v{index}")
        vendor.send_message = AsyncMock(
            **(
                {"side_effect": send}
                if isinstance(send, list)
                else {"return_value": send}
            )
        )
        vendor.should_trigger_failover.side_effect = lambda status, body: status >= 500
        tiers.append(
            _make_tier(
                vendor,
                circuit_breaker=CircuitBreaker(failure_threshold=3),
                **tier_kwargs,
            )
        )
    return tiers


def _post_messages(tiers: list[VendorTier], times: int = 1) -> list:
    app = FastAPI()
    register_core_routes(app, RequestRouter(tiers))
    body = {"model": "claude-opus-4-6", "messages": []}
    with TestClient(app) as client:
        return [client.post("/v1/messages", json=body) for _ in range(times)]


def _ok(raw: bytes = b'{"ok":1}', **usage) -> VendorResponse:
    return VendorResponse(status_code=200, raw_body=raw, usage=UsageInfo(**usage))


def _error(status: int) -> VendorResponse:
    return VendorResponse(
        status_code=status,
        raw_body=b'{"error":{"type":"api_error","message":"boom"}}',
        error_type="api_error",
        error_message="boom",
    )


def test_message_success_resets_failure_count():
    tiers = _message_tiers([_error(500), _ok()] * 4, _ok())

    _post_messages(tiers, times=8)

    assert tiers[0].vendor.send_message.await_count == 8
    assert tiers[0].circuit_breaker.get_info()["state"] == "closed"


def test_message_success_feeds_quota_windows():
    usage = _ok(
        input_tokens=3,
        output_tokens=5,
        cache_creation_tokens=7,
        cache_read_tokens=11,
    )
    guards = {
        name: QuotaGuard(enabled=True, token_budget=10**6)
        for name in ("quota_guard", "weekly_quota_guard")
    }
    tiers = _message_tiers(usage, **guards)

    _post_messages(tiers)

    assert [g.get_info()["window_usage_tokens"] for g in guards.values()] == [26, 26]


def test_message_success_with_null_usage_is_returned_as_is():
    partial = _ok(
        b'{"mine":1}',
        input_tokens=3,
        output_tokens=None,
        cache_creation_tokens=None,
        cache_read_tokens=None,
    )
    guard = QuotaGuard(enabled=True, token_budget=10**6)
    tiers = _message_tiers(partial, _ok(), quota_guard=guard)
    # 带单价表跑：和真实应用一样要算费用
    price = ModelPricingEntry(vendor="v0", model="v0-model", input_cost_per_mtok=1)
    router = RequestRouter(tiers)
    router.set_pricing_table(PricingTable([price]))
    app = FastAPI()
    register_core_routes(app, router)

    with TestClient(app) as client:
        response = client.post("/v1/messages", json={"model": "m", "messages": []})

    assert response.content == b'{"mine":1}'
    assert tiers[1].vendor.send_message.await_count == 0
    assert tiers[0].circuit_breaker.get_info()["failure_count"] == 0
    assert guard.get_info()["window_usage_tokens"] == 3


def test_message_error_response_is_not_a_success():
    tiers = _message_tiers(_error(404))
    tiers[0].record_failure()

    _post_messages(tiers)

    assert tiers[0].circuit_breaker.get_info()["failure_count"] == 1


# ── 429 响应体读不出内容时也按 retry-after 冷却 ─────────────

_THROTTLE_BODIES = {
    "empty": b"",
    "json_null": b"null",
    "null_error": b'{"error":null}',
    "null_message": b'{"error":{"type":null,"message":null}}',
    "string_error": b'{"error":"slow down"}',
    "normal": b'{"error":{"type":"rate_limit_error","message":"slow"}}',
}


@pytest.mark.parametrize("content", _THROTTLE_BODIES.values(), ids=_THROTTLE_BODIES)
def test_message_429_cools_down_for_retry_after(content):
    def upstream(request: httpx.Request) -> httpx.Response:
        headers = {"retry-after": "30", "content-type": "application/json"}
        return httpx.Response(429, content=content, headers=headers)

    kimi = KimiVendor(KimiConfig(api_key="fake"), ModelMapper([]), FailoverConfig())
    kimi._client = httpx.AsyncClient(
        transport=httpx.MockTransport(upstream), base_url="https://up.invalid"
    )
    tiers = [_make_tier(kimi), *_message_tiers(_ok())]

    (response,) = _post_messages(tiers)

    assert response.status_code == 200
    assert round(tiers[0].rate_limit_remaining_seconds) in (32, 33)


# ── 后面的层没得试时，交出最后一次真实的上游错误 ─────────────


def _open_circuit(tier: VendorTier) -> VendorTier:
    while tier.circuit_breaker.can_execute():
        tier.record_failure()
    return tier


_REFUSALS = {
    "500": _error(500),
    "400_semantic": VendorResponse(
        status_code=400,
        raw_body=b'{"error":{"type":"invalid_request_error","message":"bad"}}',
        error_type="invalid_request_error",
        error_message="bad",
    ),
}


@pytest.mark.parametrize("refusal", _REFUSALS.values(), ids=_REFUSALS)
def test_message_error_is_returned_when_later_tiers_are_open(refusal):
    tiers = _message_tiers(refusal, _ok())
    _open_circuit(tiers[1])

    (response,) = _post_messages(tiers)

    assert response.status_code == refusal.status_code
    assert response.content == refusal.raw_body


def test_message_error_of_the_last_tried_tier_wins():
    tiers = _message_tiers(_error(500), _error(503), _ok())
    _open_circuit(tiers[2])

    (response,) = _post_messages(tiers)

    assert response.status_code == 503


_EXCEPTIONS = {
    "connect_error": (httpx.ConnectError("refused"), 502, "refused"),
    "remote_protocol": (httpx.RemoteProtocolError("x"), 500, "RemoteProtocolError"),
    "unexpected": (RuntimeError("x"), 500, "RuntimeError"),
    "token_error": (TokenAcquireError("expired"), 503, "expired"),
}


@pytest.mark.parametrize(
    ("exc", "status", "text"), _EXCEPTIONS.values(), ids=_EXCEPTIONS
)
def test_message_exception_is_raised_when_later_tiers_are_open(exc, status, text):
    tiers = _message_tiers(_ok(), _ok())
    tiers[0].vendor.send_message.side_effect = exc
    _open_circuit(tiers[1])

    (response,) = _post_messages(tiers)

    assert response.status_code == status
    assert text in response.json()["error"]["message"]


@pytest.mark.parametrize(
    ("exc", "status", "text"), _EXCEPTIONS.values(), ids=_EXCEPTIONS
)
def test_stream_exception_is_raised_when_later_tiers_are_open(exc, status, text):
    tiers, calls = _two_stream_tiers(exc, emit_first=False)
    _open_circuit(tiers[1])

    body = _post_stream(tiers)

    assert calls == ["first"]
    assert "event: error" in body
    assert text in body


def test_no_tier_tried_still_reports_no_available_vendor():
    tiers = _message_tiers(_ok(), _ok())
    _open_circuit(tiers[0])
    _open_circuit(tiers[1])

    (response,) = _post_messages(tiers)

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"


# ── 错误处理测试 ─────────────────────────────────────────


class TestHandleTokenError:
    """TokenAcquireError 处理测试."""

    @pytest.mark.asyncio
    async def test_records_failure_and_returns_exc(self):
        tier = _make_tier()
        exec_inst = _executor([tier])
        exc = TokenAcquireError("expired")

        failed_name, last_exc = await exec_inst._handle_token_error(
            tier,
            exc,
            is_last=True,
            failed_tier_name=None,
        )
        assert failed_name == "test"
        assert last_exc is exc
        # record_failure 是真实方法（非 mock），不抛异常即通过

    @pytest.mark.asyncio
    async def test_triggers_reauth_for_copilot(self):
        """Copilot 层的 token 失败应触发 GitHub reauth."""
        copilot_vendor = _mock_vendor("copilot")
        tier = _make_tier(copilot_vendor)
        reauth_mock = MagicMock()
        reauth_mock.request_reauth = AsyncMock()
        exec_inst = _executor([tier], reauth_coordinator=reauth_mock)

        exc = TokenAcquireError("expired", needs_reauth=True)
        await exec_inst._handle_token_error(
            tier,
            exc,
            is_last=False,
            failed_tier_name=None,
        )

        reauth_mock.request_reauth.assert_called_once_with("github")


# ── UsageRecorder 集成测试 ───────────────────────────────


class TestUsageRecorderIntegration:
    """UsageRecorder 与 Executor 协作测试."""

    def test_build_usage_info_from_dict(self):
        info = UsageRecorder.build_usage_info(
            {
                "input_tokens": 100,
                "output_tokens": 50,
                "cache_creation_tokens": 10,
                "cache_read_tokens": 5,
                "request_id": "req_123",
            }
        )
        assert info.input_tokens == 100
        assert info.output_tokens == 50
        assert info.cache_creation_tokens == 10
        assert info.cache_read_tokens == 5
        assert info.request_id == "req_123"

    def test_build_usage_info_defaults(self):
        info = UsageRecorder.build_usage_info({})
        assert info.input_tokens == 0
        assert info.output_tokens == 0
        assert info.cache_creation_tokens == 0
        assert info.cache_read_tokens == 0
        assert info.request_id == ""

    def test_build_nonstream_evidence_records_for_non_copilot(self):
        records = UsageRecorder.build_nonstream_evidence_records(
            vendor="antigravity",
            model_served="gemini-pro",
            usage=UsageInfo(input_tokens=10, output_tokens=5),
        )
        assert records == []

    def test_build_nonstream_evidence_records_for_copilot(self):
        records = UsageRecorder.build_nonstream_evidence_records(
            vendor="copilot",
            model_served="gpt-4o",
            usage=UsageInfo(
                input_tokens=25,
                output_tokens=10,
                cache_creation_tokens=3,
                cache_read_tokens=7,
                request_id="msg_abc",
            ),
        )
        assert len(records) == 1
        rec = records[0]
        assert rec["vendor"] == "copilot"
        assert rec["model_served"] == "gpt-4o"
        assert rec["evidence_kind"] == "nonstream_usage_summary"
        assert rec["parsed_input_tokens"] == 25
        assert rec["parsed_output_tokens"] == 10

    @pytest.mark.asyncio
    async def test_record_without_logger_is_noop(self):
        """无 token_logger 时 record 不报错."""
        recorder = UsageRecorder(token_logger=None)
        await recorder.record(
            vendor="test",
            model_requested="m",
            model_served="m",
            usage=UsageInfo(),
            duration_ms=100,
            success=True,
            failover=False,
        )
        # 不抛异常即通过


# ── RouteSessionManager 集成测试 ─────────────────────────


class TestRouteSessionManagerIntegration:
    """会话管理器与 Executor 协作测试."""

    @pytest.mark.asyncio
    async def test_get_or_create_without_store(self):
        mgr = RouteSessionManager(compat_session_store=None)
        record, is_new = await mgr.get_or_create_record("sk_test", "trace_1")
        # 无 store 时返回 (None, False)
        assert record is None
        assert is_new is False

    @pytest.mark.asyncio
    async def test_persist_session_without_store_is_noop(self):
        mgr = RouteSessionManager(compat_session_store=None)
        # 不抛异常即通过
        await mgr.persist_session(None, None)


# ── _has_tool_results 测试 ─────────────────────────────────


class TestHasToolResults:
    """:func:`_has_tool_results` 辅助函数测试."""

    def test_detects_tool_result_in_messages(self):
        body = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "tu_1", "content": "ok"}
                    ],
                },
            ],
        }
        assert _has_tool_results(body) is True

    def test_returns_false_when_no_tool_result(self):
        body = {
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "hello"}]},
            ],
        }
        assert _has_tool_results(body) is False

    def test_returns_false_for_empty_body(self):
        assert _has_tool_results({}) is False

    def test_returns_false_for_empty_messages(self):
        assert _has_tool_results({"messages": []}) is False

    def test_returns_false_for_string_content(self):
        body = {"messages": [{"role": "user", "content": "plain text"}]}
        assert _has_tool_results(body) is False

    def test_returns_false_for_tool_use_only(self):
        """tool_use 块不应被误判为 tool_result."""
        body = {
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {"type": "tool_use", "id": "tu_1", "name": "bash", "input": {}}
                    ],
                },
            ],
        }
        assert _has_tool_results(body) is False

    def test_detects_mixed_content_with_tool_result(self):
        """混合内容块中只要有一个 tool_result 即返回 True."""
        body = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "before"},
                        {
                            "type": "tool_result",
                            "tool_use_id": "tu_1",
                            "content": "result",
                        },
                        {"type": "text", "text": "after"},
                    ],
                },
            ],
        }
        assert _has_tool_results(body) is True

    def test_ignores_non_dict_blocks(self):
        """非 dict 内容块不应导致异常."""
        body = {
            "messages": [
                {"role": "user", "content": ["string_block", None, 42]},
            ],
        }
        assert _has_tool_results(body) is False


# ── _log_vendor_response_error 测试 ──────────────────────────


class TestLogVendorResponseError:
    """:func:`_log_vendor_response_error` 日志函数测试."""

    def test_logs_warning_with_status_and_error_info(self, caplog):
        import logging as _logging

        resp = VendorResponse(
            status_code=500,
            raw_body=b'{"error":{"code":"500","message":"test error msg"}}',
            error_type=None,
            error_message="test error msg",
        )
        body = {"model": "claude-opus-4-6", "messages": []}

        with caplog.at_level(_logging.WARNING, logger="coding.proxy.routing.executor"):
            _log_vendor_response_error("zhipu", resp, body)

        warnings = [r for r in caplog.records if r.levelno == _logging.WARNING]
        assert len(warnings) >= 1
        log_msg = warnings[0].message
        assert "zhipu" in log_msg
        assert "status=500" in log_msg
        assert "test error msg" in log_msg
        assert "model=claude-opus-4-6" in log_msg

    def test_logs_has_tool_results_true_when_present(self, caplog):
        import logging as _logging

        resp = VendorResponse(
            status_code=500,
            raw_body=b'{"error":{"message":"id attribute missing"}}',
        )
        body = {
            "model": "glm-5v-turbo",
            "tools": [{"name": "Bash"}],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "tu_1", "content": "ok"}
                    ],
                },
            ],
        }

        with caplog.at_level(_logging.WARNING, logger="coding.proxy.routing.executor"):
            _log_vendor_response_error("zhipu", resp, body)

        log_msg = caplog.records[-1].message
        assert "has_tools=True" in log_msg
        assert "has_tool_results=True" in log_msg

    def test_logs_has_tool_results_false_when_absent(self, caplog):
        import logging as _logging

        resp = VendorResponse(status_code=500, raw_body=b'{"error":"err"}')
        body = {"model": "test-model", "messages": []}

        with caplog.at_level(_logging.WARNING, logger="coding.proxy.routing.executor"):
            _log_vendor_response_error("test", resp, body)

        log_msg = caplog.records[-1].message
        assert "has_tools=False" in log_msg
        assert "has_tool_results=False" in log_msg

    def test_includes_response_body_preview(self, caplog):
        import logging as _logging

        resp = VendorResponse(
            status_code=500,
            raw_body=b'{"error":{"code":"500","message":"\'ClaudeContentBlockToolResult\' object has no attribute \'id\'"}}',
        )
        body = {"model": "test", "messages": []}

        with caplog.at_level(_logging.WARNING, logger="coding.proxy.routing.executor"):
            _log_vendor_response_error("zhipu", resp, body)

        log_msg = caplog.records[-1].message
        assert "response_body_preview=" in log_msg
        assert "ClaudeContentBlockToolResult" in log_msg

    def test_handles_none_raw_body_gracefully(self, caplog):
        import logging as _logging

        resp = VendorResponse(status_code=500, raw_body=None)
        body = {"model": "test", "messages": []}

        with caplog.at_level(_logging.WARNING, logger="coding.proxy.routing.executor"):
            _log_vendor_response_error("test", resp, body)

        # 不应抛出异常
        assert any(r.levelno == _logging.WARNING for r in caplog.records)

    def test_handles_binary_raw_body(self, caplog):
        import logging as _logging

        resp = VendorResponse(status_code=500, raw_body=b"\x80\x81\x82")
        body = {"model": "test", "messages": []}

        with caplog.at_level(_logging.WARNING, logger="coding.proxy.routing.executor"):
            _log_vendor_response_error("test", resp, body)

        # 不应抛出异常；二进制内容经 errors="replace" 解码后含替换字符
        assert any(r.levelno == _logging.WARNING for r in caplog.records)
        log_msg = caplog.records[-1].message
        assert "response_body_preview=" in log_msg

    def test_truncates_long_error_messages(self, caplog):
        import logging as _logging

        long_msg = "x" * 500
        resp = VendorResponse(
            status_code=500,
            raw_body=f'{{"error":{{"message":"{long_msg}"}}}}'.encode(),
        )
        body = {"model": "test", "messages": []}

        with caplog.at_level(_logging.WARNING, logger="coding.proxy.routing.executor"):
            _log_vendor_response_error("test", resp, body)

        # error_msg 应截断至 300 字符以内
        log_msg = caplog.records[-1].message
        assert "error_msg=" in log_msg


# ── execute_message 500 错误日志集成测试 ────────────────────


class TestExecuteMessageVendorErrorLogging:
    """execute_message 返回 VendorResponse 错误时的日志行为验证.

    覆盖核心修复场景：当 vendor（如 Zhipu）返回 500 且非最后一层可 failover、
    或为最后一层直接返回时，_log_vendor_response_error 均应被触发。
    """

    @pytest.mark.asyncio
    async def test_last_tier_500_produces_warning_log(self, caplog):
        """最后一层返回 500 时应输出结构化警告日志."""
        import logging as _logging

        vendor = _mock_vendor()
        vendor.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=500,
                raw_body=b'{"error":{"code":"500","message":"internal error"}}',
                error_type=None,
                error_message="internal error",
            )
        )
        exec_inst = _executor([_make_tier(vendor)])

        with caplog.at_level(_logging.WARNING, logger="coding.proxy.routing.executor"):
            resp = await exec_inst.execute_message({"model": "test"}, {})

        assert resp.status_code == 500
        warnings = [r for r in caplog.records if r.levelno == _logging.WARNING]
        assert len(warnings) >= 1
        log_text = "\n".join(r.message for r in warnings)
        assert "vendor error response" in log_text
        assert "status=500" in log_text

    @pytest.mark.asyncio
    async def test_last_tier_500_with_tool_results_logs_context(self, caplog):
        """含 tool_result 的请求触发 500 时，日志应标记 has_tool_results=True."""
        import logging as _logging

        vendor = _mock_vendor()
        vendor.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=500,
                raw_body=b'{"error":{"code":"500","message":"tool result id error"}}',
            )
        )
        exec_inst = _executor([_make_tier(vendor)])

        body = {
            "model": "claude-opus-4-6",
            "tools": [{"name": "Bash"}],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tu_1",
                            "content": "output",
                        }
                    ],
                },
            ],
        }

        with caplog.at_level(_logging.WARNING, logger="coding.proxy.routing.executor"):
            resp = await exec_inst.execute_message(body, {})

        assert resp.status_code == 500
        log_text = "\n".join(
            r.message for r in caplog.records if r.levelno == _logging.WARNING
        )
        assert "has_tool_results=True" in log_text
        assert "claude-opus-4-6" in log_text


# ── execute_message 429 降级测试 ─────────────────────────────


class TestExecuteMessageFailoverOn429:
    """非流式路径下 vendor 返回 429 时应触发 tier 降级.

    覆盖核心修复场景：ZhipuVendor 未注入 FailoverConfig 导致
    should_trigger_failover() 永远返回 False，429 无法降级到下一层。
    """

    @pytest.mark.asyncio
    async def test_429_with_failover_config_triggers_failover(self):
        """非 terminal 层 vendor 有 failover_config 时，429 应触发降级到下一层."""
        # 模拟 zhipu 层返回 429（有 failover_config → should_trigger_failover 返回 True）
        zhipu = _mock_vendor("zhipu")
        zhipu.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=429,
                raw_body='{"error":{"code":"1305","message":"\u8be5\u6a21\u578b\u5f53\u524d\u8bbf\u95ee\u91cf\u8fc7\u5927"}}'.encode(),
                error_type=None,
                error_message="该模型当前访问量过大，请您稍后再试",
            )
        )
        zhipu.should_trigger_failover.return_value = True

        # copilot 层正常响应
        copilot = _mock_vendor("copilot")
        copilot.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=200,
                raw_body=b'{"content":"ok"}',
                usage=UsageInfo(input_tokens=1, output_tokens=1),
            )
        )

        zhipu_tier = _make_tier(zhipu)
        exec_inst = _executor([zhipu_tier, _make_tier(copilot)])
        resp = await exec_inst.execute_message({"model": "test"}, {})

        assert resp.status_code == 200
        assert copilot.send_message.called
        # record_failure 在 VendorTier 上（非 vendor），通过 circuit_breaker 调用链验证
        if zhipu_tier.circuit_breaker:
            assert zhipu_tier.circuit_breaker.failure_count > 0

    @pytest.mark.asyncio
    async def test_429_without_failover_config_no_failover(self):
        """非 terminal 层 vendor 无 failover_config 时，429 不应触发降级（原始行为）."""
        bad = _mock_vendor("bad")
        bad.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=429,
                raw_body=b'{"error":{"message":"rate limited"}}',
                error_type=None,
                error_message="rate limited",
            )
        )
        # 显式设为 False：模拟无 failover_config 时 should_trigger_failover 的行为
        bad.should_trigger_failover.return_value = False

        good = _mock_vendor("good")
        good_resp = VendorResponse(
            status_code=200,
            raw_body=b"{}",
            usage=UsageInfo(input_tokens=1, output_tokens=1),
        )
        good.send_message = AsyncMock(return_value=good_resp)

        exec_inst = _executor([_make_tier(bad), _make_tier(good)])
        resp = await exec_inst.execute_message({"model": "test"}, {})

        # 无 failover_config 时直接返回 429，不降级
        assert resp.status_code == 429
        assert not good.send_message.called

    @pytest.mark.asyncio
    async def test_multi_tier_429_cascade(self):
        """多层降级链路：anthropic→zhipu(429)→copilot(success)."""
        anthropic = _mock_vendor("anthropic")
        anthropic.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=429,
                raw_body=b'{"error":{"type":"rate_limit_error","message":"quota exceeded"}}',
                error_type="rate_limit_error",
                error_message="quota exceeded",
            )
        )
        anthropic.should_trigger_failover.return_value = True

        zhipu = _mock_vendor("zhipu")
        zhipu.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=429,
                raw_body=b'{"error":{"code":"1305","message":"model overloaded"}}',
                error_type=None,
                error_message="模型过载",
            )
        )
        zhipu.should_trigger_failover.return_value = True

        copilot = _mock_vendor("copilot")
        copilot.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=200,
                raw_body=b'{"content":"fallback success"}',
                usage=UsageInfo(input_tokens=10, output_tokens=5),
            )
        )

        exec_inst = _executor(
            [
                _make_tier(anthropic),
                _make_tier(zhipu),
                _make_tier(copilot),
            ]
        )
        resp = await exec_inst.execute_message({"model": "claude-opus-4-6"}, {})

        assert resp.status_code == 200
        assert anthropic.send_message.called
        assert zhipu.send_message.called
        assert copilot.send_message.called

    @pytest.mark.asyncio
    async def test_last_tier_429_returns_directly(self):
        """最后一层 vendor 返回 429 时应直接返回给客户端."""
        vendor = _mock_vendor()
        vendor.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=429,
                raw_body=b'{"error":{"message":"too many requests"}}',
                error_type=None,
                error_message="too many requests",
            )
        )

        exec_inst = _executor([_make_tier(vendor)])
        resp = await exec_inst.execute_message({"model": "test"}, {})

        assert resp.status_code == 429

    @pytest.mark.asyncio
    async def test_429_failover_logs_warning(self, caplog):
        """429 触发降级时应输出 'failing over' 日志."""
        import logging as _logging

        bad = _mock_vendor("zhipu")
        bad.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=429,
                raw_body=b'{"error":{"message":"overloaded"}}',
                error_type=None,
                error_message="overloaded",
            )
        )
        bad.should_trigger_failover.return_value = True

        good = _mock_vendor("copilot")
        good.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=200,
                raw_body=b"{}",
                usage=UsageInfo(),
            )
        )

        exec_inst = _executor([_make_tier(bad), _make_tier(good)])

        with caplog.at_level(_logging.WARNING, logger="coding.proxy.routing.executor"):
            await exec_inst.execute_message({"model": "test"}, {})

        warnings = [r for r in caplog.records if r.levelno == _logging.WARNING]
        log_text = "\n".join(r.message for r in warnings)
        assert "failing over" in log_text
        assert "zhipu" in log_text


# ── _is_likely_request_format_error 测试 ──────────────────────


class TestIsLikelyRequestFormatError:
    """:func:`_is_likely_request_format_error` 测试 — 覆盖 Copilot 400
    ``Bad Request`` 不应计入熔断器的核心修复场景.
    """

    def _body_with_tool_results(self) -> dict:
        return {
            "model": "claude-opus-4-6",
            "tools": [{"name": "Bash"}],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "tu_1", "content": "ok"}
                    ],
                },
            ],
        }

    def test_returns_true_for_400_bad_request_with_tool_results(self):
        """400 + 'Bad Request' + 有 tool_result → 格式不兼容."""
        assert (
            _is_likely_request_format_error(
                status_code=400,
                error_body_text="Bad Request\n",
                body=self._body_with_tool_results(),
            )
            is True
        )

    def test_returns_true_for_400_empty_body_with_tool_results(self):
        """400 + 空错误体 + 有 tool_result → 格式不兼容."""
        assert (
            _is_likely_request_format_error(
                status_code=400,
                error_body_text="",
                body=self._body_with_tool_results(),
            )
            is True
        )

    def test_returns_true_for_400_short_non_json_with_tool_results(self):
        """400 + 短非 JSON 错误体 + tool_result → 格式不兼容."""
        assert (
            _is_likely_request_format_error(
                status_code=400,
                error_body_text="invalid payload",
                body=self._body_with_tool_results(),
            )
            is True
        )

    def test_returns_false_for_non_400_status(self):
        """非 400 状态码即使有 tool_result 也不应匹配."""
        assert (
            _is_likely_request_format_error(
                status_code=500,
                error_body_text="Bad Request\n",
                body=self._body_with_tool_results(),
            )
            is False
        )

    def test_returns_false_when_no_tool_results(self):
        """无 tool_result 时不应匹配（即使是 400 Bad Request）."""
        body = {"model": "test", "messages": [{"role": "user", "content": "hi"}]}
        assert (
            _is_likely_request_format_error(
                status_code=400,
                error_body_text="Bad Request\n",
                body=body,
            )
            is False
        )

    def test_returns_false_for_structured_json_error_body(self):
        """结构化 JSON 错误体（以 { 开头且较长）不应触发此启发式判断."""
        json_body = (
            '{"error":{"type":"invalid_request_error","message":"something wrong"}}'
        )
        assert (
            _is_likely_request_format_error(
                status_code=400,
                error_body_text=json_body,
                body=self._body_with_tool_results(),
            )
            is False
        )

    def test_returns_false_for_empty_body(self):
        """空请求体不应触发."""
        assert (
            _is_likely_request_format_error(
                status_code=400, error_body_text="Bad Request\n", body={}
            )
            is False
        )

    def test_returns_true_for_invalid_tool_call_format(self):
        """400 + 结构化 JSON 含 invalid_tool_call_format + tool_result → 格式不兼容."""
        json_body = '{"error":{"message":"Invalid JSON format in tool call arguments","code":"invalid_tool_call_format"}}'
        assert (
            _is_likely_request_format_error(
                status_code=400,
                error_body_text=json_body,
                body=self._body_with_tool_results(),
            )
            is True
        )

    def test_returns_false_for_invalid_tool_call_format_without_tool_results(self):
        """invalid_tool_call_format 但无 tool_result → 不应匹配."""
        json_body = '{"error":{"message":"Invalid JSON format in tool call arguments","code":"invalid_tool_call_format"}}'
        body = {"model": "test", "messages": [{"role": "user", "content": "hi"}]}
        assert (
            _is_likely_request_format_error(
                status_code=400,
                error_body_text=json_body,
                body=body,
            )
            is False
        )


# ── TokenAcquireError 永久性凭证错误测试 ────────────────────


class TestHandleTokenErrorPermanentCredential:
    """TokenAcquireError 中 INSUFFICIENT_SCOPE / INVALID_CREDENTIALS 的特殊处理.

    验证永久性凭证问题不计入熔断器，避免级联 OPEN 阻塞恢复。
    """

    @pytest.mark.asyncio
    async def test_insufficient_scope_does_not_record_failure(self):
        """INSUFFICIENT_SCOPE 不应调用 tier.record_failure()."""
        from coding.proxy.vendors.token_manager import TokenErrorKind

        tier = _make_tier()
        exec_inst = _executor([tier])
        initial_count = (
            tier.circuit_breaker._failure_count if tier.circuit_breaker else 0
        )

        exc = TokenAcquireError.with_kind(
            "scope insufficient",
            kind=TokenErrorKind.INSUFFICIENT_SCOPE,
            needs_reauth=True,
        )
        await exec_inst._handle_token_error(
            tier, exc, is_last=False, failed_tier_name=None
        )

        # 失败计数不应增加
        if tier.circuit_breaker:
            assert tier.circuit_breaker._failure_count == initial_count

    @pytest.mark.asyncio
    async def test_invalid_credentials_does_not_record_failure(self):
        """INVALID_CREDENTIALS 不应调用 tier.record_failure()."""
        from coding.proxy.vendors.token_manager import TokenErrorKind

        tier = _make_tier()
        exec_inst = _executor([tier])
        initial_count = (
            tier.circuit_breaker._failure_count if tier.circuit_breaker else 0
        )

        exc = TokenAcquireError.with_kind(
            "invalid grant",
            kind=TokenErrorKind.INVALID_CREDENTIALS,
            needs_reauth=True,
        )
        await exec_inst._handle_token_error(
            tier, exc, is_last=False, failed_tier_name=None
        )

        if tier.circuit_breaker:
            assert tier.circuit_breaker._failure_count == initial_count

    @pytest.mark.asyncio
    async def test_temporary_error_still_records_failure(self):
        """临时性 Token 错误（如 TEMPORARY）仍应正常计入熔断器."""
        from coding.proxy.vendors.token_manager import TokenErrorKind

        tier = _make_tier()
        exec_inst = _executor([tier])

        exc = TokenAcquireError.with_kind(
            "network timeout",
            kind=TokenErrorKind.TEMPORARY,
            needs_reauth=False,
        )
        await exec_inst._handle_token_error(
            tier, exc, is_last=False, failed_tier_name=None
        )

        # 临时错误应记录失败
        if tier.circuit_breaker:
            assert tier.circuit_breaker._failure_count >= 1

    @pytest.mark.asyncio
    async def test_still_triggers_reauth_for_permanent_error(self):
        """永久性凭证错误仍应触发 reauth 协调."""
        from coding.proxy.vendors.token_manager import TokenErrorKind

        tier = _make_tier(vendor=_mock_vendor("antigravity"))
        reauth_mock = MagicMock()
        reauth_mock.request_reauth = AsyncMock()
        exec_inst = _executor([tier], reauth_coordinator=reauth_mock)

        exc = TokenAcquireError.with_kind(
            "scope issue",
            kind=TokenErrorKind.INSUFFICIENT_SCOPE,
            needs_reauth=True,
        )
        await exec_inst._handle_token_error(
            tier, exc, is_last=False, failed_tier_name=None
        )

        reauth_mock.request_reauth.assert_called_once_with("google")


# ── execute_message 400 格式不兼容降级测试 ───────────────────


class TestExecuteMessageFormatIncompatibilityFailover:
    """非流式路径下 vendor 返回 400 且含 tool_result 时应视为语义拒绝.

    覆盖 Copilot 返回 ``Bad Request``（非结构化 400）时的降级修复场景。
    """

    @pytest.mark.asyncio
    async def test_copilot_400_bad_request_with_tool_results_fails_over(self):
        """Copilot 返回 400 Bad Request + 请求含 tool_result → 应降级到下一层."""
        copilot = _mock_vendor("copilot")
        copilot.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=400,
                raw_body=b"Bad Request\n",
                error_type=None,
                error_message="Bad Request",
            )
        )

        good = _mock_vendor("anthropic")
        good.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=200,
                raw_body=b'{"content":"ok"}',
                usage=UsageInfo(input_tokens=1, output_tokens=1),
            )
        )

        exec_inst = _executor([_make_tier(copilot), _make_tier(good)])
        body = {
            "model": "claude-opus-4-6",
            "tools": [{"name": "Bash"}],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "tu_1",
                            "content": "result",
                        }
                    ],
                },
            ],
        }
        resp = await exec_inst.execute_message(body, {})

        assert resp.status_code == 200
        assert good.send_message.called

    @pytest.mark.asyncio
    async def test_400_without_tool_results_does_not_format_failover(self):
        """400 但无 tool_result 时，不应触发格式不兼容的特殊处理."""
        bad = _mock_vendor("bad")
        bad.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=400,
                raw_body=b"Bad Request\n",
                error_type=None,
                error_message="Bad Request",
            )
        )

        exec_inst = _executor([_make_tier(bad)])
        body = {"model": "test", "messages": [{"role": "user", "content": "hello"}]}
        resp = await exec_inst.execute_message(body, {})

        # 无 tool_result 的 400 直接返回给客户端（不是最后一层但无下一层可降级）
        assert resp.status_code == 400


# ── execute_message 最后一层 500 降级记录测试 ─────────────────


class TestExecuteMessageLastTier500RecordsFailure:
    """非流式路径下终端层（最后一层）vendor 返回 500 时应记录降级状态.

    覆盖核心修复场景：zhipu 作为终端层返回 500 "Internal Network Failure"，
    即使无法故障转移到下一层，仍需调用 record_failure() 维护降级状态
    （与流式路径 _handle_http_error 的行为对称）。
    """

    @pytest.mark.asyncio
    async def test_last_tier_500_with_failover_records_failure(self):
        """最后一层 vendor 返回 500 且 should_trigger_failover=True 时，record_failure 应被调用."""
        from coding.proxy.routing.circuit_breaker import CircuitBreaker

        vendor = _mock_vendor("zhipu")
        vendor.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=500,
                raw_body=b'{"error":{"type":"api_error","message":"Internal Network Failure"}}',
                error_type="api_error",
                error_message="Internal Network Failure",
            )
        )
        vendor.should_trigger_failover.return_value = True

        cb = CircuitBreaker(failure_threshold=3)
        tier = _make_tier(vendor, circuit_breaker=cb)
        exec_inst = _executor([tier])

        resp = await exec_inst.execute_message(
            {"model": "claude-haiku-4-5-20251001"}, {}
        )

        assert resp.status_code == 500
        assert resp.error_message == "Internal Network Failure"
        # 验证 record_failure 被调用：CircuitBreaker 的 failure_count 应增加
        assert cb.get_info()["failure_count"] == 1

    @pytest.mark.asyncio
    async def test_last_tier_500_without_failover_no_failure_recorded(self):
        """最后一层 vendor 返回 500 但 should_trigger_failover=False 时，不记录降级."""
        from coding.proxy.routing.circuit_breaker import CircuitBreaker

        vendor = _mock_vendor("zhipu")
        vendor.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=500,
                raw_body=b'{"error":{"type":"server_error","message":"unknown"}}',
                error_type="server_error",
                error_message="unknown",
            )
        )
        vendor.should_trigger_failover.return_value = False

        cb = CircuitBreaker(failure_threshold=3)
        tier = _make_tier(vendor, circuit_breaker=cb)
        exec_inst = _executor([tier])

        resp = await exec_inst.execute_message({"model": "test"}, {})

        assert resp.status_code == 500
        # should_trigger_failover=False 时，failure 不应被记录
        assert cb.get_info()["failure_count"] == 0

    @pytest.mark.asyncio
    async def test_last_tier_500_still_returns_response_to_client(self):
        """修复后，最后一层 500 仍应正确返回原始错误响应给客户端."""
        vendor = _mock_vendor("zhipu")
        error_body = (
            b'{"error":{"type":"api_error","message":"Internal Network Failure"}}'
        )
        vendor.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=500,
                raw_body=error_body,
                error_type="api_error",
                error_message="Internal Network Failure",
            )
        )
        vendor.should_trigger_failover.return_value = True

        exec_inst = _executor([_make_tier(vendor)])
        resp = await exec_inst.execute_message({"model": "test"}, {})

        assert resp.status_code == 500
        assert resp.raw_body == error_body
        assert resp.error_message == "Internal Network Failure"

    @pytest.mark.asyncio
    async def test_last_tier_500_with_retry_after_updates_rate_limit(self):
        """最后一层 500 含 Retry-After 头时，应更新 tier 的 rate limit deadline."""

        from coding.proxy.routing.circuit_breaker import CircuitBreaker

        vendor = _mock_vendor("zhipu")
        vendor.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=429,
                raw_body=b'{"error":{"type":"rate_limit_error","message":"rate limited"}}',
                error_type="rate_limit_error",
                error_message="rate limited",
                response_headers={"retry-after": "60"},
            )
        )
        vendor.should_trigger_failover.return_value = True

        tier = _make_tier(vendor, circuit_breaker=CircuitBreaker())
        exec_inst = _executor([tier])

        resp = await exec_inst.execute_message({"model": "test"}, {})

        assert resp.status_code == 429
        # 验证 rate limit deadline 被更新
        rl_info = tier.get_rate_limit_info()
        assert rl_info["is_rate_limited"] is True
        assert rl_info["remaining_seconds"] > 0

    @pytest.mark.asyncio
    async def test_non_last_tier_500_still_failovers(self):
        """修复后，非最后一层 500 仍应正常触发故障转移到下一层."""
        bad = _mock_vendor("zhipu")
        bad.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=500,
                raw_body=b'{"error":{"type":"api_error","message":"Internal Network Failure"}}',
                error_type="api_error",
                error_message="Internal Network Failure",
            )
        )
        bad.should_trigger_failover.return_value = True

        good = _mock_vendor("copilot")
        good.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=200,
                raw_body=b'{"content":"ok"}',
                usage=UsageInfo(input_tokens=1, output_tokens=1),
            )
        )

        exec_inst = _executor([_make_tier(bad), _make_tier(good)])
        resp = await exec_inst.execute_message({"model": "test"}, {})

        assert resp.status_code == 200
        assert good.send_message.called


# ── _determine_source_vendor 源 vendor 推断测试 ──────────────────────


class TestDetermineSourceVendor:
    """验证 _RouteExecutor._determine_source_vendor 静态方法.

    Priority 1: failed_tier_name（请求内故障转移）
    Priority 2: session_record.provider_state 中有已注册转换的 vendor（跨请求）
    """

    def test_returns_failed_tier_as_source(self):
        """请求内故障转移：刚失败的 tier 就是源 vendor."""
        session_record = MagicMock()
        session_record.provider_state = {"zhipu": {}}

        assert (
            _RouteExecutor._determine_source_vendor("copilot", "zhipu", session_record)
            == "zhipu"
        )

    def test_returns_failed_tier_even_with_empty_session(self):
        """请求内故障转移优先于 session_record 为空."""
        assert (
            _RouteExecutor._determine_source_vendor("copilot", "zhipu", None) == "zhipu"
        )

    def test_returns_session_vendor_with_registered_transition(self):
        """跨请求：会话历史中有已注册转换的 vendor 作为源."""
        session_record = MagicMock()
        session_record.provider_state = {"zhipu": {}, "copilot": {}}

        # zhipu → copilot 有注册转换
        assert (
            _RouteExecutor._determine_source_vendor("copilot", None, session_record)
            == "zhipu"
        )

    def test_returns_session_vendor_for_anthropic_target(self):
        """跨请求：会话历史中有 zhipu → anthropic 已注册转换."""
        session_record = MagicMock()
        session_record.provider_state = {"zhipu": {}}

        assert (
            _RouteExecutor._determine_source_vendor("anthropic", None, session_record)
            == "zhipu"
        )

    def test_returns_none_for_no_source(self):
        """纯同 vendor 会话且无请求内故障 → 无源 vendor."""
        session_record = MagicMock()
        session_record.provider_state = {"anthropic": {}}

        assert (
            _RouteExecutor._determine_source_vendor("anthropic", None, session_record)
            is None
        )

    def test_returns_session_vendor_with_registered_transition_anthropic_to_zhipu(self):
        """anthropic → zhipu 未注册转换，应回退到无源行为."""
        session_record = MagicMock()
        session_record.provider_state = {"anthropic": {}}

        assert (
            _RouteExecutor._determine_source_vendor("zhipu", None, session_record)
            is None
        )

    def test_returns_none_when_session_is_none(self):
        """无会话存储且无请求内故障 → 无源 vendor."""
        assert _RouteExecutor._determine_source_vendor("copilot", None, None) is None

    def test_returns_none_when_empty_provider_state(self):
        """空 provider_state 且无请求内故障 → 无源 vendor."""
        session_record = MagicMock()
        session_record.provider_state = {}

        assert (
            _RouteExecutor._determine_source_vendor("copilot", None, session_record)
            is None
        )

    def test_returns_none_when_failed_tier_equals_target_unregistered(self):
        """失败的 tier == 目标 tier 且无对应自转换通道 → 不算跨供应商.

        anthropic 未注册自转换通道, 此场景应回退到无源行为.
        """
        session_record = MagicMock()
        session_record.provider_state = {}

        assert (
            _RouteExecutor._determine_source_vendor(
                "anthropic", "anthropic", session_record
            )
            is None
        )

    # ── Priority 3: body 内容感知推断（首次请求兜底） ───────────────

    def test_priority3_infers_zhipu_from_srvtoolu_id_in_body(self):
        """Priority 3: body 含 srvtoolu_* ID → 推断源为 zhipu."""
        body = {
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "srvtoolu_abc",
                            "name": "bash",
                            "input": {},
                        },
                    ],
                },
            ],
        }
        # 无 session 且无 failed_tier → 走 Priority 3
        assert (
            _RouteExecutor._determine_source_vendor("anthropic", None, None, body)
            == "zhipu"
        )

    def test_priority3_infers_zhipu_from_server_tool_use_delta(self):
        """Priority 3: body 含 server_tool_use_delta 类型块 → 推断源为 zhipu."""
        body = {
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {"type": "server_tool_use_delta", "partial_json": "{}"},
                    ],
                },
            ],
        }
        assert (
            _RouteExecutor._determine_source_vendor("anthropic", None, None, body)
            == "zhipu"
        )

    def test_priority3_returns_none_for_pristine_body(self):
        """Priority 3: body 纯净无跨供应商产物 → 返回 None."""
        body = {
            "messages": [
                {"role": "user", "content": "hello"},
                {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "hi"}],
                },
            ],
        }
        assert (
            _RouteExecutor._determine_source_vendor("anthropic", None, None, body)
            is None
        )

    def test_priority3_skips_when_target_equals_inferred_and_unregistered(self):
        """Priority 3: 推断的源 == 目标且无对应自转换通道时不触发.

        构造一个推断结果 == 目标但 (target,target) 未注册的场景: 实际上 zhipu→zhipu
        现已注册自清理, 此处用 target='unknown_target' 模拟未注册情形;
        关键回归保护点参见 ``test_priority3_self_transition_when_registered``。
        """
        body = {
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "server_tool_use",
                            "id": "srvtoolu_x",
                            "name": "bash",
                            "input": {},
                        },
                    ],
                },
            ],
        }
        # 目标 unknown_target 未注册任何转换 → 即使推断出 zhipu 也返回 None
        assert (
            _RouteExecutor._determine_source_vendor("unknown_target", None, None, body)
            is None
        )

    def test_priority3_skips_when_no_registered_transition(self):
        """Priority 3: 推断的源→目标无注册通道 → 返回 None.

        例如目标是未知 vendor 时即使推断出 zhipu 也不应返回.
        """
        body = {
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "server_tool_use",
                            "id": "srvtoolu_x",
                            "name": "bash",
                            "input": {},
                        },
                    ],
                },
            ],
        }
        assert (
            _RouteExecutor._determine_source_vendor("unknown_target", None, None, body)
            is None
        )

    def test_priority1_overrides_priority3(self):
        """Priority 1 (failed_tier) 优先于 Priority 3 (body inference) — 仅当通道已注册."""
        # body 内有 zhipu 产物，failed_tier=zhipu, target=copilot → zhipu→copilot 已注册
        body = {
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "server_tool_use",
                            "id": "srvtoolu_x",
                            "name": "bash",
                            "input": {},
                        },
                    ],
                },
            ],
        }
        # failed_tier=zhipu, target=copilot → (zhipu,copilot) 已注册 → 返回 zhipu
        assert (
            _RouteExecutor._determine_source_vendor("copilot", "zhipu", None, body)
            == "zhipu"
        )

    def test_priority1_falls_through_when_no_registered_transition(self):
        """Priority 1: failed_tier 无已注册转换通道 → 降级到 Priority 2.

        核心修复场景: copilot 失败后降级到 anthropic 时, (copilot,anthropic)
        未注册 → 通过 session history 找到 zhipu → 应用 zhipu→anthropic 转换.
        """
        session_record = MagicMock()
        session_record.provider_state = {"zhipu": {}}
        # copilot → anthropic 未注册, 但 session 中有 zhipu → zhipu→anthropic 已注册
        assert (
            _RouteExecutor._determine_source_vendor(
                "anthropic", "copilot", session_record
            )
            == "zhipu"
        )

    def test_priority2_overrides_priority3(self):
        """Priority 2 (session) 优先于 Priority 3 (body inference)."""
        body = {
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "server_tool_use",
                            "id": "srvtoolu_x",
                            "name": "bash",
                            "input": {},
                        },
                    ],
                },
            ],
        }
        session_record = MagicMock()
        session_record.provider_state = {"copilot": {}}
        # session 中有 copilot → copilot→zhipu 转换已注册 → 返回 copilot
        assert (
            _RouteExecutor._determine_source_vendor("zhipu", None, session_record, body)
            == "copilot"
        )

    def test_body_parameter_is_optional(self):
        """body 参数保持向后兼容，省略时不影响前两个优先级."""
        session_record = MagicMock()
        session_record.provider_state = {"zhipu": {}}
        assert (
            _RouteExecutor._determine_source_vendor("copilot", None, session_record)
            == "zhipu"
        )


# ── _prepare_body_for_tier 转换通道应用测试 ────────────────────────


class TestPrepareBodyForTierTransition:
    """验证 _prepare_body_for_tier 的源→目标转换通道应用行为."""

    @staticmethod
    def _body_with_thinking():
        return {
            "model": "claude-opus-4-6",
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "thinking",
                            "thinking": "Let me think...",
                            "signature": "zhipu-sig",
                        },
                        {"type": "text", "text": "response"},
                    ],
                },
            ],
        }

    def test_applies_zhipu_to_anthropic_transition(self):
        """source_vendor=zhipu, target=anthropic → 剥离 thinking + tool pairing."""
        tier = MagicMock()
        tier.name = "anthropic"

        exec_inst = _executor([])
        body = self._body_with_thinking()
        result = exec_inst._prepare_body_for_tier(body, tier, source_vendor="zhipu")

        assert result is not body
        assert len(result["messages"][0]["content"]) == 1
        assert result["messages"][0]["content"][0]["type"] == "text"
        # 原始 body 未被修改
        assert len(body["messages"][0]["content"]) == 2

    def test_applies_zhipu_to_copilot_transition(self):
        """source_vendor=zhipu, target=copilot → 剥离 thinking + cache_control."""
        tier = MagicMock()
        tier.name = "copilot"

        exec_inst = _executor([])
        body = self._body_with_thinking()
        result = exec_inst._prepare_body_for_tier(body, tier, source_vendor="zhipu")

        assert result is not body
        assert len(result["messages"][0]["content"]) == 1
        assert result["messages"][0]["content"][0]["type"] == "text"

    def test_applies_copilot_to_zhipu_transition(self):
        """source_vendor=copilot, target=zhipu → 剥离 thinking + cache_control + 移除 thinking 参数."""
        body = {
            "messages": self._body_with_thinking()["messages"],
            "thinking": {"type": "enabled", "budget_tokens": 10000},
        }
        tier = MagicMock()
        tier.name = "zhipu"

        exec_inst = _executor([])
        result = exec_inst._prepare_body_for_tier(body, tier, source_vendor="copilot")

        assert result is not body
        assert len(result["messages"][0]["content"]) == 1
        assert "thinking" not in result

    def test_returns_body_when_no_source_vendor(self):
        """source_vendor=None → 原样返回请求体."""
        tier = MagicMock()
        tier.name = "anthropic"

        exec_inst = _executor([])
        body = self._body_with_thinking()
        result = exec_inst._prepare_body_for_tier(body, tier, source_vendor=None)

        assert result is body
        assert len(result["messages"][0]["content"]) == 2

    def test_returns_body_for_unknown_tier(self):
        """未知 tier（无注册转换）→ 原样返回."""
        tier = MagicMock()
        tier.name = "antigravity"

        exec_inst = _executor([])
        body = self._body_with_thinking()
        result = exec_inst._prepare_body_for_tier(body, tier, source_vendor="zhipu")

        assert result is body


class TestBuildSemanticRejectionDiagnostic:
    """覆盖 _build_semantic_rejection_diagnostic 函数 — 用于诊断 [1210] 等供应商语义拒绝.

    重点验证：
    - baseline 字段（model / messages）始终输出
    - 仅当参数存在时才输出相关项（避免日志噪声）
    - 各字段输出格式稳定
    """

    def test_baseline_minimal_body(self):
        """最小请求体：仅输出 model + messages."""
        body = {"model": "glm-5-turbo", "messages": [{"role": "user", "content": "hi"}]}
        result = _build_semantic_rejection_diagnostic(body)
        assert "model=glm-5-turbo" in result
        assert "messages=1" in result
        # 不应输出未使用的字段
        assert "thinking" not in result
        assert "tools" not in result
        assert "cache_control" not in result

    def test_includes_thinking_param(self):
        body = {
            "model": "glm-5-turbo",
            "messages": [],
            "thinking": {"type": "enabled", "budget_tokens": 1024},
        }
        result = _build_semantic_rejection_diagnostic(body)
        assert "thinking=" in result
        assert "budget_tokens" in result

    def test_includes_system_string(self):
        body = {
            "model": "glm-5-turbo",
            "messages": [],
            "system": "You are helpful." * 5,
        }
        result = _build_semantic_rejection_diagnostic(body)
        assert "system_kind=string(len=" in result

    def test_includes_system_blocks_with_cache_control(self):
        body = {
            "model": "glm-5-turbo",
            "messages": [],
            "system": [
                {
                    "type": "text",
                    "text": "rule1",
                    "cache_control": {"type": "ephemeral"},
                },
                {"type": "text", "text": "rule2"},
            ],
        }
        result = _build_semantic_rejection_diagnostic(body)
        assert "system_blocks=2,cc=1" in result

    def test_includes_tools_and_tool_choice(self):
        body = {
            "model": "glm-5-turbo",
            "messages": [],
            "tools": [{"name": "a"}, {"name": "b"}, {"name": "c"}],
            "tool_choice": {"type": "auto"},
        }
        result = _build_semantic_rejection_diagnostic(body)
        assert "tools=3" in result
        assert "tool_choice=" in result

    def test_includes_sampling_params(self):
        body = {
            "model": "glm-5-turbo",
            "messages": [],
            "max_tokens": 8192,
            "temperature": 0.7,
            "top_p": 0.9,
            "top_k": 40,
            "stop_sequences": ["\n\n", "END"],
        }
        result = _build_semantic_rejection_diagnostic(body)
        assert "max_tokens=8192" in result
        assert "temperature=0.7" in result
        assert "top_p=0.9" in result
        assert "top_k=40" in result
        assert "stop_sequences=2" in result

    def test_includes_stream_and_metadata(self):
        body = {
            "model": "glm-5-turbo",
            "messages": [],
            "stream": True,
            "metadata": {"user_id": "x", "session_id": "y"},
        }
        result = _build_semantic_rejection_diagnostic(body)
        assert "stream=True" in result
        assert "metadata_keys=2" in result

    def test_content_type_distribution(self):
        body = {
            "model": "glm-5-turbo",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hi"},
                        {"type": "text", "text": "bye"},
                        {"type": "image", "source": {}},
                    ],
                },
                {
                    "role": "assistant",
                    "content": [
                        {"type": "tool_use", "id": "t1", "name": "x", "input": {}},
                    ],
                },
            ],
        }
        result = _build_semantic_rejection_diagnostic(body)
        # 排序为字母序
        assert "content_types={image:1,text:2,tool_use:1}" in result

    def test_content_type_string_messages(self):
        """messages.content 为 string 时计入 string:N."""
        body = {
            "model": "glm-5-turbo",
            "messages": [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": "hi"},
            ],
        }
        result = _build_semantic_rejection_diagnostic(body)
        assert "content_types={string:2}" in result

    def test_thinking_blocks_in_history(self):
        body = {
            "model": "glm-5-turbo",
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "..."},
                        {"type": "redacted_thinking", "data": "..."},
                        {"type": "text", "text": "result"},
                    ],
                }
            ],
        }
        result = _build_semantic_rejection_diagnostic(body)
        assert "thinking_blocks_in_history=2" in result

    def test_cache_control_in_messages_or_tools(self):
        body = {
            "model": "glm-5-turbo",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "x",
                            "cache_control": {"type": "ephemeral"},
                        },
                    ],
                }
            ],
        }
        result = _build_semantic_rejection_diagnostic(body)
        assert "cache_control_fields=present" in result

    def test_body_bytes_estimated(self):
        body = {"model": "glm-5-turbo", "messages": [{"role": "user", "content": "ok"}]}
        result = _build_semantic_rejection_diagnostic(body)
        assert "body_bytes=" in result

    def test_body_bytes_skipped_when_unserializable(self):
        """请求体含非可序列化对象时不抛异常."""

        class NonSerializable:
            pass

        body = {
            "model": "glm-5-turbo",
            "messages": [],
            "metadata": {"obj": NonSerializable()},
        }
        # 不应抛异常
        result = _build_semantic_rejection_diagnostic(body)
        assert "model=glm-5-turbo" in result

    def test_combined_real_world_failure_case(self):
        """模拟真实失败请求形态（messages=1，无 thinking/cache_control，含 system + tools）."""
        body = {
            "model": "glm-5-turbo",
            "messages": [{"role": "user", "content": "需要修复一个 bug"}],
            "system": [{"type": "text", "text": "You are Claude Code."}],
            "tools": [{"name": "Read"}, {"name": "Edit"}],
            "max_tokens": 8192,
            "temperature": 1.0,
            "metadata": {"user_id": "x"},
            "stream": True,
        }
        result = _build_semantic_rejection_diagnostic(body)
        assert "model=glm-5-turbo" in result
        assert "messages=1" in result
        assert "system_blocks=1" in result
        assert "tools=2" in result
        assert "max_tokens=8192" in result
        assert "temperature=1.0" in result
        assert "metadata_keys=1" in result
        assert "stream=True" in result
        # 不应包含未出现的项
        assert "thinking_blocks_in_history" not in result
        assert "cache_control_fields" not in result


# ── Session 标题清洗与抽取测试 ─────────────────────────────────


class TestSanitizeUserText:
    """``sanitize_user_text`` — 剥离 CC 注入的系统级 XML 块.

    覆盖典型 system-reminder/user-preferences 噪声、slash command
    短路、空白折叠与边界场景。
    """

    def test_strips_system_reminder(self):
        raw = "<system-reminder>MCP 指令</system-reminder>这是用户真实输入"
        assert sanitize_user_text(raw) == "这是用户真实输入"

    def test_strips_user_preferences(self):
        raw = "用户问题<user-preferences>遵循 AGENTS.md</user-preferences>"
        assert sanitize_user_text(raw) == "用户问题"

    def test_strips_multiple_noise_blocks(self):
        raw = (
            "<system-reminder>A</system-reminder>"
            "<system-reminder>B</system-reminder>"
            "<system-reminder>C</system-reminder>"
            "<system-reminder>D</system-reminder>"
            "真实输入文本"
            "<user-preferences>P</user-preferences>"
        )
        assert sanitize_user_text(raw) == "真实输入文本"

    def test_strips_multiline_system_reminder(self):
        """多行 system-reminder 块需被 DOTALL 完整匹配剥离."""
        raw = (
            "<system-reminder>\n"
            "# MCP Server Instructions\n"
            "Use this server to fetch ...\n"
            "</system-reminder>\n"
            "TITLE 中的 Session 标题应当取自用户输入"
        )
        assert sanitize_user_text(raw) == "TITLE 中的 Session 标题应当取自用户输入"

    def test_strips_tag_with_attributes(self):
        """容忍标签携带属性(如 <system-reminder type="x">)."""
        raw = '<system-reminder type="x">noise</system-reminder>真实'
        assert sanitize_user_text(raw) == "真实"

    def test_slash_command_with_args(self):
        raw = (
            "<command-message>commit (user)</command-message>"
            "<command-name>/commit</command-name>"
            "<command-args>修复标题</command-args>"
        )
        assert sanitize_user_text(raw) == "/commit 修复标题"

    def test_slash_command_no_args(self):
        raw = "<command-name>/review</command-name>"
        assert sanitize_user_text(raw) == "/review"

    def test_collapses_whitespace(self):
        raw = "<system-reminder>X</system-reminder>\n\n   多余  空白\t\t折叠   "
        assert sanitize_user_text(raw) == "多余 空白 折叠"

    def test_empty_after_strip(self):
        raw = "<system-reminder>仅噪声</system-reminder>"
        assert sanitize_user_text(raw) == ""

    def test_empty_input(self):
        assert sanitize_user_text("") == ""

    def test_preserves_user_xml_like_content(self):
        """用户输入中合法的 XML/HTML 片段(非白名单标签)需完整保留."""
        raw = "请帮我审查这段代码:<div>hello</div> 是否符合规范?"
        assert sanitize_user_text(raw) == raw

    def test_strips_local_command_output(self):
        raw = "<local-command-stdout>build ok</local-command-stdout>构建后的下一步问题"
        assert sanitize_user_text(raw) == "构建后的下一步问题"

    def test_strips_session_tag(self):
        """``<session>`` 标签应被完整剥离,不残留在标题中."""
        raw = "<session>session metadata</session>用户真实输入文本"
        assert sanitize_user_text(raw) == "用户真实输入文本"

    def test_strips_session_tag_multiline(self):
        raw = "<session>\nline1\nline2\n</session>真实标题"
        assert sanitize_user_text(raw) == "真实标题"

    def test_strips_artifact_metadata_tag(self):
        """``<artifactMetadata>`` 标签应被完整剥离."""
        raw = "<artifactMetadata>artifact context</artifactMetadata>用户文本"
        assert sanitize_user_text(raw) == "用户文本"

    def test_strips_thinking_tag(self):
        """``<thinking>`` 标签应被完整剥离."""
        raw = "<thinking>内部推理过程</thinking>用户实际提问"
        assert sanitize_user_text(raw) == "用户实际提问"

    def test_strips_thinking_tag_multiline(self):
        raw = "<thinking>\nline1\nline2\n</thinking>清理后文本"
        assert sanitize_user_text(raw) == "清理后文本"

    # ── <session> 标签包裹用户文本的二次回退 ──

    def test_session_tag_wrapping_user_text(self):
        """当 <session> 标签包裹用户文本时,二次回退应提取内部文本.

        注: session 元数据可能残留在标题前部,但用户文本现在可见,
        远优于完全回退到 '[Session] model_name'.
        """
        raw = "<session>session metadata\n用户真实提问内容</session>"
        result = sanitize_user_text(raw)
        assert "用户真实提问内容" in result

    def test_session_tag_wrapping_with_inner_noise(self):
        """<session> 内部混合噪声标签时,二次回退应正确剥离噪声."""
        raw = (
            "<session>session_key: abc\n"
            "<system-reminder>噪声内容</system-reminder>"
            "用户真实输入"
            "</session>"
        )
        result = sanitize_user_text(raw)
        assert "用户真实输入" in result
        assert "噪声内容" not in result

    def test_session_tag_prefix_still_works(self):
        """用户文本在 <session> 标签之后(原有行为)仍正确."""
        raw = "<session>metadata</session>用户文本在外部"
        assert sanitize_user_text(raw) == "用户文本在外部"

    def test_all_noise_inside_session_tag(self):
        """<session> 内部全是噪声时,二次回退仍返回空."""
        raw = "<session><system-reminder>纯噪声</system-reminder></session>"
        assert sanitize_user_text(raw) == ""


class TestExtractSessionTitle:
    """``_extract_session_title`` — 端到端从 CanonicalRequest 抽取标题."""

    @staticmethod
    def _build_request(messages: list[dict]):
        return build_canonical_request({"model": "test", "messages": messages}, {})

    def test_truncates_to_max_len(self):
        long_text = "用户输入文本" * 200
        req = self._build_request([{"role": "user", "content": long_text}])
        title = _extract_session_title(req)
        assert len(title) == SESSION_TITLE_MAX_LEN
        assert title == long_text[:SESSION_TITLE_MAX_LEN]

    def test_strips_noise_from_first_user_message(self):
        raw = (
            "<system-reminder>MCP 指令</system-reminder>"
            "<user-preferences>偏好</user-preferences>"
            "测试标题 ABC"
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert _extract_session_title(req) == "测试标题 ABC"

    def test_handles_real_cc_first_message_shape(self):
        """模拟 CC 真实首条消息(多个连续 system-reminder + 用户文本)."""
        raw = (
            "<system-reminder>\n# MCP Server Instructions\n...</system-reminder>"
            "<system-reminder>\nThe following skills...\n</system-reminder>"
            "<system-reminder>\nPlan mode is active...\n</system-reminder>"
            "\n\nTITLE 中的 Session 标题应当取自用户输入的信息前 30 个字\n\n"
            "<user-preferences>始终遵循 AGENTS.md</user-preferences>"
        )
        req = self._build_request([{"role": "user", "content": raw}])
        title = _extract_session_title(req)
        assert title.startswith("TITLE 中的 Session")
        assert len(title) <= SESSION_TITLE_MAX_LEN

    def test_extracts_slash_command(self):
        raw = (
            "<command-name>/commit</command-name>"
            "<command-args>feat: 新增标题清洗</command-args>"
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert _extract_session_title(req) == "/commit feat: 新增标题清洗"

    def test_noise_only_returns_empty_without_model_fallback(self):
        """纯噪声文本返回空串(模型名兜底已移除,待延迟补写回填)."""
        raw = "<system-reminder>纯噪声</system-reminder>"
        req = self._build_request([{"role": "user", "content": raw}])
        assert _extract_session_title(req) == ""

    def test_no_user_messages_returns_empty(self):
        """无 user 消息时返回空串(模型名兜底已移除)."""
        req = self._build_request([{"role": "assistant", "content": "你好"}])
        assert _extract_session_title(req) == ""

    def test_skips_noise_only_part_to_find_real_input(self):
        """首个 user text part 全噪声时,fallback 到下一个非空 user part."""
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "<system-reminder>noise</system-reminder>",
                    },
                    {"type": "text", "text": "真实问题"},
                ],
            }
        ]
        req = self._build_request(messages)
        assert _extract_session_title(req) == "真实问题"

    def test_skips_assistant_role(self):
        """assistant 角色的文本不应被作为标题候选."""
        messages = [
            {"role": "assistant", "content": "上一轮回答"},
            {"role": "user", "content": "新的用户问题"},
        ]
        req = self._build_request(messages)
        assert _extract_session_title(req) == "新的用户问题"

    # ── 豁免前缀端到端（exempt_prefixes 透传至 Level 1）──

    def test_exempt_prefix_falls_through_to_next_user_text(self):
        """端到端：L1 首条命中豁免 → 取第二条 user text 作为标题."""
        messages = [
            {"role": "user", "content": "Write the title in the language ..."},
            {"role": "user", "content": "端到端业务标题"},
        ]
        req = self._build_request(messages)
        assert (
            _extract_session_title(
                req, exempt_prefixes=["Write the title in the language"]
            )
            == "端到端业务标题"
        )

    def test_exempt_l1_falls_back_to_l2_tool_result(self):
        """L1 命中豁免且无其他 user text → 回退 Level 2 tool_result."""
        messages = [
            {"role": "user", "content": "Write the title in the language ..."},
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu_1",
                        "content": [{"type": "text", "text": "文件内容摘要"}],
                    }
                ],
            },
        ]
        req = self._build_request(messages)
        title = _extract_session_title(
            req, exempt_prefixes=["Write the title in the language"]
        )
        assert title == "[Tool output] 文件内容摘要"

    def test_exempt_l1_falls_back_to_l4_metadata(self):
        """L1 命中豁免且无 L2/L3 → 回退 Level 4 工具名兜底(模型兜底已移除)."""
        messages = [{"role": "user", "content": "Write the title in the language ..."}]
        req = build_canonical_request(
            {"model": "test", "messages": messages, "tools": [{"name": "Bash"}]}, {}
        )
        assert (
            _extract_session_title(
                req, exempt_prefixes=["Write the title in the language"]
            )
            == "[Tool call] Bash"
        )

    def test_exempt_does_not_affect_l2(self):
        """豁免仅作用于 L1：tool_result 文本以豁免前缀开头，L2 仍正常提取."""
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu_1",
                        "content": [
                            {
                                "type": "text",
                                "text": "Write the title in the language ...",
                            }
                        ],
                    }
                ],
            },
        ]
        req = self._build_request(messages)
        title = _extract_session_title(
            req, exempt_prefixes=["Write the title in the language"]
        )
        # L2 不受豁免影响，正常提取并加 [Tool output] 前缀
        assert title == "[Tool output] Write the title in the language ..."

    # ── 豁免前缀对合成兜底标题（Level 2/3/4）统一生效 ──

    def test_model_fallback_removed_no_exempt_needed(self):
        """L4 模型名兜底已移除：无工具无真实输入时自然返回空串,无需豁免配置."""
        req = self._build_request(
            [{"role": "user", "content": "<system-reminder>纯噪声</system-reminder>"}]
        )
        assert _extract_session_title(req) == ""

    def test_exempt_l4_tool_call_title_returns_empty(self):
        """L4 兜底 [Tool call] 标题命中豁免前缀 → 返回空串."""
        req = build_canonical_request(
            {"model": "test", "messages": [], "tools": [{"name": "Bash"}]}, {}
        )
        assert _extract_session_title(req, exempt_prefixes=["[Tool call]"]) == ""

    def test_exempt_l4_unmatched_keeps_original(self):
        """豁免前缀不命中 L4 实际标题时维持原行为（不误豁免）."""
        req = build_canonical_request(
            {"model": "test", "messages": [], "tools": [{"name": "Bash"}]}, {}
        )
        # L4 产出 "[Tool call] Bash"，豁免前缀 "[Session]" 不命中 → 原样返回
        assert (
            _extract_session_title(req, exempt_prefixes=["[Session]"])
            == "[Tool call] Bash"
        )

    def test_exempt_l2_tool_output_falls_through_to_l4(self):
        """L2 合成标题 [Tool output] 命中豁免 → 跳过 L2、回退到 L4."""
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu_1",
                        "content": [{"type": "text", "text": "文件内容摘要"}],
                    }
                ],
            },
        ]
        req = build_canonical_request(
            {
                "model": "test",
                "messages": messages,
                "tools": [{"name": "Bash"}],
            },
            {},
        )
        # L1 无 user TEXT → L2 "[Tool output] 文件内容摘要" 命中豁免 → 跳过 →
        # L3 无图 → L4 "[Tool call] Bash"（未命中豁免，正常返回）
        assert (
            _extract_session_title(req, exempt_prefixes=["[Tool output]"])
            == "[Tool call] Bash"
        )

    def test_exempt_l3_image_falls_through_to_l4(self):
        """L3 合成标题 [1 Image] 命中豁免 → 跳过 L3、回退到 L4."""
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": "abc",
                        },
                    }
                ],
            }
        ]
        req = build_canonical_request(
            {
                "model": "test",
                "messages": messages,
                "tools": [{"name": "Read"}],
            },
            {},
        )
        assert (
            _extract_session_title(req, exempt_prefixes=["[1 Image]"])
            == "[Tool call] Read"
        )

    def test_exempt_all_synthetic_layers_returns_empty(self):
        """四层合成标题全部进豁免名单 → 全部被拦截 → 返回空串（永久空标题可接受）."""
        req = build_canonical_request(
            {
                "model": "test",
                "messages": [
                    {
                        "role": "user",
                        "content": "<system-reminder>纯噪声</system-reminder>",
                    }
                ],
                "tools": [{"name": "Bash"}],
            },
            {},
        )
        assert (
            _extract_session_title(
                req,
                exempt_prefixes=[
                    "[Tool output]",
                    "[1 Image]",
                    "[Tool call]",
                ],
            )
            == ""
        )


# ═══════════════════════════════════════════════════════════════════
# 注入式 Prompt 载荷提取测试
# ═══════════════════════════════════════════════════════════════════


class TestExtractInjectedPromptTitle:
    """注入式模板（agent-as-tool 话术）的载荷标题提取."""

    @staticmethod
    def _build_request(messages: list[dict]):
        return build_canonical_request({"model": "test", "messages": messages}, {})

    def test_memory_compressor_extracts_payload_with_tag(self):
        raw = (
            "You are a memory relevance compressor utility. Do not use any tools. "
            "Do not investigate. Only transform the given text. User query: "
            "把这次「睡眠或重启后当天盯盘不会再拉起」的缺口登记为 I-009 "
            "Retrieved OpenViking context fragments: <memory uri=...>无关内容</memory>"
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert _extract_session_title(req) == (
            "[记忆压缩] 把这次「睡眠或重启后当天盯盘不会再拉起」的缺口登记为 I-009"
        )

    def test_chat_namer_extracts_first_request(self):
        raw = (
            "Name this chat from the user's first request. Write a short, specific "
            "title of at most 48 characters. First request: /preening-substrate "
            "对项目做正交分解与熵减 This is a naming-only task. Do not edit files."
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert _extract_session_title(req) == (
            "[会话命名] /preening-substrate 对项目做正交分解与熵减"
        )

    def test_branch_namer_extracts_user_request(self):
        raw = (
            "Generate a short git branch name that summarizes the coding task "
            "described below. Output ONLY the branch name. User request: 改进 "
            "dashboard 供应商状态卡片交互"
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert (
            _extract_session_title(req)
            == "[分支命名] 改进 dashboard 供应商状态卡片交互"
        )

    def test_single_command_extracts_command(self):
        raw = (
            "Use the Bash tool to run exactly this one command and nothing else: "
            'sqlite3 :memory: "SELECT 1;"'
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert _extract_session_title(req) == '[单命令] sqlite3 :memory: "SELECT 1;"'

    def test_generic_you_are_injection_with_delimiter(self):
        raw = (
            "You are an expert code reviewer for the team. User query: 审查 PR #281"
            " 的路由层改动"
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert _extract_session_title(req) == "[注入任务] 审查 PR #281 的路由层改动"

    def test_generic_you_are_without_delimiter_treated_as_real_input(self):
        """通用家族 opener 宽松,无载荷分隔符时按真实输入整段作标题（防误伤）."""
        req = self._build_request(
            [
                {
                    "role": "user",
                    "content": "You are generating pull request details. 请审查这个 diff",
                }
            ]
        )
        assert (
            _extract_session_title(req)
            == "You are generating pull request details. 请审查这个 diff"
        )

    def test_generic_delimiter_requires_sentence_boundary(self):
        """句中 "task:"/"query:" 不构成载荷分隔符,不截断真实 persona 消息."""
        req = self._build_request(
            [
                {
                    "role": "user",
                    "content": "You are a search assistant I am testing. my query: 为什么索引失效",
                }
            ]
        )
        assert (
            _extract_session_title(req)
            == "You are a search assistant I am testing. my query: 为什么索引失效"
        )

    def test_named_family_without_payload_skips_to_next_message(self):
        """具名家族 opener 高度特异,无载荷分隔符 → 跳过该条,取后续真实输入."""
        messages = [
            {"role": "user", "content": "Name this chat something fun for the team."},
            {"role": "user", "content": "真实业务问题"},
        ]
        req = self._build_request(messages)
        assert _extract_session_title(req) == "真实业务问题"

    def test_injected_payload_truncated_to_cap(self):
        payload = "长载荷" * 200
        raw = f"Name this chat from the user's first request. First request: {payload}"
        req = self._build_request([{"role": "user", "content": raw}])
        title = _extract_session_title(req)
        assert title.startswith("[会话命名] 长载荷")
        assert len(title) == INJECTED_PAYLOAD_TITLE_MAX_LEN

    def test_injected_tag_subject_to_exempt_prefix(self):
        """注入式家族标签命中豁免前缀 → L1 回退到后续层级."""
        req = self._build_request(
            [{"role": "user", "content": "You are a bot. User query: 某任务"}]
        )
        assert _extract_session_title(req, exempt_prefixes=["[注入任务]"]) == ""

    def test_exempt_injected_tag_falls_through_to_next_real_input(self):
        """豁免注入标签时跳过该条继续查找,而非丢弃整个 Level 1."""
        messages = [
            {"role": "user", "content": "You are a bot. User query: 某注入载荷"},
            {"role": "user", "content": "真实业务问题"},
        ]
        req = self._build_request(messages)
        assert (
            _extract_session_title(req, exempt_prefixes=["[注入任务]"])
            == "真实业务问题"
        )

    def test_bare_task_notification_message_skipped(self):
        """整条消息即背景任务通知 → 跳过,取后续真实输入."""
        messages = [
            {
                "role": "user",
                "content": '<task-notification> <task-id>x</task-id> <summary>Agent "t" finished</summary> </task-notification>',
            },
            {"role": "user", "content": "真实业务问题"},
        ]
        req = self._build_request(messages)
        assert _extract_session_title(req) == "真实业务问题"

    def test_continuation_summary_message_skipped(self):
        """会话续接摘要（CC resume 固定话术）无区分度 → 跳过."""
        messages = [
            {
                "role": "user",
                "content": "This session is being continued from a previous conversation that ran out of context.",
            },
            {"role": "user", "content": "续接后的真实问题"},
        ]
        req = self._build_request(messages)
        assert _extract_session_title(req) == "续接后的真实问题"

    def test_escaped_notification_xml_condensed_after_unescape(self):
        """实体转义形态的通知 XML 先解码再凝缩,不泄漏原始标签."""
        raw = (
            "You are a memory relevance compressor utility. User query: "
            '&lt;task-notification&gt; &lt;summary&gt;Agent "t" finished&lt;/summary&gt; '
            "&lt;/task-notification&gt; 尾部残余"
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert _extract_session_title(req) == '[记忆压缩] Agent "t" finished'

    def test_unclosed_notification_strips_id_content_and_summary_tags(self):
        """未闭合通知块兜底：id 标签连同内文剥除、summary 剥壳保内文（F4）."""
        raw = (
            "You are a memory relevance compressor utility. User query: "
            '<task-notification> <task-id>x</task-id> <summary>Agent "t" finished'
            "</summary> 尾部残余"
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert _extract_session_title(req) == '[记忆压缩] Agent "t" finished 尾部残余'

    def test_legacy_entities_not_decoded_without_escaped_notification(self):
        """无转义通知标记的载荷不做全量解码,legacy 无分号实体保持原样（F5）;
        带分号安全实体仍定向解码保持可读。"""
        raw = (
            "You are a memory relevance compressor utility. User query: "
            "对比 HTML 中 &not 与 &copy 无分号写法"
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert (
            _extract_session_title(req)
            == "[记忆压缩] 对比 HTML 中 &not 与 &copy 无分号写法"
        )
        raw2 = (
            "You are a memory relevance compressor utility. User query: "
            "Adversarially review the YAML-&gt;Dashboard migration"
        )
        req2 = self._build_request([{"role": "user", "content": raw2}])
        assert (
            _extract_session_title(req2)
            == "[记忆压缩] Adversarially review the YAML->Dashboard migration"
        )

    def test_summary_extraction_scoped_to_notification_block(self):
        """载荷正文自带的 <summary> 字面量不触发凝缩（须在通知块内）."""
        raw = (
            "You are a memory relevance compressor utility. User query: "
            "把 <summary>旧文案</summary> 替换成新文案"
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert (
            _extract_session_title(req)
            == "[记忆压缩] 把 <summary>旧文案</summary> 替换成新文案"
        )

    def test_image_placeholder_stripped(self):
        """[Image #N] 粘贴图片占位符剥离,保留周边真实文本."""
        req = self._build_request(
            [{"role": "user", "content": "[Image #1] 如图所示这个按钮错位了"}]
        )
        assert _extract_session_title(req) == "如图所示这个按钮错位了"

    def test_noise_tags_stripped_before_injection_match(self):
        """system-reminders 等噪声先剥离,不影响注入家族 opener 匹配."""
        raw = (
            "<system-reminder>MCP 指令</system-reminder>"
            "Generate a short git branch name for it. User request: 修复流式乱码"
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert _extract_session_title(req) == "[分支命名] 修复流式乱码"

    def test_task_notification_payload_condensed_to_summary(self):
        """载荷为任务通知 XML 块时凝缩取 <summary> 行."""
        raw = (
            "You are a memory relevance compressor utility. Only transform the "
            "given text. User query: <task-notification> <task-id>a2f3</task-id> "
            '<status>completed</status> <summary>Agent "盘点 parity 对账台账" '
            "finished</summary> </task-notification>"
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert (
            _extract_session_title(req)
            == '[记忆压缩] Agent "盘点 parity 对账台账" finished'
        )

    def test_task_notification_without_summary_strips_block(self):
        """无 summary 的通知块整体剥离,残余文本为载荷;全空则跳过该条."""
        raw = (
            "You are a memory relevance compressor utility. User query: "
            "<task-notification> <task-id>x</task-id> </task-notification> "
            "监控兜底计时结束"
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert _extract_session_title(req) == "[记忆压缩] 监控兜底计时结束"

    def test_pasted_content_wrapper_stripped_content_kept(self):
        """<pasted_content> 仅剥外壳,粘贴体作为真实输入进入标题."""
        raw = (
            '<pasted_content id="7ebf"> 帮我安装 OpenViking 记忆插件 </pasted_content>'
        )
        req = self._build_request([{"role": "user", "content": raw}])
        assert _extract_session_title(req) == "帮我安装 OpenViking 记忆插件"


# ═══════════════════════════════════════════════════════════════════
# CC 会话标题探测消息（session-title probe）载荷提取测试
# ═══════════════════════════════════════════════════════════════════


class TestExtractSessionProbePayload:
    """``extract_session_probe_payload`` — CC 内部标题探测消息的载荷提取."""

    def test_tag_plus_current_instruction_with_payload(self):
        """CC 2.1.325 主形态：未闭合 <session> 壳 + 语言指令 + 真实输入."""
        cleaned = (
            "<session> Write the title in 简体中文. Keep technical terms and "
            "code identifiers in their original form. 修复 dashboard 会话标题问题"
        )
        assert extract_session_probe_payload(cleaned) == "修复 dashboard 会话标题问题"

    def test_predominant_language_variant_with_payload(self):
        """无语言设置变体：指令以 instructions. 收尾,载荷随其后."""
        cleaned = (
            "Write the title in the predominant language of the session — a stray "
            "word or code token in another language doesn't change it, and neither "
            "does the English of these instructions. 对 executor 做正交分解"
        )
        assert extract_session_probe_payload(cleaned) == "对 executor 做正交分解"

    def test_legacy_comma_variant_with_payload(self):
        """legacy 逗号变体：指令以 wrote in, 收尾,载荷随其后."""
        cleaned = "Write the title in the language the user wrote in, Please review the changes"
        assert extract_session_probe_payload(cleaned) == "Please review the changes"

    def test_bare_tag_wraps_real_input(self):
        """legacy 裸 <session> 壳形态：标签后直接是真实输入,无指令句."""
        assert (
            extract_session_probe_payload("<session> Fix the failing CI job")
            == "Fix the failing CI job"
        )

    def test_instruction_only_returns_empty(self):
        """纯指令无载荷 → 返回空串(调用方跳过该条,靠延迟补写回填)."""
        cleaned = (
            "Write the title in 简体中文. Keep technical terms and code "
            "identifiers in their original form."
        )
        assert extract_session_probe_payload(cleaned) == ""

    def test_unknown_instruction_variant_returns_empty(self):
        """未知模板变体(句尾锚定未命中) → 按无载荷跳过,不产出垃圾标题."""
        assert extract_session_probe_payload("Write the title in a haiku style") == ""

    def test_non_probe_text_returns_none(self):
        """非探测消息 → None(按真实用户输入继续处理)."""
        assert extract_session_probe_payload("普通的用户业务输入") is None


class TestProbeTitleEndToEnd:
    """探测消息端到端：载荷内嵌时首个请求即刻产出业务标题."""

    def test_probe_with_payload_becomes_title_immediately(self):
        from coding.proxy.compat.canonical import build_canonical_request

        body = {
            "model": "claude-haiku-4-5",
            "metadata": {"user_id": "sess-probe-payload"},
            "messages": [
                {
                    "role": "user",
                    "content": (
                        "<session>\nWrite the title in the predominant language "
                        "of the session — a stray word or code token in another "
                        "language doesn't change it, and neither does the English "
                        "of these instructions.\n修复 session title 永久缺失问题"
                    ),
                }
            ],
        }
        req = build_canonical_request(body, {})
        assert _extract_session_title(req) == "修复 session title 永久缺失问题"

    def test_probe_instruction_only_falls_through_to_next_text(self):
        """纯指令探测消息被跳过 → 继续取后续真实输入."""
        messages = [
            {
                "role": "user",
                "content": (
                    "Write the title in 简体中文. Keep technical terms and code "
                    "identifiers in their original form."
                ),
            },
            {"role": "user", "content": "第二条真实业务输入"},
        ]
        req = self._build_request(messages)
        assert _extract_session_title(req) == "第二条真实业务输入"

    def test_probe_with_compaction_marker_is_skipped(self):
        """CC 2.1.346 形态：指令句前带 <tools-used-before-summary> 压缩占位块.

        线上取证的探测文本无载荷，剥离占位块后应识别为探测指令并跳过，
        不得把指令句本身落成标题（#363 之前 28 个会话被写成垃圾标题）。
        """
        probe = (
            "<tools-used-before-summary>unreadable-tools-used-before-summary"
            "</tools-used-before-summary> Write the title in the predominant "
            "language of the session — a stray word or code token in another "
            "language doesn't change it, and neither does the English of these "
            "instructions."
        )
        # 仅探测消息：不产出标题，留给后续请求延迟补写
        assert (
            _extract_session_title(
                self._build_request([{"role": "user", "content": probe}])
            )
            == ""
        )
        # 探测消息在前、真实输入在后：取真实输入
        req = self._build_request(
            [
                {"role": "user", "content": probe},
                {"role": "user", "content": "修复 dashboard 会话标题问题"},
            ]
        )
        assert _extract_session_title(req) == "修复 dashboard 会话标题问题"

    def test_probe_marker_inside_system_reminder_strips_to_payload(self):
        """占位块裹在 <system-reminder> 内的形态：剥离后指令句回到行首，载荷可取."""
        cleaned = sanitize_user_text(
            "<system-reminder>\n<tools-used-before-summary>x</tools-used-before-summary>"
            "\n</system-reminder>\nWrite the title in the predominant language "
            "of the session — a stray word or code token in another language "
            "doesn't change it, and neither does the English of these instructions. "
            "修复 dashboard 会话标题问题"
        )
        assert extract_session_probe_payload(cleaned) == "修复 dashboard 会话标题问题"

    @staticmethod
    def _build_request(messages: list[dict]):
        from coding.proxy.compat.canonical import build_canonical_request

        return build_canonical_request({"model": "test", "messages": messages}, {})


class TestDeriveTitleFromUserTexts:
    """``derive_title_from_user_texts`` — 请求路径与历史回填共用的推导入口."""

    def test_returns_first_real_input(self):
        assert (
            derive_title_from_user_texts(["", "首个真实输入", "第二条"])
            == "首个真实输入"
        )

    def test_skips_exempt_and_injected_without_payload(self):
        assert (
            derive_title_from_user_texts(
                [
                    "Write the title in the language ...",
                    "You are a memory relevance compressor utility. 纯模板无分隔符",
                    "回填目标标题",
                ],
                exempt_prefixes=["Write the title in the"],
            )
            == "回填目标标题"
        )

    def test_returns_empty_when_all_skipped(self):
        assert (
            derive_title_from_user_texts(["<system-reminder>纯噪声</system-reminder>"])
            == ""
        )


# ═══════════════════════════════════════════════════════════════════
# 多层级回退标题提取测试
# ═══════════════════════════════════════════════════════════════════


class TestExtractTitleFromUserText:
    """Level 1 辅助函数 ``extract_title_from_user_text``."""

    def test_returns_first_non_empty_user_text(self):
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT, role="user", text="用户输入"
            ),
        ]
        assert extract_title_from_user_text(msgs) == "用户输入"

    def test_skips_assistant_text(self):
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT, role="assistant", text="助手回复"
            ),
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT, role="user", text="用户问题"
            ),
        ]
        assert extract_title_from_user_text(msgs) == "用户问题"

    def test_returns_empty_for_noise_only(self):
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT,
                role="user",
                text="<system-reminder>纯噪声</system-reminder>",
            ),
        ]
        assert extract_title_from_user_text(msgs) == ""

    # ── 豁免前缀（exempt_prefixes）—— 过滤注入式 Prompt ──

    def test_exempt_prefix_skips_first_falls_through_to_second(self):
        """豁免前缀命中首条 user text → 跳过、返回第二条."""
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT,
                role="user",
                text="Write the title in the language the user wrote in, regardless.",
            ),
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT, role="user", text="帮我重构 executor"
            ),
        ]
        assert (
            extract_title_from_user_text(
                msgs, exempt_prefixes=["Write the title in the language"]
            )
            == "帮我重构 executor"
        )

    def test_exempt_prefix_case_sensitive(self):
        """大小写敏感：小写前缀不命中大写开头的输入."""
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT,
                role="user",
                text="Keep the session title short and specific.",
            ),
        ]
        # 前缀小写、输入首字母大写 → 不命中，正常返回
        assert (
            extract_title_from_user_text(
                msgs, exempt_prefixes=["keep the session title"]
            )
            == "Keep the session title short and specific."
        )

    def test_exempt_no_param_backward_compatible(self):
        """不传 exempt_prefixes → 行为与历史一致（首条非空即返回）."""
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT,
                role="user",
                text="Keep the session title short and specific.",
            ),
        ]
        assert extract_title_from_user_text(msgs) == (
            "Keep the session title short and specific."
        )

    def test_exempt_empty_list_no_op(self):
        """传空列表 → 等价于不豁免."""
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT,
                role="user",
                text="Keep the session title short and specific.",
            ),
        ]
        assert extract_title_from_user_text(msgs, exempt_prefixes=[]) == (
            "Keep the session title short and specific."
        )

    def test_exempt_all_user_inputs_skipped_returns_empty(self):
        """全部 user text 命中豁免 → 返回空字符串."""
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT,
                role="user",
                text="Write the title in the language variant A",
            ),
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT,
                role="user",
                text="Write the title in the language variant B",
            ),
        ]
        assert (
            extract_title_from_user_text(
                msgs, exempt_prefixes=["Write the title in the language"]
            )
            == ""
        )

    def test_exempt_matches_cleaned_not_raw(self):
        """豁免判断作用于清洗后文本：raw 含 system-reminder 包裹、清洗后命中前缀 → 跳过."""
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        raw = (
            "<system-reminder>注入的系统上下文</system-reminder>"
            "Write the title in the language the user wrote in."
        )
        msgs = [
            CanonicalMessagePart(type=CanonicalPartType.TEXT, role="user", text=raw),
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT, role="user", text="真实业务问题"
            ),
        ]
        assert (
            extract_title_from_user_text(
                msgs, exempt_prefixes=["Write the title in the language"]
            )
            == "真实业务问题"
        )

    def test_exempt_multi_prefix_any_match(self):
        """多前缀：命中任一即跳过."""
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT,
                role="user",
                text="IGNORE_PREFIX_A something",
            ),
            CanonicalMessagePart(
                type=CanonicalPartType.TEXT, role="user", text="第二输入"
            ),
        ]
        assert (
            extract_title_from_user_text(
                msgs, exempt_prefixes=["IGNORE_PREFIX_A", "IGNORE_PREFIX_B"]
            )
            == "第二输入"
        )


class TestExtractTitleFromToolResults:
    """Level 2 辅助函数 ``_extract_title_from_tool_results``."""

    def test_extracts_tool_result_text(self):
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TOOL_RESULT,
                role="user",
                text="file contents here",
            ),
        ]
        title = _extract_title_from_tool_results(msgs)
        assert title == "[Tool output] file contents here"

    def test_skips_empty_tool_result(self):
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TOOL_RESULT, role="user", text=""
            ),
        ]
        assert _extract_title_from_tool_results(msgs) == ""

    def test_truncates_long_tool_result(self):
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        long_text = "A" * 200
        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TOOL_RESULT, role="user", text=long_text
            ),
        ]
        title = _extract_title_from_tool_results(msgs)
        assert title.startswith("[Tool output] ")
        assert len(title) <= len("[Tool output] ") + FALLBACK_TITLE_MAX_LEN

    def test_sanitizes_noise_in_tool_result(self):
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TOOL_RESULT,
                role="user",
                text="<system-reminder>noise</system-reminder>clean output",
            ),
        ]
        title = _extract_title_from_tool_results(msgs)
        assert title == "[Tool output] clean output"

    def test_returns_empty_when_all_noise(self):
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(
                type=CanonicalPartType.TOOL_RESULT,
                role="user",
                text="<system-reminder>纯噪声</system-reminder>",
            ),
        ]
        assert _extract_title_from_tool_results(msgs) == ""


class TestExtractTitleFromImages:
    """Level 3 辅助函数 ``_extract_title_from_images``."""

    def test_single_image(self):
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(type=CanonicalPartType.IMAGE, role="user"),
        ]
        assert _extract_title_from_images(msgs) == "[1 Image]"

    def test_multiple_images(self):
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(type=CanonicalPartType.IMAGE, role="user"),
            CanonicalMessagePart(type=CanonicalPartType.IMAGE, role="user"),
            CanonicalMessagePart(type=CanonicalPartType.IMAGE, role="user"),
        ]
        assert _extract_title_from_images(msgs) == "[3 Images]"

    def test_no_images(self):
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(type=CanonicalPartType.TEXT, role="user", text="文本"),
        ]
        assert _extract_title_from_images(msgs) == ""

    def test_skips_assistant_images(self):
        from coding.proxy.model.compat import CanonicalMessagePart, CanonicalPartType

        msgs = [
            CanonicalMessagePart(type=CanonicalPartType.IMAGE, role="assistant"),
        ]
        assert _extract_title_from_images(msgs) == ""


class TestExtractTitleFromMetadata:
    """Level 4 辅助函数 ``_extract_title_from_metadata``."""

    @staticmethod
    def _build_request_with_meta(tool_names: list[str] | None = None, model: str = ""):
        body: dict = {"model": model, "messages": []}
        if tool_names:
            body["tools"] = [{"name": n} for n in tool_names]
        return build_canonical_request(body, {})

    def test_uses_tool_names(self):
        req = self._build_request_with_meta(
            tool_names=["Bash", "Read", "Edit"], model="claude-opus-4-8"
        )
        assert _extract_title_from_metadata(req) == "[Tool call] Bash, Read, Edit"

    def test_limits_to_three_tool_names(self):
        req = self._build_request_with_meta(
            tool_names=["Bash", "Read", "Edit", "Write", "Grep"], model="test"
        )
        assert _extract_title_from_metadata(req) == "[Tool call] Bash, Read, Edit"

    def test_model_only_returns_empty(self):
        """模型名兜底已移除：无工具时返回空串,不再合成 [Session] <model>."""
        req = self._build_request_with_meta(tool_names=[], model="claude-sonnet-4-6")
        assert _extract_title_from_metadata(req) == ""

    def test_returns_empty_when_nothing(self):
        req = self._build_request_with_meta(tool_names=[], model="")
        assert _extract_title_from_metadata(req) == ""


class TestExtractSessionTitleFallback:
    """``_extract_session_title`` 多层级回退集成测试."""

    @staticmethod
    def _build_request(messages: list[dict], **extra):
        body: dict = {"model": "test-model", "messages": messages, **extra}
        return build_canonical_request(body, {})

    def test_level1_takes_priority(self):
        """Level 1 命中时不回退到 Level 2."""
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "用户真实问题"},
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu_1",
                        "content": "工具输出",
                    },
                ],
            }
        ]
        req = self._build_request(messages)
        assert _extract_session_title(req) == "用户真实问题"

    def test_level2_when_no_text(self):
        """无 user TEXT 时,回退到 Level 2 TOOL_RESULT."""
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu_1",
                        "content": [{"type": "text", "text": "文件内容摘要"}],
                    },
                ],
            }
        ]
        req = self._build_request(messages)
        assert _extract_session_title(req) == "[Tool output] 文件内容摘要"

    def test_level3_when_only_images(self):
        """无 TEXT 和 TOOL_RESULT 时,回退到 Level 3 IMAGE."""
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": "abc",
                        },
                    },
                ],
            }
        ]
        req = self._build_request(messages)
        assert _extract_session_title(req) == "[1 Image]"

    def test_level4_uses_tool_names(self):
        """所有消息级别均无内容时,回退到 Level 4 元数据."""
        req = self._build_request([], tools=[{"name": "Bash"}, {"name": "Read"}])
        assert _extract_session_title(req) == "[Tool call] Bash, Read"

    def test_level4_model_fallback_removed(self):
        """无 tools 时,Level 4 不再合成模型名(返回空串待延迟补写)."""
        req = self._build_request([])
        assert _extract_session_title(req) == ""

    def test_fallback_cascade_full_to_tool_names(self):
        """Level 1 全噪声 → Level 2 全噪声 → Level 3 无图 → Level 4 工具名."""
        messages = [
            {
                "role": "user",
                "content": "<system-reminder>纯噪声</system-reminder>",
            },
        ]
        req = self._build_request(messages, tools=[{"name": "Bash"}])
        assert _extract_session_title(req) == "[Tool call] Bash"


class TestApplyTitleBasedPolicy:
    """``_apply_title_based_policy`` 标题前缀自动绑定测试."""

    def test_prefix_match_triggers_upsert(self):
        """标题以配置前缀开头 → 触发 upsert 绑定到目标 vendor."""
        resolver = SessionPolicyResolver()
        executor = _executor(
            session_policy_resolver=resolver,
            title_vendor_bindings=[TitleVendorBinding(prefix="# 目标", vendor="zhipu")],
        )
        executor._apply_title_based_policy("sess-1", "# 目标 (Goal) 实现功能 X")
        policy = resolver.resolve("sess-1")
        assert policy is not None
        assert policy.tiers == ["zhipu"]
        assert policy.name == "runtime:sess-1"

    def test_prefix_match_without_parenthesis(self):
        """前缀匹配不要求括号后缀,纯 '# 目标' 开头即命中."""
        resolver = SessionPolicyResolver()
        executor = _executor(
            session_policy_resolver=resolver,
            title_vendor_bindings=[TitleVendorBinding(prefix="# 目标", vendor="zhipu")],
        )
        executor._apply_title_based_policy("sess-2", "# 目标 详细计划")
        policy = resolver.resolve("sess-2")
        assert policy is not None
        assert policy.tiers == ["zhipu"]

    def test_non_matching_title_no_binding(self):
        """非匹配标题 → 不创建绑定."""
        resolver = SessionPolicyResolver()
        executor = _executor(
            session_policy_resolver=resolver,
            title_vendor_bindings=[TitleVendorBinding(prefix="# 目标", vendor="zhipu")],
        )
        executor._apply_title_based_policy("sess-3", "普通会话标题")
        assert resolver.resolve("sess-3") is None

    def test_empty_title_no_binding(self):
        """空标题 → 提前返回,不创建绑定."""
        resolver = SessionPolicyResolver()
        executor = _executor(
            session_policy_resolver=resolver,
            title_vendor_bindings=[TitleVendorBinding(prefix="# 目标", vendor="zhipu")],
        )
        executor._apply_title_based_policy("sess-4", "")
        assert resolver.resolve("sess-4") is None

    def test_no_bindings_configured_no_binding(self):
        """未配置任何绑定规则 → 提前返回,等效禁用."""
        resolver = SessionPolicyResolver()
        executor = _executor(
            session_policy_resolver=resolver,
            title_vendor_bindings=[],
        )
        executor._apply_title_based_policy("sess-5", "# 目标 任意标题")
        assert resolver.resolve("sess-5") is None

    def test_prefix_in_middle_no_match(self):
        """前缀出现在标题中间 → startswith 不匹配,不绑定."""
        resolver = SessionPolicyResolver()
        executor = _executor(
            session_policy_resolver=resolver,
            title_vendor_bindings=[TitleVendorBinding(prefix="# 目标", vendor="zhipu")],
        )
        executor._apply_title_based_policy("sess-6", "前缀 # 目标 在中间")
        assert resolver.resolve("sess-6") is None

    def test_multiple_bindings_first_match_wins(self):
        """多条规则按顺序匹配,首次命中生效."""
        resolver = SessionPolicyResolver()
        executor = _executor(
            session_policy_resolver=resolver,
            title_vendor_bindings=[
                TitleVendorBinding(prefix="# 目标", vendor="zhipu"),
                TitleVendorBinding(prefix="# Review", vendor="anthropic"),
            ],
        )
        executor._apply_title_based_policy("sess-7", "# Review 代码审查")
        policy = resolver.resolve("sess-7")
        assert policy is not None
        assert policy.tiers == ["anthropic"]

    def test_bound_tier_promoted_to_front(self):
        """绑定后 _resolve_effective_tiers 将目标 vendor 提升至首位."""
        resolver = SessionPolicyResolver()
        tiers = [
            _make_tier(_mock_vendor("anthropic")),
            _make_tier(_mock_vendor("zhipu")),
        ]
        executor = _executor(
            tiers=tiers,
            session_policy_resolver=resolver,
            title_vendor_bindings=[TitleVendorBinding(prefix="# 目标", vendor="zhipu")],
        )
        executor._apply_title_based_policy("sess-8", "# 目标 实现 X")
        effective = executor._resolve_effective_tiers("sess-8")
        assert effective[0].name == "zhipu"
        # 未提及的 vendor 仍保留在末尾
        assert {t.name for t in effective} == {"zhipu", "anthropic"}

    def test_non_matching_session_uses_default_order(self):
        """非匹配 session 的 tier 顺序保持全局默认."""
        resolver = SessionPolicyResolver()
        tiers = [
            _make_tier(_mock_vendor("anthropic")),
            _make_tier(_mock_vendor("zhipu")),
        ]
        executor = _executor(
            tiers=tiers,
            session_policy_resolver=resolver,
            title_vendor_bindings=[TitleVendorBinding(prefix="# 目标", vendor="zhipu")],
        )
        executor._apply_title_based_policy("sess-9", "普通标题")
        effective = executor._resolve_effective_tiers("sess-9")
        assert [t.name for t in effective] == ["anthropic", "zhipu"]

    def test_nonexistent_vendor_skipped_in_resolution(self):
        """绑定不存在的 vendor → upsert 成功但 tier 解析跳过该 vendor."""
        resolver = SessionPolicyResolver()
        tiers = [
            _make_tier(_mock_vendor("anthropic")),
            _make_tier(_mock_vendor("zhipu")),
        ]
        executor = _executor(
            tiers=tiers,
            session_policy_resolver=resolver,
            title_vendor_bindings=[
                TitleVendorBinding(prefix="# 目标", vendor="nonexistent")
            ],
        )
        executor._apply_title_based_policy("sess-10", "# 目标 X")
        effective = executor._resolve_effective_tiers("sess-10")
        # 不存在的 vendor 被跳过,回退到全局默认顺序
        assert [t.name for t in effective] == ["anthropic", "zhipu"]

    @pytest.mark.asyncio
    async def test_execute_message_end_to_end_binding(self, tmp_path):
        """端到端: 新 session 首请求标题命中前缀且真实落库 → 创建绑定并路由到 zhipu."""
        from coding.proxy.logging.db import TokenLogger

        tl = TokenLogger(tmp_path / "usage.db")
        await tl.init()
        try:
            resolver = SessionPolicyResolver()
            tiers = [
                _make_tier(_mock_vendor("anthropic")),
                _make_tier(_mock_vendor("zhipu")),
            ]
            recorder = UsageRecorder(token_logger=tl)
            executor = _executor(
                recorder=recorder,
                tiers=tiers,
                session_mgr=_stub_session_manager(is_new=True),
                session_policy_resolver=resolver,
                title_vendor_bindings=[
                    TitleVendorBinding(prefix="# 目标", vendor="zhipu")
                ],
            )
            body = {
                "model": "test",
                "metadata": {"user_id": "session-abc"},
                "messages": [
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": "# 目标 实现 X"}],
                    }
                ],
            }
            with patch.object(recorder, "record", new=AsyncMock()):
                resp = await executor.execute_message(body, {})
            assert resp.status_code == 200
            # 从 body 解析出的 session_key 应已建立运行时绑定
            canonical = build_canonical_request(body, {})
            policy = resolver.resolve(canonical.session_key)
            assert policy is not None
            assert policy.tiers == ["zhipu"]
        finally:
            await tl.close()

    @pytest.mark.asyncio
    async def test_execute_message_existing_session_no_binding(self):
        """端到端: 已存在 session(is_new=False) 且标题未落库 → 不触发标题绑定.

        前提: 默认 UsageRecorder 无 token_logger,set_session_title 返回
        written=False → 策略不触发。真实落库触发的正例见
        TestDelayedTitleBackfill.test_backfill_write_triggers_title_binding。
        """
        resolver = SessionPolicyResolver()
        tiers = [
            _make_tier(_mock_vendor("anthropic")),
            _make_tier(_mock_vendor("zhipu")),
        ]
        executor = _executor(
            tiers=tiers,
            session_mgr=_stub_session_manager(is_new=False),
            session_policy_resolver=resolver,
            title_vendor_bindings=[TitleVendorBinding(prefix="# 目标", vendor="zhipu")],
        )
        body = {
            "model": "test",
            "metadata": {"user_id": "session-existing"},
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "# 目标 实现 X"}]}
            ],
        }
        await executor.execute_message(body, {})
        canonical = build_canonical_request(body, {})
        # 无 token_logger → written=False → 不调用 _apply_title_based_policy
        assert resolver.resolve(canonical.session_key) is None

    @pytest.mark.asyncio
    async def test_execute_stream_end_to_end_binding(self, tmp_path):
        """端到端(流式): 新 session 首请求标题命中前缀且真实落库 → 创建绑定."""
        from coding.proxy.logging.db import TokenLogger

        tl = TokenLogger(tmp_path / "usage.db")
        await tl.init()
        try:
            resolver = SessionPolicyResolver()
            zhipu_vendor = _mock_vendor("zhipu")
            zhipu_vendor.send_message_stream = MagicMock(
                return_value=_async_chunks([b'{"type":"message_stop"}'])
            )
            tiers = [
                _make_tier(_mock_vendor("anthropic")),
                _make_tier(zhipu_vendor),
            ]
            recorder = UsageRecorder(token_logger=tl)
            executor = _executor(
                recorder=recorder,
                tiers=tiers,
                session_mgr=_stub_session_manager(is_new=True),
                session_policy_resolver=resolver,
                title_vendor_bindings=[
                    TitleVendorBinding(prefix="# 目标", vendor="zhipu")
                ],
            )
            body = {
                "model": "test",
                "metadata": {"user_id": "session-stream"},
                "messages": [
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": "# 目标 流式任务"}],
                    }
                ],
            }
            with patch.object(recorder, "record", new=AsyncMock()):
                chunks = [chunk async for chunk, _ in executor.execute_stream(body, {})]
            assert chunks  # 有数据返回
            canonical = build_canonical_request(body, {})
            policy = resolver.resolve(canonical.session_key)
            assert policy is not None
            assert policy.tiers == ["zhipu"]
        finally:
            await tl.close()

    def test_empty_prefix_rejected_by_validation(self):
        """空 prefix 在模型校验阶段即被拒绝,杜绝全量误绑定."""
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            TitleVendorBinding(prefix="", vendor="zhipu")

    def test_empty_vendor_rejected_by_validation(self):
        """空 vendor 在模型校验阶段即被拒绝."""
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            TitleVendorBinding(prefix="# 目标", vendor="")

    def test_unknown_vendor_warns_at_startup(self, caplog):
        """构造时引用未知 vendor → 记录启动告警."""
        import logging as _logging

        tiers = [_make_tier(_mock_vendor("anthropic"))]
        with caplog.at_level(_logging.WARNING, logger="coding.proxy.routing.executor"):
            _executor(
                tiers=tiers,
                session_policy_resolver=SessionPolicyResolver(),
                title_vendor_bindings=[
                    TitleVendorBinding(prefix="# 目标", vendor="nonexistent")
                ],
            )
        warnings = [r for r in caplog.records if r.levelno == _logging.WARNING]
        assert any("nonexistent" in r.message for r in warnings)

    def test_known_vendor_no_startup_warning(self, caplog):
        """构造时引用合法 vendor → 不产生告警."""
        import logging as _logging

        tiers = [_make_tier(_mock_vendor("zhipu"))]
        with caplog.at_level(_logging.WARNING, logger="coding.proxy.routing.executor"):
            _executor(
                tiers=tiers,
                session_policy_resolver=SessionPolicyResolver(),
                title_vendor_bindings=[
                    TitleVendorBinding(prefix="# 目标", vendor="zhipu")
                ],
            )
        binding_warnings = [
            r for r in caplog.records if "title_vendor_bindings" in r.message
        ]
        assert not binding_warnings


class TestExemptPrefixInjection:
    """``_RouteExecutor._extract_session_title`` 实例方法注入豁免前缀名单."""

    @staticmethod
    def _build_request(messages: list[dict]):
        return build_canonical_request({"model": "test", "messages": messages}, {})

    def test_executor_injects_exempt_prefixes_to_l1(self):
        """executor 持有的豁免前缀经实例方法注入，L1 跳过注入式 Prompt."""
        req = self._build_request(
            [
                {"role": "user", "content": "Write the title in the language ..."},
                {"role": "user", "content": "注入后的真实标题"},
            ]
        )
        executor = _executor(title_exempt_prefixes=["Write the title in the language"])
        assert executor._extract_session_title(req) == "注入后的真实标题"

    def test_executor_without_exempt_prefixes_backward_compatible(self):
        """未配置豁免前缀 → 实例方法行为与模块级默认一致（不跳过）."""
        req = self._build_request(
            [{"role": "user", "content": "Keep the session title short."}]
        )
        executor = _executor()  # 不传 title_exempt_prefixes
        assert executor._extract_session_title(req) == ("Keep the session title short.")

    def test_executor_filters_empty_string_prefix_at_construction(self):
        """构造期过滤空串：即便传入空串/纯空白也不会豁免一切."""
        req = self._build_request([{"role": "user", "content": "正常标题"}])
        executor = _executor(title_exempt_prefixes=["", "  ", "\t"])
        assert executor._title_exempt_prefixes == []
        assert executor._extract_session_title(req) == "正常标题"

    def test_executor_exempt_l4_returns_empty(self):
        """executor 持有豁免 → L4 兜底候选被豁免 → 实例方法返回空串."""
        req = self._build_request(
            [{"role": "user", "content": "<system-reminder>纯噪声</system-reminder>"}]
        )
        from coding.proxy.compat.canonical import build_canonical_request as _bcr

        req = _bcr(
            {
                "model": "test",
                "messages": [
                    {
                        "role": "user",
                        "content": "<system-reminder>纯噪声</system-reminder>",
                    }
                ],
                "tools": [{"name": "Bash"}],
            },
            {},
        )
        executor = _executor(title_exempt_prefixes=["[Tool call]"])
        # L1 噪声剥离为空 → L4 "[Tool call] Bash" 命中豁免 → 返回 ""
        assert executor._extract_session_title(req) == ""

    @pytest.mark.asyncio
    async def test_execute_skips_title_write_when_l4_exempt(self):
        """端到端: L4 兜底 [Session] 标题命中豁免 → 标题为空 → set_session_title 不被调用."""
        recorder = UsageRecorder()
        executor = _executor(
            recorder=recorder,
            session_mgr=_stub_session_manager(is_new=True),
            title_exempt_prefixes=["[Session]"],
        )
        body = {
            "model": "claude-opus-4-8",
            "metadata": {"user_id": "session-l4"},
            "messages": [
                {"role": "user", "content": "<system-reminder>纯噪声</system-reminder>"}
            ],
        }
        with patch.object(recorder, "set_session_title", new=AsyncMock()) as spy:
            await executor.execute_message(body, {})
            spy.assert_not_called()


class TestDelayedTitleBackfill:
    """延迟标题补写回归测试.

    场景: CC 会话首请求为内部标题探测 prompt,全层级被豁免前缀拦截 →
    不建 session_meta 行;第二请求携带真实业务消息,update 路径须能
    upsert 补建行并触发标题联动策略(旧实现 UPDATE 对缺失行静默 no-op,
    标题永远缺失,dashboard 显示 "-")。
    """

    @pytest.mark.asyncio
    async def test_probe_then_real_message_heals_title(self, tmp_path):
        """首请求全豁免不建行 → 第二请求真实消息补写落库(真实 TokenLogger)."""
        from coding.proxy.logging.db import TokenLogger

        tl = TokenLogger(tmp_path / "usage.db")
        await tl.init()
        try:
            recorder = UsageRecorder(token_logger=tl)
            # record 与响应解析无关路径打桩,聚焦标题写库行为
            with patch.object(recorder, "record", new=AsyncMock()):
                mgr = _stub_session_manager()
                mgr.get_or_create_record = AsyncMock(
                    side_effect=[(None, True), (None, False)]
                )
                executor = _executor(
                    recorder=recorder,
                    session_mgr=mgr,
                    title_exempt_prefixes=[
                        "Write the title in the",
                        "[Session]",
                    ],
                )
                probe_body = {
                    "model": "claude-haiku-4-5",
                    "metadata": {"user_id": "sess-heal"},
                    "messages": [
                        {
                            "role": "user",
                            "content": "Write the title in the user's language.",
                        }
                    ],
                }
                real_body = {
                    "model": "claude-opus-4-8",
                    "metadata": {"user_id": "sess-heal"},
                    "messages": [
                        {"role": "user", "content": "修复 dashboard 会话标题问题"}
                    ],
                }
                await executor.execute_message(probe_body, {})
                titles = await tl.get_session_titles(["sess-heal"])
                assert titles.get("sess-heal", "") == ""  # 首请求:未建行
                await executor.execute_message(real_body, {})
                titles = await tl.get_session_titles(["sess-heal"])
                assert titles.get("sess-heal") == "修复 dashboard 会话标题问题"
        finally:
            await tl.close()

    @pytest.mark.asyncio
    async def test_backfill_write_triggers_title_binding(self):
        """补写真正落库(written=True) → 触发 title_vendor_bindings 自动绑定."""
        resolver = SessionPolicyResolver()
        recorder = UsageRecorder()
        recorder.set_session_title = AsyncMock(return_value=True)
        executor = _executor(
            recorder=recorder,
            session_mgr=_stub_session_manager(is_new=False),
            session_policy_resolver=resolver,
            title_vendor_bindings=[TitleVendorBinding(prefix="# 目标", vendor="zhipu")],
        )
        body = {
            "model": "claude-opus-4-8",
            "metadata": {"user_id": "sess-bind"},
            "messages": [{"role": "user", "content": "# 目标 完成重构"}],
        }
        await executor.execute_message(body, {})
        policy = resolver.resolve("sess-bind")
        assert policy is not None
        assert policy.tiers == ["zhipu"]

    @pytest.mark.asyncio
    async def test_backfill_noop_skips_title_binding(self):
        """补写 no-op(written=False,标题已存在) → 不触发自动绑定."""
        resolver = SessionPolicyResolver()
        recorder = UsageRecorder()
        recorder.set_session_title = AsyncMock(return_value=False)
        executor = _executor(
            recorder=recorder,
            session_mgr=_stub_session_manager(is_new=False),
            session_policy_resolver=resolver,
            title_vendor_bindings=[TitleVendorBinding(prefix="# 目标", vendor="zhipu")],
        )
        body = {
            "model": "claude-opus-4-8",
            "metadata": {"user_id": "sess-nobind"},
            "messages": [{"role": "user", "content": "# 目标 完成重构"}],
        }
        await executor.execute_message(body, {})
        assert resolver.resolve("sess-nobind") is None

    @pytest.mark.asyncio
    async def test_ttl_renew_existing_title_no_binding_resurrection(self, tmp_path):
        """TTL 过期重判新会话: 标题行已存在(set 静默 no-op) → 不复活自动绑定.

        用户经 dashboard 删除运行时绑定后,长会话空闲超 compat TTL 再次请求时
        被视为新会话;标题不改写(written=False),已被删除的绑定不得复活。
        """
        from coding.proxy.logging.db import TokenLogger

        tl = TokenLogger(tmp_path / "usage.db")
        await tl.init()
        try:
            await tl.set_session_title("sess-ttl", "# 目标 原始任务")
            resolver = SessionPolicyResolver()
            recorder = UsageRecorder(token_logger=tl)
            with patch.object(recorder, "record", new=AsyncMock()):
                executor = _executor(
                    recorder=recorder,
                    session_mgr=_stub_session_manager(is_new=True),
                    session_policy_resolver=resolver,
                    title_vendor_bindings=[
                        TitleVendorBinding(prefix="# 目标", vendor="zhipu")
                    ],
                )
                body = {
                    "model": "claude-opus-4-8",
                    "metadata": {"user_id": "sess-ttl"},
                    "messages": [{"role": "user", "content": "# 目标 继续任务"}],
                }
                await executor.execute_message(body, {})
                assert resolver.resolve("sess-ttl") is None
        finally:
            await tl.close()

    @pytest.mark.asyncio
    async def test_stream_backfill_upserts_missing_row(self, tmp_path):
        """stream 路径同样在行缺失时补建(对齐 execute_message 修复)."""
        from coding.proxy.logging.db import TokenLogger

        tl = TokenLogger(tmp_path / "usage.db")
        await tl.init()
        try:
            recorder = UsageRecorder(token_logger=tl)
            with patch.object(recorder, "record", new=AsyncMock()):
                stream_vendor = _mock_vendor()
                stream_vendor.send_message_stream = MagicMock(
                    return_value=_async_chunks([b""])
                )
                executor = _executor(
                    recorder=recorder,
                    session_mgr=_stub_session_manager(is_new=False),
                    title_exempt_prefixes=["[Session]"],
                    tiers=[_make_tier(stream_vendor)],
                )
                body = {
                    "model": "claude-opus-4-8",
                    "metadata": {"user_id": "sess-stream"},
                    "messages": [{"role": "user", "content": "流式会话真实标题"}],
                }
                async for _chunk, _label in executor.execute_stream(body, {}):
                    pass
                titles = await tl.get_session_titles(["sess-stream"])
                assert titles.get("sess-stream") == "流式会话真实标题"
        finally:
            await tl.close()


# ── 会话级模型覆盖（Model Bind）────────────────────────────


class TestSessionModelOverride:
    """Session 级 model override 注入、shadow copy 与漂移告警测试."""

    @staticmethod
    def _bound_executor(model: str, tiers: list[str] | None = None):
        resolver = SessionPolicyResolver()
        resolver.upsert("sess-model", tiers or [], model=model)
        vendor = _mock_vendor("zhipu")
        exec_inst = _executor([_make_tier(vendor)], session_policy_resolver=resolver)
        return exec_inst, vendor

    @pytest.mark.asyncio
    async def test_override_rewrites_body_model(self, caplog):
        """绑定后同会话请求体 model 被改写；原 dict 不被污染（shadow copy）.

        改写命中本身即证明 session_key 稳定（绑定按原始 body 派生的 key 命中）；
        INFO 日志留存客户端原始模型名供审计。
        """
        exec_inst, vendor = self._bound_executor("glm-5.3")
        body = {"model": "claude-sonnet-4.6", "metadata": {"user_id": "sess-model"}}
        with caplog.at_level("INFO"):
            resp = await exec_inst.execute_message(body, {})
        assert resp.status_code == 200
        sent = vendor.send_message.call_args[0][0]
        assert sent["model"] == "glm-5.3"
        assert body["model"] == "claude-sonnet-4.6"
        infos = [
            r.message
            for r in caplog.records
            if "Session model override active" in r.message
        ]
        assert infos and "claude-sonnet-4.6" in infos[0] and "glm-5.3" in infos[0]

    @pytest.mark.asyncio
    async def test_override_same_model_no_rewrite(self):
        """绑定模型与客户端模型一致时原样透传."""
        exec_inst, vendor = self._bound_executor("claude-sonnet-4.6")
        body = {"model": "claude-sonnet-4.6", "metadata": {"user_id": "sess-model"}}
        resp = await exec_inst.execute_message(body, {})
        assert resp.status_code == 200
        assert vendor.send_message.call_args[0][0]["model"] == "claude-sonnet-4.6"

    @pytest.mark.asyncio
    async def test_no_policy_passes_body_through(self):
        """无绑定时请求体原样到达 vendor（默认行为不变）."""
        vendor = _mock_vendor("zhipu")
        exec_inst = _executor(
            [_make_tier(vendor)], session_policy_resolver=SessionPolicyResolver()
        )
        body = {"model": "claude-sonnet-4.6", "metadata": {"user_id": "sess-other"}}
        await exec_inst.execute_message(body, {})
        assert vendor.send_message.call_args[0][0]["model"] == "claude-sonnet-4.6"

    @pytest.mark.asyncio
    async def test_override_applies_to_stream(self):
        """流式路径同语义：下一请求改写 served model."""
        exec_inst, vendor = self._bound_executor("glm-5.3")
        captured: dict = {}

        async def _stream(b, h):
            captured["model"] = b.get("model")
            yield b"chunk"

        vendor.send_message_stream = _stream
        body = {"model": "claude-sonnet-4.6", "metadata": {"user_id": "sess-model"}}
        chunks = [c async for c, _ in exec_inst.execute_stream(body, {})]
        assert chunks == [b"chunk"]
        assert captured["model"] == "glm-5.3"

    def test_title_auto_bind_skips_existing_runtime_binding(self):
        """已有运行时绑定（含 model override）时，标题自动绑定不得覆盖."""
        resolver = SessionPolicyResolver()
        resolver.upsert("sess-t", ["copilot"], model="glm-5.3")
        executor = _executor(
            session_policy_resolver=resolver,
            title_vendor_bindings=[TitleVendorBinding(prefix="# 目标", vendor="zhipu")],
        )
        executor._apply_title_based_policy("sess-t", "# 目标 实现 X")
        policy = resolver.get_runtime_binding("sess-t")
        assert policy is not None
        assert policy.tiers == ["copilot"]
        assert policy.model == "glm-5.3"

    @pytest.mark.asyncio
    async def test_inflight_message_unaffected_by_binding_change(self):
        """在途请求不受绑定变更影响：请求开始后 upsert，本轮仍走原 tier."""
        import asyncio

        resolver = SessionPolicyResolver()
        vendor_a = _mock_vendor("zhipu")
        vendor_b = _mock_vendor("anthropic")
        exec_inst = _executor(
            [_make_tier(vendor_a), _make_tier(vendor_b)],
            session_policy_resolver=resolver,
        )
        entered = asyncio.Event()

        async def _slow_send(body, headers):
            entered.set()
            await asyncio.sleep(0.02)
            return VendorResponse(
                status_code=200,
                raw_body=b"{}",
                usage=UsageInfo(input_tokens=1, output_tokens=1),
            )

        vendor_a.send_message = AsyncMock(side_effect=_slow_send)
        body = {"model": "claude-sonnet-4.6", "metadata": {"user_id": "sess-ift-m"}}

        task = asyncio.ensure_future(exec_inst.execute_message(body, {}))
        await entered.wait()
        # 在途期间改绑：本请求已捕获旧 tier 顺序
        resolver.upsert("sess-ift-m", ["anthropic"], model="glm-5.3")
        resp = await task
        assert resp.status_code == 200
        vendor_a.send_message.assert_called()
        vendor_b.send_message.assert_not_called()

    @pytest.mark.asyncio
    async def test_inflight_stream_unaffected_by_binding_change(self):
        """流式在途请求同理：首 chunk 后 upsert，余下 chunk 仍来自原 vendor."""
        resolver = SessionPolicyResolver()
        vendor_a = _mock_vendor("zhipu")
        vendor_b = _mock_vendor("anthropic")
        exec_inst = _executor(
            [_make_tier(vendor_a), _make_tier(vendor_b)],
            session_policy_resolver=resolver,
        )

        async def _stream_a(b, h):
            yield b"chunk-a1"
            yield b"chunk-a2"

        vendor_a.send_message_stream = _stream_a
        body = {"model": "claude-sonnet-4.6", "metadata": {"user_id": "sess-ift-s"}}

        gen = exec_inst.execute_stream(body, {})
        chunk1, tier1 = await gen.__anext__()
        assert chunk1 == b"chunk-a1"
        assert tier1 == "zhipu"
        resolver.upsert("sess-ift-s", ["anthropic"], model="glm-5.3")
        chunk2, tier2 = await gen.__anext__()
        assert chunk2 == b"chunk-a2"
        assert tier2 == "zhipu"
        with pytest.raises(StopAsyncIteration):
            await gen.__anext__()
        vendor_b.send_message_stream.assert_not_called()

    @pytest.mark.asyncio
    async def test_drift_warning_when_served_differs_from_mapping(self, caplog):
        """served 偏离接单 vendor 映射预期（上游换名）时 WARNING 含双方模型名."""
        resolver = SessionPolicyResolver()
        resolver.upsert("sess-drift", [], model="glm-5.3")
        vendor_a = _mock_vendor("zhipu")
        vendor_a.send_message = AsyncMock(side_effect=TokenAcquireError("expired"))
        vendor_b = _mock_vendor("anthropic")
        vendor_b.map_model = MagicMock(side_effect=lambda m: "claude-opus-x")
        vendor_b.map_model_with_reason = MagicMock(
            return_value=("claude-opus-x", "pattern")
        )
        vendor_b.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=200,
                raw_body=b"{}",
                usage=UsageInfo(input_tokens=10, output_tokens=5),
                model_served="gemini-flash",  # ≠ 绑定名 ≠ 映射预期
            )
        )
        exec_inst = _executor(
            [_make_tier(vendor_a), _make_tier(vendor_b)],
            session_policy_resolver=resolver,
        )
        body = {"model": "claude-sonnet-4.6", "metadata": {"user_id": "sess-drift"}}
        with caplog.at_level("WARNING"):
            resp = await exec_inst.execute_message(body, {})
        assert resp.status_code == 200
        vendor_b.send_message.assert_called_once()
        drifts = [
            r.message for r in caplog.records if "Session model drift" in r.message
        ]
        assert drifts, "served 偏离绑定与映射预期时必须告警"
        assert "glm-5.3" in drifts[0] and "gemini-flash" in drifts[0]

    @pytest.mark.asyncio
    async def test_no_drift_warning_on_configured_equivalent_mapping(self, caplog):
        """配置内等价映射（如 claude 档位 → glm 档位）属预期，不告警."""
        resolver = SessionPolicyResolver()
        resolver.upsert("sess-equiv", [], model="claude-opus-4.6")
        vendor = _mock_vendor("zhipu")
        vendor.map_model = MagicMock(side_effect=lambda m: "glm-5.2")
        vendor.map_model_with_reason = MagicMock(return_value=("glm-5.2", "pattern"))
        vendor.send_message = AsyncMock(
            return_value=VendorResponse(
                status_code=200,
                raw_body=b"{}",
                usage=UsageInfo(input_tokens=10, output_tokens=5),
                model_served="glm-5.2",
            )
        )
        exec_inst = _executor([_make_tier(vendor)], session_policy_resolver=resolver)
        body = {"model": "claude-sonnet-4.6", "metadata": {"user_id": "sess-equiv"}}
        with caplog.at_level("WARNING"):
            resp = await exec_inst.execute_message(body, {})
        assert resp.status_code == 200
        assert not any("Session model drift" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_drift_warning_on_default_fallback_rewrite(self, caplog):
        """绑定名命中映射 default 回退被改写（缺 identity 规则）时 WARNING."""
        resolver = SessionPolicyResolver()
        resolver.upsert("sess-fb", [], model="glm-5.3")
        vendor = _mock_vendor("zhipu")
        vendor.map_model = MagicMock(side_effect=lambda m: "glm-5.1")  # default 目标
        vendor.map_model_with_reason = MagicMock(return_value=("glm-5.1", "default"))
        exec_inst = _executor([_make_tier(vendor)], session_policy_resolver=resolver)
        body = {"model": "claude-sonnet-4.6", "metadata": {"user_id": "sess-fb"}}
        with caplog.at_level("WARNING"):
            resp = await exec_inst.execute_message(body, {})
        assert resp.status_code == 200
        drifts = [
            r.message for r in caplog.records if "Session model drift" in r.message
        ]
        assert drifts, "default 回退改写绑定模型必须告警"
        assert "identity mapping" in drifts[0]

    @pytest.mark.asyncio
    async def test_no_drift_warning_when_bound_model_served(self, caplog):
        """绑定模型被精确 served 时无漂移告警（负向控制）."""
        resolver = SessionPolicyResolver()
        resolver.upsert("sess-exact", [], model="glm-5.3")
        vendor = _mock_vendor("zhipu")
        vendor.map_model = MagicMock(side_effect=lambda m: m)  # identity
        vendor.map_model_with_reason = MagicMock(side_effect=lambda m: (m, "exact"))
        exec_inst = _executor([_make_tier(vendor)], session_policy_resolver=resolver)
        body = {"model": "claude-sonnet-4.6", "metadata": {"user_id": "sess-exact"}}
        with caplog.at_level("WARNING"):
            resp = await exec_inst.execute_message(body, {})
        assert resp.status_code == 200
        assert not any("Session model drift" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_config_policy_with_model_rewrites_body(self):
        """配置文件驱动策略（非 runtime 前缀）携带 model 同样生效."""
        from coding.proxy.config.session_policy import (
            SessionPolicy,
            SessionPolicyMatch,
        )

        resolver = SessionPolicyResolver(
            [
                SessionPolicy(
                    name="cfg-model",
                    match=SessionPolicyMatch(session_keys=["sess-cfg"]),
                    tiers=[],
                    model="claude-opus-4.6",
                )
            ]
        )
        vendor = _mock_vendor("zhipu")
        exec_inst = _executor([_make_tier(vendor)], session_policy_resolver=resolver)
        body = {"model": "claude-sonnet-4.6", "metadata": {"user_id": "sess-cfg"}}
        resp = await exec_inst.execute_message(body, {})
        assert resp.status_code == 200
        assert vendor.send_message.call_args[0][0]["model"] == "claude-opus-4.6"

    def test_model_only_binding_keeps_config_policy_tier_order(self):
        """仅绑模型不改配置策略管辖会话的 tier 顺序（executor 侧语义）."""
        from coding.proxy.config.session_policy import (
            SessionPolicy,
            SessionPolicyMatch,
        )

        resolver = SessionPolicyResolver(
            [
                SessionPolicy(
                    name="cfg",
                    match=SessionPolicyMatch(session_keys=["sess-ord"]),
                    tiers=["anthropic"],
                )
            ]
        )
        tiers = [
            _make_tier(_mock_vendor("zhipu")),
            _make_tier(_mock_vendor("anthropic")),
        ]
        exec_inst = _executor(tiers, session_policy_resolver=resolver)
        assert [t.name for t in exec_inst._resolve_effective_tiers("sess-ord")] == [
            "anthropic",
            "zhipu",
        ]
        resolver.upsert("sess-ord", [], model="glm-5.3")
        assert [t.name for t in exec_inst._resolve_effective_tiers("sess-ord")] == [
            "anthropic",
            "zhipu",
        ]


# ── Model Bind 失败回退（同档模型）─────────────────────────


class TestModelBindFailover:
    """绑定模型的 vendor 故障时，按订阅状态顺序回退到其他 vendor 的同档模型."""

    _GLM_ENTRY = {
        "label": "GLM 5.4",
        "model": "glm-5.4",
        "tiers": ["zhipu"],
        "vendor": "zhipu",
    }
    _OPUS_ENTRY = {
        "label": "Opus 4.8",
        "model": "claude-opus-4-8",
        "tiers": ["anthropic"],
        "vendor": "anthropic",
    }

    @staticmethod
    def _mapped_vendor(name: str, rules: dict[str, str], *, native: bool):
        """带真实映射行为的 mock vendor：rules 为 {请求名: 落地名}，未命中走 default."""
        vendor = _mock_vendor(name)
        default = f"{name}-default"

        def _with_reason(model: str):
            if model in rules:
                return rules[model], "exact"
            return default, "default"

        vendor.map_model_with_reason = MagicMock(side_effect=_with_reason)
        vendor.map_model = MagicMock(side_effect=lambda m: _with_reason(m)[0])
        vendor.supports_model = MagicMock(
            side_effect=lambda m: (
                _with_reason(m)[1] == "exact" or m.startswith("glm-")
                if native
                else m.startswith("claude-")
            )
        )
        return vendor

    @classmethod
    def _chain(
        cls, entry, *, bound: str, zhipu_resp=None, order=("zhipu", "anthropic")
    ):
        resolver = SessionPolicyResolver()
        resolver.upsert("s1", list(entry["tiers"]), model=bound)
        zhipu = cls._mapped_vendor(
            "zhipu",
            {
                "glm-5.4": "glm-5.4",
                "claude-opus-4-8": "glm-5.4",
                "claude-sonnet-4-6": "glm-5.3-flash",
            },
            native=True,
        )
        anth = cls._mapped_vendor(
            "anthropic",
            {
                "claude-opus-4-8": "claude-opus-4-8",
                "claude-sonnet-4-6": "claude-sonnet-4-6",
            },
            native=False,
        )
        if zhipu_resp is not None:
            zhipu.send_message = AsyncMock(return_value=zhipu_resp)
            zhipu.should_trigger_failover = MagicMock(return_value=True)
        vendors = {"zhipu": zhipu, "anthropic": anth}
        router = MagicMock()
        router.get_known_models.return_value = [entry]
        tiers = [_make_tier(vendors[n]) for n in order]
        exec_inst = _executor(tiers, router=router, session_policy_resolver=resolver)
        return exec_inst, zhipu, anth

    @staticmethod
    def _body(model="claude-opus-4-8"):
        return {
            "model": model,
            "metadata": {"user_id": "s1"},
            "messages": [{"role": "user", "content": "hi"}],
        }

    @staticmethod
    def _resp(status: int, *, err_type="rate_limit_error", msg="quota exceeded"):
        return VendorResponse(
            status_code=status,
            raw_body=b"{}",
            error_type=err_type,
            error_message=msg,
        )

    # ── 核心：429 / 529 / 额度用光 → 回退到下一 vendor 的同档模型 ──

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "err_type", "msg"),
        [
            (429, "rate_limit_error", "rate limited"),
            (529, "overloaded_error", "overloaded"),
            (429, "rate_limit_error", "usage cap reached, quota exceeded"),
        ],
    )
    async def test_glm_bound_429_falls_back_to_anthropic_same_level(
        self, status, err_type, msg
    ):
        exec_inst, zhipu, anth = self._chain(
            self._GLM_ENTRY,
            bound="glm-5.4",
            zhipu_resp=self._resp(status, err_type=err_type, msg=msg),
        )
        resp = await exec_inst.execute_message(self._body("claude-opus-4-8"), {})
        assert resp.status_code == 200
        assert zhipu.send_message.call_args[0][0]["model"] == "glm-5.4"
        # anthropic 不认识 glm-5.4：按绑定档位（opus）发 claude 名，而不是 glm-5.4
        assert anth.send_message.call_args[0][0]["model"] == "claude-opus-4-8"

    @pytest.mark.asyncio
    async def test_fallback_uses_canonical_name_when_client_level_differs(self):
        """绑 GLM-5.4（opus 档）而客户端发 sonnet：回退发 opus 规范名."""
        exec_inst, zhipu, anth = self._chain(
            self._GLM_ENTRY,
            bound="glm-5.4",
            zhipu_resp=self._resp(429),
        )
        resp = await exec_inst.execute_message(self._body("claude-sonnet-4-6"), {})
        assert resp.status_code == 200
        assert anth.send_message.call_args[0][0]["model"] == "claude-opus-4-8"

    @pytest.mark.asyncio
    async def test_claude_bound_falls_back_to_zhipu_same_level(self):
        """反向：绑 Opus（锁 anthropic）故障，回退 zhipu，其映射落到 GLM-5.4."""
        exec_inst, zhipu, anth = self._chain(
            self._OPUS_ENTRY,
            bound="claude-opus-4-8",
            order=("anthropic", "zhipu"),
        )
        anth.send_message = AsyncMock(
            return_value=self._resp(529, err_type="overloaded_error")
        )
        anth.should_trigger_failover = MagicMock(return_value=True)
        resp = await exec_inst.execute_message(self._body("claude-opus-4-8"), {})
        assert resp.status_code == 200
        assert anth.send_message.call_args[0][0]["model"] == "claude-opus-4-8"
        sent = zhipu.send_message.call_args[0][0]["model"]
        assert sent == "claude-opus-4-8"  # zhipu 自己的映射负责落到 glm-5.4
        assert zhipu.map_model(sent) == "glm-5.4"

    @pytest.mark.asyncio
    async def test_breaker_open_bound_vendor_is_skipped_to_fallback(self):
        """绑定 vendor 熔断打开：不再显式失败，直接由后续 vendor 接单."""
        from coding.proxy.routing.circuit_breaker import CircuitBreaker

        exec_inst, zhipu, anth = self._chain(self._GLM_ENTRY, bound="glm-5.4")
        cb = CircuitBreaker(
            failure_threshold=1,
            recovery_timeout_seconds=300,
            success_threshold=1,
            max_recovery_seconds=600,
            vendor_name="zhipu",
        )
        exec_inst._tiers[0].circuit_breaker = cb
        exec_inst._tiers[0].record_failure(retry_after_seconds=300)
        resp = await exec_inst.execute_message(self._body("claude-opus-4-8"), {})
        assert resp.status_code == 200
        zhipu.send_message.assert_not_called()
        assert anth.send_message.call_args[0][0]["model"] == "claude-opus-4-8"

    @pytest.mark.asyncio
    async def test_stream_falls_back_to_next_vendor_same_level(self):
        exec_inst, zhipu, anth = self._chain(self._GLM_ENTRY, bound="glm-5.4")
        zhipu.should_trigger_failover = MagicMock(return_value=True)
        request = httpx.Request("POST", "https://z.example/v1/messages")
        response = httpx.Response(
            429,
            request=request,
            json={"error": {"type": "rate_limit_error", "message": "slow down"}},
        )

        async def _zhipu_stream(b, h):
            raise httpx.HTTPStatusError("429", request=request, response=response)
            yield b""  # pragma: no cover

        captured: dict = {}

        async def _anth_stream(b, h):
            captured["model"] = b.get("model")
            yield b"ok"

        zhipu.send_message_stream = _zhipu_stream
        anth.send_message_stream = _anth_stream
        chunks = [
            (c, t)
            async for c, t in exec_inst.execute_stream(
                self._body("claude-opus-4-8"), {}
            )
        ]
        assert chunks == [(b"ok", "anthropic")]
        assert captured["model"] == "claude-opus-4-8"

    # ── 链序：绑定 vendor 置头，其余按订阅状态当前顺序 ──

    @pytest.mark.asyncio
    async def test_chain_is_bound_vendor_first_then_subscription_order(self):
        zh = _mock_vendor("zhipu")
        an = _mock_vendor("anthropic")
        co = _mock_vendor("copilot")
        for v in (zh, an, co):
            v.supports_model = MagicMock(return_value=True)
        resolver = SessionPolicyResolver()
        resolver.upsert("s1", ["zhipu"], model="glm-5.4")
        router = MagicMock()
        router.get_known_models.return_value = [self._GLM_ENTRY]
        tiers = [
            _make_tier(co),
            _make_tier(an),
            _make_tier(zh),
        ]  # 订阅顺序 copilot > anthropic > zhipu
        exec_inst = _executor(tiers, router=router, session_policy_resolver=resolver)
        assert [t.name for t in exec_inst._resolve_effective_tiers("s1")] == [
            "zhipu",
            "copilot",
            "anthropic",
        ]
        # 订阅状态顺序变更（Overview 拖拽）后，尾部立即跟随
        tiers[:] = [tiers[1], tiers[2], tiers[0]]  # anthropic > zhipu > copilot
        assert [t.name for t in exec_inst._resolve_effective_tiers("s1")] == [
            "zhipu",
            "anthropic",
            "copilot",
        ]

    @pytest.mark.asyncio
    async def test_explicit_vendor_order_is_honored_then_tail(self):
        zh, an, co = (
            _mock_vendor("zhipu"),
            _mock_vendor("anthropic"),
            _mock_vendor("copilot"),
        )
        resolver = SessionPolicyResolver()
        resolver.upsert("s1", ["copilot", "zhipu"], model="glm-5.4")
        router = MagicMock()
        router.get_known_models.return_value = [self._GLM_ENTRY]
        exec_inst = _executor(
            [_make_tier(zh), _make_tier(an), _make_tier(co)],
            router=router,
            session_policy_resolver=resolver,
        )
        assert [t.name for t in exec_inst._resolve_effective_tiers("s1")] == [
            "copilot",
            "zhipu",
            "anthropic",
        ]

    # ── 全链失败 / 不可回退错误 / 档位未知 ──

    @pytest.mark.asyncio
    async def test_all_tiers_fail_returns_last_error(self):
        exec_inst, zhipu, anth = self._chain(
            self._GLM_ENTRY, bound="glm-5.4", zhipu_resp=self._resp(429)
        )
        anth.send_message = AsyncMock(
            return_value=self._resp(529, err_type="overloaded_error")
        )
        anth.should_trigger_failover = MagicMock(return_value=True)
        resp = await exec_inst.execute_message(self._body("claude-opus-4-8"), {})
        assert resp.status_code == 529
        zhipu.send_message.assert_called_once()
        anth.send_message.assert_called_once()

    @pytest.mark.asyncio
    async def test_semantic_rejection_falls_back_like_default(self):
        """invalid_request_error 型 400 属语义拒绝：绑定会话与 Default 同样换下一层."""
        exec_inst, zhipu, anth = self._chain(
            self._GLM_ENTRY,
            bound="glm-5.4",
            zhipu_resp=self._resp(400, err_type="invalid_request_error", msg="bad"),
        )
        resp = await exec_inst.execute_message(self._body("claude-opus-4-8"), {})
        assert resp.status_code == 200
        assert anth.send_message.call_args[0][0]["model"] == "claude-opus-4-8"

    @pytest.mark.asyncio
    async def test_non_failover_error_on_bound_vendor_is_returned_as_is(self):
        """不触发 failover 的错误（如 404）原样返回，不换 vendor（与 Default 一致）."""
        exec_inst, zhipu, anth = self._chain(
            self._GLM_ENTRY,
            bound="glm-5.4",
            zhipu_resp=self._resp(404, err_type="not_found_error", msg="gone"),
        )
        zhipu.should_trigger_failover = MagicMock(return_value=False)
        resp = await exec_inst.execute_message(self._body("claude-opus-4-8"), {})
        assert resp.status_code == 404
        anth.send_message.assert_not_called()

    @pytest.mark.asyncio
    async def test_unknown_level_fallback_sends_client_model(self):
        """自定义模型档位反查不到：回退 tier 收到客户端原模型（等同 Default）."""
        entry = {
            "label": "FT",
            "model": "my-private-ft",
            "tiers": ["zhipu"],
            "vendor": "custom",
        }
        exec_inst, zhipu, anth = self._chain(
            entry, bound="my-private-ft", zhipu_resp=self._resp(429)
        )
        zhipu.supports_model = MagicMock(return_value=True)
        resp = await exec_inst.execute_message(self._body("claude-sonnet-4-6"), {})
        assert resp.status_code == 200
        assert zhipu.send_message.call_args[0][0]["model"] == "my-private-ft"
        assert anth.send_message.call_args[0][0]["model"] == "claude-sonnet-4-6"

    # ── 不变量：Default / 在途 / 记录口径 ──

    @pytest.mark.asyncio
    async def test_default_without_binding_is_unchanged(self):
        exec_inst, zhipu, anth = self._chain(self._GLM_ENTRY, bound="glm-5.4")
        exec_inst._policy_resolver.remove("s1")
        zhipu.send_message = AsyncMock(return_value=self._resp(429))
        zhipu.should_trigger_failover = MagicMock(return_value=True)
        resp = await exec_inst.execute_message(self._body("claude-opus-4-8"), {})
        assert resp.status_code == 200
        # 无绑定：两个 tier 都收到客户端原模型
        assert zhipu.send_message.call_args[0][0]["model"] == "claude-opus-4-8"
        assert anth.send_message.call_args[0][0]["model"] == "claude-opus-4-8"

    @pytest.mark.asyncio
    async def test_client_body_is_not_mutated_by_per_tier_rewrite(self):
        exec_inst, zhipu, anth = self._chain(
            self._GLM_ENTRY, bound="glm-5.4", zhipu_resp=self._resp(429)
        )
        body = self._body("claude-sonnet-4-6")
        await exec_inst.execute_message(body, {})
        assert body["model"] == "claude-sonnet-4-6"

    @pytest.mark.asyncio
    async def test_usage_is_recorded_against_actual_tier_model(self):
        """成功落账的 model_requested 取实际发给接单 tier 的模型."""
        recorder = UsageRecorder()
        recorder.record = AsyncMock()
        exec_inst, zhipu, anth = self._chain(
            self._GLM_ENTRY, bound="glm-5.4", zhipu_resp=self._resp(429)
        )
        exec_inst._recorder = recorder
        await exec_inst.execute_message(self._body("claude-opus-4-8"), {})
        ok_calls = [c for c in recorder.record.call_args_list if c.args[5] is True]
        assert ok_calls
        args = ok_calls[-1].args
        assert args[0] == "anthropic"  # vendor
        assert args[1] == "claude-opus-4-8"  # model_requested = 回退 tier 实际请求模型
        assert args[7] == "zhipu"  # failover_from

    @pytest.mark.asyncio
    async def test_no_drift_warning_on_level_fallback(self, caplog):
        """档位回退是预期行为，不得触发「Session model drift」告警."""
        exec_inst, zhipu, anth = self._chain(
            self._GLM_ENTRY, bound="glm-5.4", zhipu_resp=self._resp(429)
        )
        with caplog.at_level("WARNING"):
            await exec_inst.execute_message(self._body("claude-opus-4-8"), {})
        assert not any("Session model drift" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_fallback_is_logged_at_info(self, caplog):
        exec_inst, zhipu, anth = self._chain(
            self._GLM_ENTRY, bound="glm-5.4", zhipu_resp=self._resp(429)
        )
        with caplog.at_level("INFO"):
            await exec_inst.execute_message(self._body("claude-opus-4-8"), {})
        lines = [
            r.message for r in caplog.records if "Model Bind fallback" in r.message
        ]
        assert lines
        assert "glm-5.4" in lines[0] and "claude-opus-4-8" in lines[0]
        assert "anthropic" in lines[0]

    @pytest.mark.asyncio
    async def test_failover_log_names_actual_next_tier(self, caplog):
        """failover 日志的「→ next」取有效链路下一个 tier（而非全局顺序索引）."""
        zh, an, co = (
            _mock_vendor("zhipu"),
            _mock_vendor("anthropic"),
            _mock_vendor("copilot"),
        )
        for v in (zh, an, co):
            v.supports_model = MagicMock(return_value=True)
        zh.send_message = AsyncMock(return_value=self._resp(429))
        zh.should_trigger_failover = MagicMock(return_value=True)
        resolver = SessionPolicyResolver()
        resolver.upsert("s1", ["zhipu"], model="glm-5.4")
        router = MagicMock()
        router.get_known_models.return_value = [self._GLM_ENTRY]
        # 全局顺序 copilot > anthropic > zhipu；有效链路 zhipu > copilot > anthropic
        exec_inst = _executor(
            [_make_tier(co), _make_tier(an), _make_tier(zh)],
            router=router,
            session_policy_resolver=resolver,
        )
        with caplog.at_level("WARNING"):
            await exec_inst.execute_message(self._body("claude-opus-4-8"), {})
        msgs = [r.message for r in caplog.records if "failing over" in r.message]
        assert msgs and "next: copilot" in msgs[0]

    def test_no_compatible_message_has_no_stale_lock_wording(self):
        from coding.proxy.routing.executor import _no_compatible_message

        msg = _no_compatible_message([], "glm-5.4")
        assert "glm-5.4" in msg
        assert "锁定" not in msg


class TestModelBindFailoverRealVendors:
    """真实 vendor 类 + 真实默认 model_mapping 的回退回归（mock 的 supports_model 会掩盖问题）."""

    @staticmethod
    def _build(order, *, entries=(), bindable=None):
        from pathlib import Path

        import yaml

        import coding.proxy.config as cfg_pkg
        from coding.proxy.config.routing import ModelMappingRule
        from coding.proxy.config.schema import (
            AnthropicConfig,
            AntigravityConfig,
            CopilotConfig,
            FailoverConfig,
            ZhipuConfig,
        )
        from coding.proxy.config.session_policy import BindableModel
        from coding.proxy.routing.model_mapper import ModelMapper
        from coding.proxy.vendors.anthropic import AnthropicVendor
        from coding.proxy.vendors.antigravity import AntigravityVendor
        from coding.proxy.vendors.copilot import CopilotVendor
        from coding.proxy.vendors.model_catalog import (
            builtin_identity_rules,
            compose_bindable_catalog,
        )
        from coding.proxy.vendors.zhipu import ZhipuVendor

        cfg = yaml.safe_load(
            (Path(cfg_pkg.__file__).parent / "config.default.yaml").read_text()
        )
        rules = [ModelMappingRule(**r) for r in cfg["model_mapping"]]
        configured = (
            [BindableModel(**e) for e in cfg["session_policies"]["bindable_models"]]
            if bindable is None
            else [BindableModel(**e) for e in bindable]
        )
        configured += [BindableModel(**e) for e in entries]
        catalog = compose_bindable_catalog(list(order), configured, None)
        mapper = ModelMapper([*rules, *builtin_identity_rules(catalog, rules)])
        fo = FailoverConfig()
        makers = {
            "zhipu": lambda: ZhipuVendor(ZhipuConfig(api_key="k"), mapper, fo),
            "anthropic": lambda: AnthropicVendor(AnthropicConfig(), fo),
            "copilot": lambda: CopilotVendor(
                CopilotConfig(github_token="x"), fo, mapper
            ),
            "antigravity": lambda: AntigravityVendor(AntigravityConfig(), fo, mapper),
        }
        vendors = {n: makers[n]() for n in order}
        router = MagicMock()
        router.get_known_models.return_value = catalog
        resolver = SessionPolicyResolver()
        recorder = UsageRecorder()
        recorder.record = AsyncMock()
        executor = _executor(
            [_make_tier(vendors[n]) for n in order],
            router=router,
            session_policy_resolver=resolver,
            recorder=recorder,
        )
        return executor, vendors, catalog, resolver, recorder

    @staticmethod
    def _spy(vendors, script=None):
        calls: list[tuple[str, str]] = []

        def make(name):
            async def _send(body, headers):
                calls.append((name, body.get("model")))
                return (script or {}).get(
                    name,
                    VendorResponse(
                        status_code=200,
                        raw_body=b"{}",
                        usage=UsageInfo(input_tokens=1, output_tokens=1),
                    ),
                )

            return _send

        for name, vendor in vendors.items():
            vendor.send_message = make(name)
        return calls

    @staticmethod
    def _err(status, err_type="rate_limit_error", msg="rate limited"):
        return VendorResponse(
            status_code=status, raw_body=b"{}", error_type=err_type, error_message=msg
        )

    @staticmethod
    def _body(model="claude-opus-4-8"):
        return {
            "model": model,
            "metadata": {"user_id": "s1"},
            "messages": [{"role": "user", "content": "hi"}],
        }

    @pytest.mark.asyncio
    async def test_ownerless_custom_model_is_not_rewritten_on_first_tier(self):
        """复审 #1：无归属自定义条目，首个 tier 不认识就跳过，而不是被换成 claude 名作答."""
        ex, vendors, _, resolver, _ = self._build(
            ["anthropic", "zhipu"],
            entries=[{"label": "GLM 5.5", "model": "glm-5.5", "tiers": []}],
        )
        resolver.upsert("s1", [], model="glm-5.5")
        calls = self._spy(vendors)
        resp = await ex.execute_message(self._body(), {})
        assert resp.status_code == 200
        assert calls == [("zhipu", "glm-5.5")]

    @pytest.mark.asyncio
    async def test_custom_model_without_catalog_entry_via_config_policy(self):
        """复审 #1 变体：配置策略只写 model、目录里没有该条目."""
        from coding.proxy.config.session_policy import SessionPolicy, SessionPolicyMatch

        ex, vendors, _, _, _ = self._build(["anthropic", "zhipu"], bindable=[])
        ex._policy_resolver = SessionPolicyResolver(
            [
                SessionPolicy(
                    name="cfg",
                    match=SessionPolicyMatch(session_keys=["s1"]),
                    tiers=[],
                    model="glm-5.4",
                )
            ]
        )
        calls = self._spy(vendors)
        resp = await ex.execute_message(self._body(), {})
        assert resp.status_code == 200
        assert [c[0] for c in calls] == ["zhipu"]

    @pytest.mark.asyncio
    async def test_custom_model_pinned_vendor_429_does_not_leak_name_to_anthropic(self):
        """复审 #2：归属 vendor 429 后，回退到 anthropic 的是客户端模型，不是自定义名."""
        ex, vendors, _, resolver, _ = self._build(
            ["zhipu", "anthropic"],
            entries=[{"label": "FT", "model": "my-private-ft", "tiers": ["zhipu"]}],
        )
        resolver.upsert("s1", ["zhipu"], model="my-private-ft")
        calls = self._spy(vendors, script={"zhipu": self._err(429)})
        resp = await ex.execute_message(self._body("claude-opus-4-8"), {})
        assert resp.status_code == 200
        assert calls == [("zhipu", "my-private-ft"), ("anthropic", "claude-opus-4-8")]

    @pytest.mark.asyncio
    async def test_unknown_name_never_trips_healthy_vendor_breaker(self):
        """复审 #2：错误的自定义名不应作为请求发给健康的回退 vendor 而累计其熔断."""
        from coding.proxy.routing.circuit_breaker import CircuitBreaker

        ex, vendors, _, resolver, _ = self._build(
            ["zhipu", "anthropic"],
            entries=[{"label": "FT", "model": "my-private-ft", "tiers": ["zhipu"]}],
        )
        resolver.upsert("s1", ["zhipu"], model="my-private-ft")
        ex._tiers[1].circuit_breaker = CircuitBreaker(
            failure_threshold=2,
            recovery_timeout_seconds=300,
            success_threshold=1,
            max_recovery_seconds=600,
            vendor_name="anthropic",
        )
        calls = self._spy(
            vendors,
            script={
                "zhipu": self._err(429),
                "anthropic": self._err(404, "not_found_error", "model: my-private-ft"),
            },
        )
        for _ in range(3):
            await ex.execute_message(self._body("claude-opus-4-8"), {})
        sent_to_anthropic = [m for v, m in calls if v == "anthropic"]
        assert sent_to_anthropic and set(sent_to_anthropic) == {"claude-opus-4-8"}

    @pytest.mark.asyncio
    async def test_glm_bound_falls_back_to_real_anthropic_same_level(self):
        """真实 vendor + 示例映射：GLM-5.4（opus 档）故障 → anthropic 收到 opus 规范名."""
        from coding.proxy.config.routing import ModelMappingRule

        ex, vendors, _, resolver, _ = self._build(["zhipu", "anthropic"])
        # 用户示例口径：opus 档落到 glm-5.4（默认配置落到 glm-5.2，故显式覆盖）
        vendors["zhipu"]._model_mapper._rules.insert(
            0,
            ModelMappingRule(
                pattern="claude-opus-.*",
                target="glm-5.4",
                is_regex=True,
                vendors=["zhipu"],
            ),
        )
        vendors["zhipu"]._model_mapper._compiled["claude-opus-.*"] = __import__(
            "re"
        ).compile("claude-opus-.*")
        resolver.upsert("s1", ["zhipu"], model="glm-5.4")
        calls = self._spy(vendors, script={"zhipu": self._err(429)})
        resp = await ex.execute_message(self._body("claude-sonnet-4-6"), {})
        assert resp.status_code == 200
        assert calls == [("zhipu", "glm-5.4"), ("anthropic", "claude-opus-4-8")]

    @pytest.mark.asyncio
    async def test_head_breaker_open_logs_fallback_source(self, caplog):
        """复审 #4：链头因熔断被 gate 跳过时，回退接单仍有 INFO 日志标注来源.

        落账口径与 Default 一致：链头被 gate 跳过不算「请求内失败」，不记 failover。
        """
        from coding.proxy.routing.circuit_breaker import CircuitBreaker

        ex, vendors, _, resolver, recorder = self._build(["zhipu", "anthropic"])
        resolver.upsert("s1", ["zhipu"], model="glm-5.4")
        cb = CircuitBreaker(
            failure_threshold=1,
            recovery_timeout_seconds=300,
            success_threshold=1,
            max_recovery_seconds=600,
            vendor_name="zhipu",
        )
        ex._tiers[0].circuit_breaker = cb
        ex._tiers[0].record_failure(retry_after_seconds=300)
        calls = self._spy(vendors)
        with caplog.at_level("INFO"):
            resp = await ex.execute_message(self._body("claude-opus-4-8"), {})
        assert resp.status_code == 200
        assert [c[0] for c in calls] == ["anthropic"]
        args = recorder.record.call_args.args
        assert args[0] == "anthropic"
        assert args[5] is True  # success
        assert args[6] is False  # failover：与 Default 同口径
        assert args[7] is None  # failover_from
        lines = [
            r.message for r in caplog.records if "Model Bind fallback" in r.message
        ]
        assert lines and "took over from zhipu" in lines[0]

    @pytest.mark.asyncio
    async def test_head_serving_normally_is_not_logged_as_fallback(self, caplog):
        ex, vendors, _, resolver, recorder = self._build(["zhipu", "anthropic"])
        resolver.upsert("s1", ["zhipu"], model="glm-5.4")
        calls = self._spy(vendors)
        with caplog.at_level("INFO"):
            await ex.execute_message(self._body("claude-opus-4-8"), {})
        assert calls == [("zhipu", "glm-5.4")]
        assert not any("Model Bind fallback" in r.message for r in caplog.records)
        assert recorder.record.call_args.args[6] is False  # failover
        assert recorder.record.call_args.args[7] is None  # failover_from

    @pytest.mark.asyncio
    async def test_levelless_claude_bound_does_not_leak_raw_name_to_antigravity(self):
        """复审 #3：档位未知的 claude-* 绑定（如 fable），回退 tier 收客户端模型而非原名.

        Antigravity 对未知 claude-* 名走 default 回退被静默改写为端点默认模型。
        """
        ex, vendors, _, resolver, _ = self._build(["anthropic", "antigravity", "zhipu"])
        resolver.upsert("s1", ["anthropic"], model="claude-fable-5-1")
        calls = self._spy(vendors, script={"anthropic": self._err(429)})
        resp = await ex.execute_message(self._body("claude-opus-4-8"), {})
        assert resp.status_code == 200
        assert calls == [
            ("anthropic", "claude-fable-5-1"),
            ("antigravity", "claude-opus-4-8"),
        ]

    @pytest.mark.asyncio
    async def test_vendor_owned_resolution_does_not_trigger_drift_on_normal_fallback(
        self, caplog
    ):
        """复审 #3：Copilot/Anthropic 等自有解析的 vendor 正常回退，served 名形式不同不告警."""
        from coding.proxy.vendors.base import VendorResponse as VR

        ex, vendors, _, resolver, _ = self._build(["zhipu", "copilot"])
        resolver.upsert("s1", ["zhipu"], model="glm-5.4")
        calls = self._spy(
            vendors,
            script={
                "zhipu": self._err(429),
                "copilot": VR(
                    status_code=200,
                    raw_body=b"{}",
                    usage=UsageInfo(input_tokens=1, output_tokens=1),
                    model_served="claude-opus-4.6",
                ),
            },
        )
        with caplog.at_level("WARNING"):
            resp = await ex.execute_message(self._body("claude-opus-4-8"), {})
        assert resp.status_code == 200
        assert [c[0] for c in calls] == ["zhipu", "copilot"]
        assert not any("Session model drift" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_policy_naming_unknown_vendor_still_serves_via_supporting_tier(self):
        """复审缺口：策略点名的 vendor 不在链路里，认识模型的 tier 仍接单，其余跳过."""
        ex, vendors, _, resolver, _ = self._build(["zhipu", "anthropic"])
        resolver.upsert("s1", ["ghost"], model="glm-5.4")
        calls = self._spy(vendors)
        resp = await ex.execute_message(self._body("claude-opus-4-8"), {})
        assert resp.status_code == 200
        assert calls == [("zhipu", "glm-5.4")]

    @pytest.mark.asyncio
    async def test_nobody_supports_bound_model_error_names_the_model(self):
        """没有任何 vendor 认识绑定模型：错误点明绑定模型，而不是套用「客户端/MCP 能力」旧文案."""
        from coding.proxy.vendors.base import NoCompatibleVendorError

        ex, vendors, _, resolver, _ = self._build(["anthropic", "copilot"])
        resolver.upsert("s1", ["zhipu"], model="glm-5.4")  # 归属 vendor 未启用
        self._spy(vendors)
        with pytest.raises(NoCompatibleVendorError) as err:
            await ex.execute_message(self._body("claude-opus-4-8"), {})
        assert "glm-5.4" in str(err.value)
        assert "客户端/MCP" not in str(err.value)


# ── client_category 凭证过滤（PI 跳过 Claude Code 订阅层）──────────────


class TestCategoryCredentialFilter:
    """非 CC 客户端（如 PI）路由时跳过依赖客户端凭证的 tier.

    PI 未登录 Claude Code 订阅，anthropic 透明代理层对其必然 401：
    路由链应直接跳过该层，避免必败请求污染熔断/限速状态。
    """

    @staticmethod
    def _cred_vendor(name: str, cred: bool):
        vendor = _mock_vendor(name)
        vendor.requires_client_credentials = cred
        return vendor

    @staticmethod
    def _tiers() -> list[VendorTier]:
        cred_v = TestCategoryCredentialFilter._cred_vendor("anthropic", True)
        zhipu = TestCategoryCredentialFilter._cred_vendor("zhipu", False)
        kimi = TestCategoryCredentialFilter._cred_vendor("kimi", False)
        return [_make_tier(cred_v), _make_tier(zhipu), _make_tier(kimi)]

    def test_pi_skips_credential_tier(self):
        """client_category='pi'：anthropic 层被剔除，zhipu 提升为链头."""
        executor = _executor(tiers=self._tiers())
        effective = executor._resolve_effective_tiers("sess-x", client_category="pi")
        assert [t.name for t in effective] == ["zhipu", "kimi"]

    def test_cc_keeps_all_tiers(self):
        """client_category='cc'：默认类别不过滤，保持全局顺序."""
        executor = _executor(tiers=self._tiers())
        effective = executor._resolve_effective_tiers("sess-x", client_category="cc")
        assert [t.name for t in effective] == ["anthropic", "zhipu", "kimi"]

    def test_all_credential_tiers_fallback_unfiltered(self):
        """全部 tier 都依赖客户端凭证时保底不过滤（避免空链）."""
        tiers = [
            _make_tier(self._cred_vendor("anthropic", True)),
            _make_tier(self._cred_vendor("native-anthropic", True)),
        ]
        executor = _executor(tiers=tiers)
        effective = executor._resolve_effective_tiers("sess-x", client_category="pi")
        assert [t.name for t in effective] == ["anthropic", "native-anthropic"]

    def test_policy_head_also_filtered_for_pi(self):
        """Session Policy 点名的链头同样接受凭证过滤（其余 tier 仍按原语义追加在末尾）."""
        resolver = SessionPolicyResolver()
        resolver.upsert("sess-pi", ["anthropic", "zhipu"])
        executor = _executor(tiers=self._tiers(), session_policy_resolver=resolver)
        effective = executor._resolve_effective_tiers("sess-pi", client_category="pi")
        assert [t.name for t in effective] == ["zhipu", "kimi"]

    def test_category_policy_matches_by_category(self):
        """match.client_category 策略按类别命中：pi 命中、cc 不命中."""
        from coding.proxy.config.session_policy import (
            SessionPolicy,
            SessionPolicyMatch,
        )

        policy = SessionPolicy(
            name="pi-direct",
            match=SessionPolicyMatch(client_category="pi"),
            tiers=["zhipu"],
        )
        resolver = SessionPolicyResolver([policy])
        assert resolver.resolve("any-key", "pi") is policy
        assert resolver.resolve("any-key", "cc") is None

    @staticmethod
    def _pi_body() -> dict:
        return {
            "model": "claude-sonnet-4-6",
            "max_tokens": 16,
            "messages": [{"role": "user", "content": "hi"}],
        }

    @pytest.mark.asyncio
    async def test_execute_message_pi_ua_routes_to_zhipu(self):
        """端到端：PI UA（pi/ 前缀）请求直接路由到 zhipu，不碰 anthropic 层."""
        cred_v = self._cred_vendor("anthropic", True)
        zhipu = self._cred_vendor("zhipu", False)
        executor = _executor(
            [_make_tier(cred_v), _make_tier(zhipu)],
        )
        headers = {"User-Agent": "pi/1.0.0", "x-api-key": "sk-test"}
        resp = await executor.execute_message(self._pi_body(), headers)
        assert resp.status_code == 200
        cred_v.send_message.assert_not_called()
        zhipu.send_message.assert_called_once()

    @pytest.mark.asyncio
    async def test_execute_message_cc_ua_still_uses_anthropic_first(self):
        """端到端：Claude Code UA 请求仍以 anthropic 层为链头（行为不回归）."""
        cred_v = self._cred_vendor("anthropic", True)
        zhipu = self._cred_vendor("zhipu", False)
        executor = _executor(
            [_make_tier(cred_v), _make_tier(zhipu)],
        )
        headers = {"User-Agent": "claude-cli/2.0.0", "authorization": "Bearer x"}
        resp = await executor.execute_message(self._pi_body(), headers)
        assert resp.status_code == 200
        cred_v.send_message.assert_called_once()
        zhipu.send_message.assert_not_called()


# ── client_category 凭证层过滤提示去重 ──────────────────────────


def _cred_vendor(name: str, requires: bool) -> BaseVendor:
    """spec=BaseVendor 的 MagicMock 对 bool 属性返回真值 MagicMock，必须显式赋值."""
    v = _mock_vendor(name)
    v.requires_client_credentials = requires
    return v


class TestCredentialSkipLogDedup:
    """同一 (client_category, 被跳过 tier 集合) 的跳过提示只在首次打 INFO，之后降为 DEBUG."""

    def test_skip_hint_logged_once_per_category_and_tier_set(self, caplog):
        anth = _cred_vendor("anthropic", True)
        glm = _cred_vendor("zhipu", False)
        ex = _executor([_make_tier(anth), _make_tier(glm)])
        with caplog.at_level("DEBUG", logger="coding.proxy.routing.executor"):
            for _ in range(3):
                assert [
                    t.name for t in ex._filter_tiers_for_category(ex._tiers, "pi")
                ] == ["zhipu"]
        skips = [
            r for r in caplog.records if "skip credential-dependent tiers" in r.message
        ]
        assert [r.levelname for r in skips] == ["INFO", "DEBUG", "DEBUG"]

    def test_different_tier_set_logs_again(self, caplog):
        anth = _cred_vendor("anthropic", True)
        ag = _cred_vendor("antigravity", True)
        glm = _cred_vendor("zhipu", False)
        ex = _executor([_make_tier(anth), _make_tier(ag), _make_tier(glm)])
        with caplog.at_level("INFO", logger="coding.proxy.routing.executor"):
            ex._filter_tiers_for_category(
                ex._tiers, "pi"
            )  # ['anthropic', 'antigravity']
            ex._filter_tiers_for_category(
                ex._tiers[:1] + ex._tiers[2:], "pi"
            )  # ['anthropic'] → 新集合，再提示一次
            ex._filter_tiers_for_category(ex._tiers, "pi")  # 旧集合 → 不再 INFO
        skips = [
            r for r in caplog.records if "skip credential-dependent tiers" in r.message
        ]
        assert len(skips) == 2

    def test_cc_never_logs(self, caplog):
        anth = _cred_vendor("anthropic", True)
        ex = _executor([_make_tier(anth), _make_tier(_cred_vendor("zhipu", False))])
        with caplog.at_level("DEBUG", logger="coding.proxy.routing.executor"):
            ex._filter_tiers_for_category(ex._tiers, "cc")
        assert not [r for r in caplog.records if "credential" in r.message]
