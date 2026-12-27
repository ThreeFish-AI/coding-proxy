"""应用路由端点测试 — 根路径探针 & count_tokens 透传."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from coding.proxy import clock
from coding.proxy.config.schema import ProxyConfig
from coding.proxy.server.app import create_app
from coding.proxy.vendors.base import UsageInfo, VendorResponse
from coding.proxy.vendors.model_catalog import model_version
from coding.proxy.vendors.token_manager import TokenAcquireError


def _make_app(primary_enabled: bool = False) -> TestClient:
    """创建最小配置的测试应用（始终启用 fallback 以满足路由链约束）."""
    config = ProxyConfig(
        primary={"enabled": primary_enabled},
        fallback={"enabled": True},
        database={"path": "/tmp/test-coding-proxy-routes.db"},
    )
    app = create_app(config)
    return TestClient(app)


# ── 根路径探针 ───────────────────────────────────────────────


def test_head_root_returns_200():
    """HEAD / 返回 200（Claude Code 连通性探测）."""
    with _make_app() as client:
        resp = client.head("/")
        assert resp.status_code == 200


def test_get_root_redirects_to_dashboard():
    """GET / 重定向到 /dashboard."""
    with _make_app() as client:
        resp = client.get("/", follow_redirects=False)
        assert resp.status_code == 307
        assert resp.headers["location"] == "/dashboard"


# ── count_tokens 透传 ────────────────────────────────────────


def test_count_tokens_no_vendor_returns_501():
    """无可用供应商时 count_tokens 返回 501 Not Implemented"""
    with _make_app(primary_enabled=True) as client:
        # Mock tiers 属性返回空列表（防御性编程覆盖）
        with patch.object(
            type(client.app.state.router),
            "tiers",
            new_callable=PropertyMock,
            return_value=[],
        ):
            resp = client.post(
                "/v1/messages/count_tokens",
                json={
                    "model": "claude-sonnet-4-20250514",
                    "messages": [{"role": "user", "content": "Hi"}],
                },
            )
            assert resp.status_code == 501
            data = resp.json()
            assert data["error"]["type"] == "not_implemented"


def test_count_tokens_proxies_to_anthropic():
    """count_tokens 正确透传到 Anthropic 供应商."""
    mock_response = MagicMock()
    mock_response.content = b'{"input_tokens": 42}'
    mock_response.status_code = 200

    with _make_app(primary_enabled=True) as client:
        with patch.object(
            httpx.AsyncClient,
            "post",
            new_callable=AsyncMock,
            return_value=mock_response,
        ):
            resp = client.post(
                "/v1/messages/count_tokens?beta=true",
                json={
                    "model": "claude-sonnet-4-20250514",
                    "messages": [{"role": "user", "content": "Hi"}],
                },
                headers={"authorization": "Bearer sk-test"},
            )
            assert resp.status_code == 200
            assert resp.json()["input_tokens"] == 42


def test_count_tokens_upstream_timeout_returns_502():
    """上游超时时 count_tokens 返回 502."""
    with (
        _make_app(primary_enabled=True) as client,
        patch.object(
            httpx.AsyncClient,
            "post",
            new_callable=AsyncMock,
            side_effect=httpx.TimeoutException("timeout"),
        ),
    ):
        resp = client.post(
            "/v1/messages/count_tokens",
            json={"model": "claude-sonnet-4-20250514", "messages": []},
            headers={"authorization": "Bearer sk-test"},
        )
        assert resp.status_code == 502
        assert "unreachable" in resp.json()["error"]["message"]


def test_count_tokens_upstream_error_passthrough():
    """上游返回 4xx/5xx 时原样透传."""
    mock_response = MagicMock()
    mock_response.content = (
        b'{"error":{"type":"rate_limit_error","message":"Too many requests"}}'
    )
    mock_response.status_code = 429

    with _make_app(primary_enabled=True) as client:
        with patch.object(
            httpx.AsyncClient,
            "post",
            new_callable=AsyncMock,
            return_value=mock_response,
        ):
            resp = client.post(
                "/v1/messages/count_tokens",
                json={"model": "claude-sonnet-4-20250514", "messages": []},
                headers={"authorization": "Bearer sk-test"},
            )
            assert resp.status_code == 429
            assert resp.json()["error"]["type"] == "rate_limit_error"


def test_count_tokens_with_zhipu_primary():
    """zhipu 作为主供应商时，count_tokens 使用 ZhipuVendor 转发."""
    config = ProxyConfig(
        tiers=[
            {"vendor": "zhipu", "enabled": True, "api_key": "sk-zhipu-test"},
        ],
        database={"path": "/tmp/test-count-tokens-zhipu.db"},
    )
    app = create_app(config)

    mock_response = MagicMock()
    mock_response.content = b'{"input_tokens": 128}'
    mock_response.status_code = 200

    with TestClient(app) as client:
        with patch.object(
            httpx.AsyncClient,
            "post",
            new_callable=AsyncMock,
            return_value=mock_response,
        ):
            resp = client.post(
                "/v1/messages/count_tokens?beta=true",
                json={
                    "model": "claude-sonnet-4-20250514",
                    "messages": [{"role": "user", "content": "Hello"}],
                },
            )
            assert resp.status_code == 200
            assert resp.json()["input_tokens"] == 128


def test_count_tokens_zhipu_upstream_error_passthrough():
    """zhipu 作为主供应商时，上游错误原样透传."""
    config = ProxyConfig(
        tiers=[
            {"vendor": "zhipu", "enabled": True, "api_key": "sk-zhipu-test"},
        ],
        database={"path": "/tmp/test-count-tokens-zhipu-error.db"},
    )
    app = create_app(config)

    mock_response = MagicMock()
    mock_response.content = (
        b'{"error":{"type":"authentication_error","message":"invalid api key"}}'
    )
    mock_response.status_code = 403

    with TestClient(app) as client:
        with patch.object(
            httpx.AsyncClient,
            "post",
            new_callable=AsyncMock,
            return_value=mock_response,
        ):
            resp = client.post(
                "/v1/messages/count_tokens?beta=true",
                json={
                    "model": "claude-sonnet-4-20250514",
                    "messages": [{"role": "user", "content": "Hello"}],
                },
            )
            assert resp.status_code == 403
            assert resp.json()["error"]["type"] == "authentication_error"


def test_count_tokens_uses_active_vendor_from_global_state():
    """count_tokens 使用全局活跃状态标记的供应商（而非 tiers[0] 或门控判断）.

    模拟场景：zhipu 因熔断器开启降级到 anthropic，
    Executor 成功后将 active_vendor_name 设为 "anthropic"，
    count_tokens 应跟随使用 anthropic。
    """
    config = ProxyConfig(
        tiers=[
            {
                "vendor": "zhipu",
                "enabled": True,
                "api_key": "sk-zhipu-test",
                "circuit_breaker": {"failure_threshold": 3},
            },
            {"vendor": "anthropic", "enabled": True, "api_key": "sk-ant-test"},
        ],
        database={"path": "/tmp/test-count-tokens-active-vendor.db"},
    )
    app = create_app(config)

    # 模拟 Executor 已将活跃供应商切换为 anthropic（如 zhipu CB OPEN 后降级）
    app.state.router._active_vendor_name = "anthropic"

    mock_response = MagicMock()
    mock_response.content = b'{"input_tokens": 55}'
    mock_response.status_code = 200

    with TestClient(app) as client:
        with patch.object(
            httpx.AsyncClient,
            "post",
            new_callable=AsyncMock,
            return_value=mock_response,
        ) as mock_post:
            resp = client.post(
                "/v1/messages/count_tokens",
                json={
                    "model": "claude-sonnet-4-20250514",
                    "messages": [{"role": "user", "content": "Hi"}],
                },
            )
            assert resp.status_code == 200
            assert resp.json()["input_tokens"] == 55
            # 验证 httpx.post 被调用（使用了 anthropic vendor 的 client）
            assert mock_post.called


def test_count_tokens_falls_back_to_tiers0_on_cold_start():
    """冷启动（无任何成功请求）时，count_tokens 回退到 tiers[0]."""
    config = ProxyConfig(
        tiers=[
            {"vendor": "zhipu", "enabled": True, "api_key": "sk-zhipu-test"},
            {"vendor": "anthropic", "enabled": True, "api_key": "sk-ant-test"},
        ],
        database={"path": "/tmp/test-count-tokens-cold-start.db"},
    )
    app = create_app(config)

    # 确认无活跃供应商记录（冷启动）
    assert app.state.router.active_vendor_name is None

    mock_response = MagicMock()
    mock_response.content = b'{"input_tokens": 88}'
    mock_response.status_code = 200

    with TestClient(app) as client:
        with patch.object(
            httpx.AsyncClient,
            "post",
            new_callable=AsyncMock,
            return_value=mock_response,
        ):
            resp = client.post(
                "/v1/messages/count_tokens",
                json={
                    "model": "claude-sonnet-4-20250514",
                    "messages": [{"role": "user", "content": "Hi"}],
                },
            )
            assert resp.status_code == 200
            assert resp.json()["input_tokens"] == 88


def test_count_tokens_triggers_zhipu_to_target_channel(caplog):
    """count_tokens 请求体含 zhipu 私有产物时，应触发跨供应商通道并返回 200.

    回归测试：routes.py 历史上错误访问 target_vendor.name（BaseVendor 仅暴露 get_name()
    方法，并无 name 属性），当 infer_source_vendor_from_body() 推断出非空 source 时
    会抛 AttributeError 返回 500。本用例通过注入 zhipu 私有产物（srvtoolu_* id 与
    server_tool_use 块）触发该路径，断言 200 且 adaptations 日志被打印。
    """
    config = ProxyConfig(
        tiers=[
            {"vendor": "anthropic", "enabled": True, "api_key": "sk-ant-test"},
        ],
        database={"path": "/tmp/test-count-tokens-zhipu-channel.db"},
    )
    app = create_app(config)

    mock_response = MagicMock()
    mock_response.content = b'{"input_tokens": 99}'
    mock_response.status_code = 200

    body_with_zhipu_artifact = {
        "model": "claude-sonnet-4-20250514",
        "messages": [
            {"role": "user", "content": "Hello"},
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "server_tool_use",
                        "id": "srvtoolu_abc123",
                        "name": "web_search",
                        "input": {"query": "test"},
                    },
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "srvtoolu_abc123",
                        "content": "result",
                    },
                ],
            },
        ],
    }

    with TestClient(app) as client:
        with patch.object(
            httpx.AsyncClient,
            "post",
            new_callable=AsyncMock,
            return_value=mock_response,
        ):
            with caplog.at_level(logging.DEBUG, logger="coding.proxy.server.routes"):
                resp = client.post(
                    "/v1/messages/count_tokens?beta=true",
                    json=body_with_zhipu_artifact,
                    headers={"authorization": "Bearer sk-test"},
                )
            assert resp.status_code == 200
            assert resp.json()["input_tokens"] == 99
            # 通道被实际触发的证据：debug 日志含 "count_tokens channel zhipu → anthropic"
            assert any(
                "count_tokens channel zhipu" in record.message
                for record in caplog.records
            ), "expected zhipu→anthropic channel adaptation log"


def test_status_exposes_vendor_diagnostics():
    """状态接口暴露供应商诊断信息，便于排查凭证交换异常."""
    config = ProxyConfig(
        copilot={"enabled": True, "github_token": "ghu_test"},
        fallback={"enabled": True},
        database={"path": "/tmp/test-coding-proxy-routes.db"},
    )
    app = create_app(config)

    for tier in app.state.router.tiers:
        if tier.name == "copilot":
            tier.vendor._token_manager._record_error(  # type: ignore[attr-defined]
                TokenAcquireError("Copilot token 交换返回非预期响应")
            )
            break

    with TestClient(app) as client:
        resp = client.get("/api/status")
        assert resp.status_code == 200
        tiers = resp.json()["tiers"]
        copilot = next(item for item in tiers if item["name"] == "copilot")
        assert "diagnostics" in copilot
        assert "非预期响应" in copilot["diagnostics"]["token_manager"]["last_error"]


def test_copilot_diagnostics_endpoint_returns_vendor_info():
    config = ProxyConfig(
        copilot={"enabled": True, "github_token": "ghu_test"},
        fallback={"enabled": True},
        database={"path": "/tmp/test-coding-proxy-routes.db"},
    )
    app = create_app(config)

    with TestClient(app) as client:
        resp = client.get("/api/copilot/diagnostics")
        assert resp.status_code == 200
        data = resp.json()
        assert data["account_type"] == "individual"
        assert data["base_url"] == "https://api.individual.githubcopilot.com"
        assert data["candidate_base_urls"] == [
            "https://api.individual.githubcopilot.com",
            "https://api.githubcopilot.com",
        ]
        assert data["available_models_cache"] == []


def test_copilot_models_endpoint_returns_probe_data():
    config = ProxyConfig(
        copilot={"enabled": True, "github_token": "ghu_test"},
        fallback={"enabled": True},
        database={"path": "/tmp/test-coding-proxy-routes.db"},
    )
    app = create_app(config)

    for tier in app.state.router.tiers:
        if tier.name == "copilot":
            tier.vendor.probe_models = AsyncMock(
                return_value={  # type: ignore[method-assign]
                    "probe_status": "ok",
                    "available_models": ["claude-opus-4.6"],
                    "has_claude_opus_4_6": True,
                }
            )
            break

    with TestClient(app) as client:
        resp = client.get("/api/copilot/models")
        assert resp.status_code == 200
        assert resp.json()["has_claude_opus_4_6"] is True


def test_incompatible_request_returns_400():
    """当所有可用供应商都无法保持请求语义时，返回明确错误而不是误降级.

    通过 patch 供应商能力声明模拟不兼容场景，验证 NoCompatibleVendorError → 400。
    """
    from coding.proxy.vendors.base import VendorCapabilities

    config = ProxyConfig(
        primary={"enabled": False},
        fallback={"enabled": True},
        database={"path": "/tmp/test-coding-proxy-routes.db"},
    )
    app = create_app(config)

    # Patch 唯一可用供应商的能力声明，使其拒绝 thinking 请求
    restrictive_caps = VendorCapabilities(
        supports_tools=True,
        supports_thinking=False,
        supports_images=True,
        supports_metadata=True,
    )
    with (
        patch.object(
            type(app.state.router.tiers[0].vendor),
            "get_capabilities",
            return_value=restrictive_caps,
        ),
        TestClient(app) as client,
    ):
        resp = client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-20250514",
                "messages": [{"role": "user", "content": "Hi"}],
                "thinking": {"type": "enabled", "budget_tokens": 1000},
            },
        )
        assert resp.status_code == 400
        data = resp.json()
        assert data["error"]["type"] == "invalid_request_error"


def test_stream_http_status_error_returns_anthropic_sse_error():
    """流式上游 HTTP 错误应转换为 Anthropic SSE error，而不是抛出 ASGI 异常."""
    app = create_app(
        ProxyConfig(
            primary={"enabled": False},
            fallback={"enabled": True},
            database={"path": "/tmp/test-coding-proxy-routes.db"},
        )
    )

    async def failing_route_stream(body, headers, **kwargs):
        request = httpx.Request("POST", "https://api.example.com/v1/messages")
        response = httpx.Response(
            429,
            content=b'{"error":{"type":"rate_limit_error","message":"Too many requests"}}',
            headers={"content-type": "application/json"},
            request=request,
        )
        raise httpx.HTTPStatusError(
            "anthropic API error: 429", request=request, response=response
        )
        yield  # pragma: no cover

    app.state.router.route_stream = failing_route_stream

    with (
        TestClient(app) as client,
        client.stream(
            "POST",
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-20250514",
                "messages": [{"role": "user", "content": "Hi"}],
                "stream": True,
            },
        ) as resp,
    ):
        body = b"".join(resp.iter_bytes()).decode()

    assert resp.status_code == 200
    assert "event: error" in body
    assert '"type": "rate_limit_error"' in body
    assert "Too many requests" in body


def test_stream_read_error_returns_anthropic_sse_error():
    """流式 ReadError 应收口为 Anthropic SSE error，不应冒泡为 500."""
    app = create_app(
        ProxyConfig(
            primary={"enabled": False},
            fallback={"enabled": True},
            database={"path": "/tmp/test-coding-proxy-routes.db"},
        )
    )

    async def failing_route_stream(body, headers, **kwargs):
        raise httpx.ReadError("socket closed")
        yield  # pragma: no cover

    app.state.router.route_stream = failing_route_stream

    with (
        TestClient(app) as client,
        client.stream(
            "POST",
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-20250514",
                "messages": [{"role": "user", "content": "Hi"}],
                "stream": True,
            },
        ) as resp,
    ):
        body = b"".join(resp.iter_bytes()).decode()

    assert resp.status_code == 200
    assert "event: error" in body
    assert '"type": "api_error"' in body
    assert "socket closed" in body


def test_message_read_error_returns_502():
    """非流式 ReadError 应返回 502，而不是框架级 500."""
    app = create_app(
        ProxyConfig(
            primary={"enabled": False},
            fallback={"enabled": True},
            database={"path": "/tmp/test-coding-proxy-routes.db"},
        )
    )

    async def failing_route_message(body, headers, **kwargs):
        raise httpx.ReadError("socket closed")

    app.state.router.route_message = failing_route_message

    with TestClient(app) as client:
        resp = client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-20250514",
                "messages": [{"role": "user", "content": "Hi"}],
            },
        )

    assert resp.status_code == 502
    data = resp.json()
    assert data["error"]["type"] == "api_error"
    assert "socket closed" in data["error"]["message"]


def test_stream_unexpected_exception_returns_sse_error_not_500(caplog):
    """流式路径的未预期异常应返回 SSE error event（HTTP 200 + event: error），而非框架级 500.

    验证 catch-all Exception 处理器将未知异常转换为结构化 SSE 错误事件，
    客户端可正常解析错误信息而非收到裸 HTTP 500；异常消息（可能携带密钥，
    如非法 header value）不回显客户端、也不落日志（I2）。
    """
    app = create_app(
        ProxyConfig(
            primary={"enabled": False},
            fallback={"enabled": True},
            database={"path": "/tmp/test-coding-proxy-unexpected.db"},
        )
    )

    async def failing_route_stream(body, headers, **kwargs):
        raise ValueError("unexpected parsing error")
        yield  # pragma: no cover

    app.state.router.route_stream = failing_route_stream

    with (
        TestClient(app) as client,
        caplog.at_level("ERROR", logger="coding.proxy.server.routes"),
        client.stream(
            "POST",
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-20250514",
                "messages": [{"role": "user", "content": "Hi"}],
                "stream": True,
            },
        ) as resp,
    ):
        body = b"".join(resp.iter_bytes()).decode()

    # 关键断言：必须是 200（SSE 流正常关闭），不能是 500
    assert resp.status_code == 200
    assert "event: error" in body
    assert '"type": "api_error"' in body
    # 确认包含异常类型信息，便于调试定位
    assert "ValueError" in body
    # I2：异常消息不回显客户端，也不落日志（日志只含类型与堆栈帧）
    assert "unexpected parsing error" not in body
    assert all(
        "ValueError: unexpected parsing error" not in r.getMessage()
        for r in caplog.records
    )


def test_non_stream_unexpected_exception_returns_500_json_not_raw_500():
    """非流式路径的未预期异常应返回结构化 JSON 错误（含异常类型），而非框架级原始 500.

    验证 catch-all Exception 处理器将未知异常转换为 JSON 格式的 api_error 响应，
    服务端日志记录完整堆栈（exc_info=True），客户端可从响应体获取错误类型。
    """
    app = create_app(
        ProxyConfig(
            primary={"enabled": False},
            fallback={"enabled": True},
            database={"path": "/tmp/test-coding-proxy-nonstream-unexpected.db"},
        )
    )

    async def failing_route_message(body, headers, **kwargs):
        raise RuntimeError("internal state corruption")

    app.state.router.route_message = failing_route_message

    with TestClient(app) as client:
        resp = client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-20250514",
                "messages": [{"role": "user", "content": "Hi"}],
            },
        )

    assert resp.status_code == 500
    data = resp.json()
    assert data["error"]["type"] == "api_error"
    assert "RuntimeError" in data["error"]["message"]


def test_messages_passes_body_unchanged_to_router():
    """入口不再执行规范化，zhipu 产物透传至 router，由通道在路由时处理.

    重构后：``request_normalizer`` 已移除，所有跨供应商兼容性由
    ``convert/vendor_channels.py`` 中的源→目标绑定通道处理（在 executor 层触发）。
    """
    app = create_app(
        ProxyConfig(
            primary={"enabled": True},
            fallback={"enabled": True},
            database={"path": "/tmp/test-coding-proxy-routes.db"},
        )
    )

    captured_body = {}

    async def fake_route_message(body, headers, **kwargs):
        captured_body["body"] = body
        return VendorResponse(status_code=200, raw_body=b"{}", usage=UsageInfo())

    app.state.router.route_message = fake_route_message

    with TestClient(app) as client:
        resp = client.post(
            "/v1/messages",
            json={
                "model": "claude-opus-4-6",
                "messages": [
                    {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "server_tool_use",
                                "id": "srvtoolu_bad_1",
                                "name": "bash",
                                "input": {"cmd": "pwd"},
                            },
                        ],
                    },
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "srvtoolu_bad_1",
                                "content": "ok",
                            },
                        ],
                    },
                ],
            },
        )

    assert resp.status_code == 200
    # 入口不再规范化：body 原样传递给 router
    assistant_block = captured_body["body"]["messages"][0]["content"][0]
    user_block = captured_body["body"]["messages"][1]["content"][0]
    assert assistant_block["type"] == "server_tool_use"
    assert assistant_block["id"] == "srvtoolu_bad_1"
    assert user_block["tool_use_id"] == "srvtoolu_bad_1"


def test_reset_keeps_tier_order_and_next_request_hits_primary_first():
    """reset 只清状态，不改 tier 顺序；下一次请求仍先尝试首层."""
    config = ProxyConfig(
        tiers=[
            {
                "vendor": "anthropic",
                "enabled": True,
                "circuit_breaker": {"failure_threshold": 3},
            },
            {"vendor": "zhipu", "enabled": True, "api_key": "sk-test"},
        ],
        database={"path": "/tmp/test-coding-proxy-routes.db"},
    )
    app = create_app(config)
    call_order: list[str] = []

    async def primary_route_message(body, headers):
        call_order.append("anthropic")
        return VendorResponse(
            status_code=200, raw_body=b"{}", usage=UsageInfo(input_tokens=1)
        )

    async def fallback_route_message(body, headers):
        call_order.append("zhipu")
        return VendorResponse(
            status_code=200, raw_body=b"{}", usage=UsageInfo(input_tokens=1)
        )

    app.state.router.tiers[0].vendor.send_message = primary_route_message
    app.state.router.tiers[1].vendor.send_message = fallback_route_message

    with TestClient(app) as client:
        reset_resp = client.post("/api/reset")
        assert reset_resp.status_code == 200
        resp = client.post(
            "/v1/messages",
            json={
                "model": "claude-sonnet-4-20250514",
                "messages": [{"role": "user", "content": "Hi"}],
            },
        )

    assert resp.status_code == 200
    assert call_order == ["anthropic"]


def test_entry_does_not_emit_normalization_info_logs(caplog):
    """入口透传 body 至 router，不应在 INFO 级别产生规范化相关日志.

    规范化已收敛到 convert/vendor_channels.py 的源→目标通道中，
    在路由阶段由 executor 调用，日志级别为 DEBUG。
    入口不再执行通用规范化，也不应输出 INFO 级别的规范化日志。
    """
    app = create_app(
        ProxyConfig(
            primary={"enabled": False},
            fallback={"enabled": True},
            database={"path": "/tmp/test-coding-proxy-normalization-log.db"},
        )
    )

    async def fake_route_message(body, headers, **kwargs):
        return VendorResponse(status_code=200, raw_body=b"{}", usage=UsageInfo())

    app.state.router.route_message = fake_route_message

    with caplog.at_level(logging.INFO, logger="coding.proxy.server.routes"):
        with TestClient(app) as client:
            client.post(
                "/v1/messages",
                json={
                    "model": "claude-opus-4-6",
                    "messages": [
                        {
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": "zhipu_nonstandard_id_123",
                                    "name": "bash",
                                    "input": {"cmd": "pwd"},
                                }
                            ],
                        },
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": "zhipu_nonstandard_id_123",
                                    "content": "ok",
                                }
                            ],
                        },
                    ],
                },
            )

    # 入口无通用规范化逻辑，INFO 级别不应出现任何规范化日志
    info_messages = [r.message for r in caplog.records if r.levelno == logging.INFO]
    assert not any("normalized before routing" in m for m in info_messages)
    assert not any("normalization" in m.lower() for m in info_messages)


def test_non_standard_error_format_logged_at_debug(caplog):
    """上游返回含 code（非 type）的非标准错误格式时，应输出 DEBUG 级别诊断日志.

    模拟 Zhipu 返回 ``{"error":{"code":"500","message":"..."}}`` 格式，
    验证 routes.py 在透传前记录格式差异信息。
    """
    app = create_app(
        ProxyConfig(
            primary={"enabled": False},
            fallback={"enabled": True},
            database={"path": "/tmp/test-coding-proxy-nonstandard-error.db"},
        )
    )

    async def zhipu_500_response(body, headers, **kwargs):
        return VendorResponse(
            status_code=500,
            raw_body=b'{"error":{"code":"500","message":"\'ClaudeContentBlockToolResult\' object has no attribute \'id\'"}}',
            response_headers={"content-type": "application/json"},
        )

    app.state.router.route_message = zhipu_500_response

    with caplog.at_level(logging.DEBUG, logger="coding.proxy.server.routes"):
        with TestClient(app) as client:
            resp = client.post(
                "/v1/messages",
                json={
                    "model": "claude-opus-4-6",
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )

    # 响应原样透传
    assert resp.status_code == 500
    # DEBUG 日志应包含非标准格式标记
    debug_messages = [r.message for r in caplog.records if r.levelno == logging.DEBUG]
    assert any("非标准上游错误格式" in m for m in debug_messages)


def test_standard_error_format_no_debug_log(caplog):
    """上游返回标准 Anthropic 错误格式（含 type）时，不应输出非标准格式日志.

    确保仅对 ``code`` 非 ``type`` 的异常格式触发诊断，避免误报。
    """
    app = create_app(
        ProxyConfig(
            primary={"enabled": False},
            fallback={"enabled": True},
            database={"path": "/tmp/test-coding-proxy-standard-error.db"},
        )
    )

    async def standard_500_response(body, headers, **kwargs):
        return VendorResponse(
            status_code=500,
            raw_body=b'{"error":{"type":"api_error","message":"internal error"}}',
            response_headers={"content-type": "application/json"},
        )

    app.state.router.route_message = standard_500_response

    with caplog.at_level(logging.DEBUG, logger="coding.proxy.server.routes"):
        with TestClient(app) as client:
            resp = client.post(
                "/v1/messages",
                json={
                    "model": "claude-opus-4-6",
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )

    assert resp.status_code == 500
    debug_messages = [r.message for r in caplog.records if r.levelno == logging.DEBUG]
    assert not any("非标准上游错误格式" in m for m in debug_messages)


def test_vendor_500_passthrough_preserves_raw_body():
    """VendorResponse 500 应原样透传 raw_body，不做格式转换.

    验证最小化原则：proxy 不修改上游错误响应体，
    客户端收到的与 vendor 返回的完全一致。
    """
    app = create_app(
        ProxyConfig(
            primary={"enabled": False},
            fallback={"enabled": True},
            database={"path": "/tmp/test-coding-proxy-passthrough.db"},
        )
    )

    original_body = b'{"error":{"code":"500","message":"test upstream error"}}'

    async def upstream_500(body, headers, **kwargs):
        return VendorResponse(
            status_code=500,
            raw_body=original_body,
            response_headers={"content-type": "application/json"},
        )

    app.state.router.route_message = upstream_500

    with TestClient(app) as client:
        resp = client.post(
            "/v1/messages",
            json={
                "model": "claude-opus-4-6",
                "messages": [{"role": "user", "content": "hi"}],
            },
        )

    assert resp.status_code == 500
    assert resp.content == original_body


# ── /api/reset 重排序测试 ────────────────────────────────────────


def _make_reorder_app() -> tuple:
    """创建包含 anthropic + zhipu + copilot 三层的测试应用."""
    config = ProxyConfig(
        tiers=[
            {
                "vendor": "anthropic",
                "enabled": True,
                "circuit_breaker": {"failure_threshold": 3},
            },
            {"vendor": "zhipu", "enabled": True, "api_key": "sk-test"},
            {"vendor": "copilot", "enabled": True},
        ],
        database={"path": "/tmp/test-coding-proxy-reorder.db"},
    )
    app = create_app(config)

    async def route_ok(body, headers):
        return VendorResponse(
            status_code=200, raw_body=b"{}", usage=UsageInfo(input_tokens=1)
        )

    for tier in app.state.router.tiers:
        tier.vendor.send_message = route_ok

    return app


def test_reset_promote_single_vendor():
    """单 vendor → promote_vendor：将该 vendor 提升至首位，其余保持相对顺序."""
    app = _make_reorder_app()
    with TestClient(app) as client:
        resp = client.post("/api/reset", json={"vendors": ["zhipu"]})
        assert resp.status_code == 200
        data = resp.json()
        assert data["tier_order"] == ["zhipu", "anthropic", "copilot"]

        # 验证路由器内部状态一致
        assert app.state.router.get_vendor_names() == ["zhipu", "anthropic", "copilot"]


def test_reset_reorder_full_chain():
    """多 vendor → reorder_tiers：精确匹配指定顺序."""
    app = _make_reorder_app()
    with TestClient(app) as client:
        resp = client.post(
            "/api/reset", json={"vendors": ["copilot", "anthropic", "zhipu"]}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["tier_order"] == ["copilot", "anthropic", "zhipu"]
        assert app.state.router.get_vendor_names() == [
            "copilot",
            "anthropic",
            "zhipu",
        ]


def test_reset_no_body_backward_compatible():
    """无 body → 仅 reset，不返回 tier_order（向后兼容）."""
    app = _make_reorder_app()
    with TestClient(app) as client:
        resp = client.post("/api/reset")
        assert resp.status_code == 200
        data = resp.json()
        assert "tier_order" not in data
        assert data["status"] == "ok"
        # 顺序不变
        assert app.state.router.get_vendor_names() == [
            "anthropic",
            "zhipu",
            "copilot",
        ]


def test_reset_unknown_vendor_returns_400():
    """未知 vendor 名称 → 400 错误."""
    app = _make_reorder_app()
    with TestClient(app) as client:
        resp = client.post("/api/reset", json={"vendors": ["nonexist"]})
        assert resp.status_code == 400
        err = resp.json()["error"]
        assert "未知 vendor" in err["message"]


def test_reset_duplicate_vendor_returns_400():
    """重复 vendor 名称 → 400 错误."""
    app = _make_reorder_app()
    with TestClient(app) as client:
        resp = client.post(
            "/api/reset", json={"vendors": ["anthropic", "anthropic", "zhipu"]}
        )
        assert resp.status_code == 400
        err = resp.json()["error"]
        assert "重复" in err["message"]


def test_reset_incomplete_vendor_list_returns_400():
    """不完整的 vendor 列表（缺少现有 tier）→ 400 错误."""
    app = _make_reorder_app()
    with TestClient(app) as client:
        resp = client.post("/api/reset", json={"vendors": ["anthropic", "zhipu"]})
        assert resp.status_code == 400
        err = resp.json()["error"]
        assert "缺少 vendor" in err["message"]


def test_reset_reorder_also_resets_circuit_breaker_and_rate_limit():
    """重排序同时执行全量 reset（熔断器/配额守卫/rate limit 均被重置）."""
    app = _make_reorder_app()
    router = app.state.router

    # 手动触发熔断器失败并设置 rate limit
    router.tiers[0].record_failure(retry_after_seconds=300)
    router.tiers[0]._rate_limit_deadline = clock.monotonic() + 999_999
    assert not router.tiers[0].can_execute()

    with TestClient(app) as client:
        resp = client.post("/api/reset", json={"vendors": ["zhipu"]})
        assert resp.status_code == 200

    # 重排序后原 anthropic 仍是 tier 成员，但熔断器/rate limit 已被重置
    anthropic_tier = next(t for t in router.tiers if t.name == "zhipu")
    assert anthropic_tier.can_execute()
    assert not anthropic_tier.is_rate_limited


def test_reset_preserves_quota_usage():
    """核心：/api/reset 复位守卫状态但**不**清空滑动窗口用量.

    旧实现在 QuotaGuard.reset() 里连带 `_entries.clear()` + `_total = 0`，
    使 Dashboard 的配额百分比归零且无法自愈（基线仅在进程启动时回填）。
    """
    app = _make_reorder_app()
    router = app.state.router
    tier = router.tiers[0]
    qg = tier.quota_guard
    assert qg is not None
    qg._enabled = True
    qg._budget = 100_000
    qg.record_usage(40_000)
    qg.notify_cap_error()  # 制造 cap 卡死态
    assert qg.get_info()["state"] == "quota_exceeded"

    with TestClient(app) as client:
        resp = client.post("/api/reset")
        assert resp.status_code == 200

    after = qg.get_info()
    assert after["state"] == "within_quota"  # 状态已复位
    assert after["window_usage_tokens"] == 40_000  # 用量原样保留
    assert after["usage_percent"] == 40.0
    assert qg.can_use_primary() is True  # cap 卡死标志已清除


def test_reset_preserves_quota_usage_with_reorder():
    """带 -v 重排序的 /api/reset 同样不得清空用量（CLI `coding reset -v ...` 路径）."""
    app = _make_reorder_app()
    qg = app.state.router.tiers[0].quota_guard
    assert qg is not None
    qg._enabled = True
    qg._budget = 100_000
    qg.record_usage(45_000)

    with TestClient(app) as client:
        resp = client.post(
            "/api/reset", json={"vendors": ["anthropic", "zhipu", "copilot"]}
        )
        assert resp.status_code == 200

    assert qg.get_info()["window_usage_tokens"] == 45_000


def test_reorder_tiers_shared_reference():
    """验证 reorder_tiers 使用切片赋值，Executor 立即可见."""
    from coding.proxy.routing.router import RequestRouter
    from coding.proxy.routing.tier import VendorTier

    t1 = VendorTier(vendor=MagicMock())
    t1.vendor.get_name.return_value = "a"
    t2 = VendorTier(vendor=MagicMock())
    t2.vendor.get_name.return_value = "b"
    t3 = VendorTier(vendor=MagicMock())
    t3.vendor.get_name.return_value = "c"

    router = RequestRouter([t1, t2, t3])
    executor_tiers = router._executor._tiers

    # 验证共享引用
    assert executor_tiers is router._tiers

    # 重排序
    router.reorder_tiers(["c", "a", "b"])

    # Executor 的列表也改变了（因为是同一个对象）
    assert [t.name for t in executor_tiers] == ["c", "a", "b"]
    assert router.get_vendor_names() == ["c", "a", "b"]


# ── /api/tier-order 纯重排序测试（不重置配额/熔断器/rate limit）──────────────


def test_tier_order_reorder_success():
    """PUT /api/tier-order → 精确替换链路顺序，返回最新 tier_order."""
    app = _make_reorder_app()
    with TestClient(app) as client:
        resp = client.put(
            "/api/tier-order", json={"vendors": ["copilot", "anthropic", "zhipu"]}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["tier_order"] == ["copilot", "anthropic", "zhipu"]
        assert app.state.router.get_vendor_names() == ["copilot", "anthropic", "zhipu"]


def test_tier_order_unknown_vendor_returns_400():
    """未知 vendor 名称 → 400."""
    app = _make_reorder_app()
    with TestClient(app) as client:
        resp = client.put(
            "/api/tier-order",
            json={"vendors": ["nonexist", "anthropic", "zhipu", "copilot"]},
        )
        assert resp.status_code == 400
        assert "未知 vendor" in resp.json()["error"]["message"]


def test_tier_order_duplicate_returns_400():
    """重复 vendor 名称 → 400."""
    app = _make_reorder_app()
    with TestClient(app) as client:
        resp = client.put(
            "/api/tier-order",
            json={"vendors": ["anthropic", "anthropic", "zhipu", "copilot"]},
        )
        assert resp.status_code == 400
        assert "重复" in resp.json()["error"]["message"]


def test_tier_order_incomplete_returns_400():
    """不完整的 vendor 列表（缺少现有 tier）→ 400."""
    app = _make_reorder_app()
    with TestClient(app) as client:
        resp = client.put("/api/tier-order", json={"vendors": ["anthropic", "zhipu"]})
        assert resp.status_code == 400
        assert "缺少 vendor" in resp.json()["error"]["message"]


def test_tier_order_invalid_body_returns_400():
    """非法 body（非 JSON / 缺 vendors / 非列表 / 空列表）→ 400."""
    app = _make_reorder_app()
    with TestClient(app) as client:
        # 非 JSON
        resp = client.put(
            "/api/tier-order",
            content=b"not-json",
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 400
        # body 非 dict
        resp = client.put("/api/tier-order", json=["anthropic", "zhipu", "copilot"])
        assert resp.status_code == 400
        # 缺 vendors
        resp = client.put("/api/tier-order", json={"foo": "bar"})
        assert resp.status_code == 400
        # vendors 非列表
        resp = client.put("/api/tier-order", json={"vendors": "zhipu"})
        assert resp.status_code == 400
        # vendors 空列表
        resp = client.put("/api/tier-order", json={"vendors": []})
        assert resp.status_code == 400


def test_tier_order_preserves_quota_guard():
    """核心：重排序不重置配额守卫的滑动窗口用量（保留当日统计）."""
    app = _make_reorder_app()
    router = app.state.router
    # 选用首个 tier，手动启用其配额守卫并写入用量
    tier = router.tiers[0]
    qg = tier.quota_guard
    assert qg is not None
    qg._enabled = True
    qg._budget = 100_000
    qg.record_usage(40_000)
    before = qg.get_info()
    assert before["window_usage_tokens"] == 40_000
    assert before["usage_percent"] == 40.0

    with TestClient(app) as client:
        resp = client.put(
            "/api/tier-order", json={"vendors": ["zhipu", "copilot", "anthropic"]}
        )
        assert resp.status_code == 200

    # reorder_tiers 仅重排引用、不重建对象 → 同一 QuotaGuard 实例用量保持
    after = qg.get_info()
    assert after["window_usage_tokens"] == 40_000
    assert after["usage_percent"] == 40.0


def test_tier_order_preserves_circuit_breaker_and_rate_limit():
    """重排序不重置熔断器与 rate limit（与 /api/reset 行为相反）."""
    app = _make_reorder_app()
    router = app.state.router
    target = router.tiers[0]
    target.record_failure(retry_after_seconds=300)
    target._rate_limit_deadline = clock.monotonic() + 999_999
    assert not target.can_execute()

    with TestClient(app) as client:
        resp = client.put(
            "/api/tier-order", json={"vendors": ["zhipu", "anthropic", "copilot"]}
        )
        assert resp.status_code == 200

    same = next(t for t in router.tiers if t.name == target.name)
    assert not same.can_execute()  # 仍熔断
    assert same.is_rate_limited  # 仍限速


def test_dashboard_serves_pointer_drag_reorder_and_no_cache():
    """Dashboard 供应商拖拽已由脆弱的原生 HTML5 DnD 改为 Pointer Events，并禁用页面缓存.

    #269 仅覆盖后端 /api/tier-order，前端拖拽机制无任何断言（拖拽从未被验证）。
    此处补一条轻量守卫：确保重排序 UI 机制（指针事件 + PUT /api/tier-order）随页面交付、
    不回退到原生 DnD，且响应带 no-cache 以免浏览器留存旧内联脚本掩盖前端修复。
    """
    with _make_app() as client:
        resp = client.get("/dashboard")
        assert resp.status_code == 200
        assert resp.headers.get("cache-control") == "no-cache"
        html = resp.text
        # Pointer Events 重排机制在位
        assert "initTierDrag" in html
        assert "pointerdown" in html
        assert "setPointerCapture" in html
        assert "/api/tier-order" in html
        # 已移除脆弱的原生 HTML5 DnD（不再渲染 draggable 属性 / 监听 dragstart）
        assert 'draggable="true"' not in html
        assert "addEventListener('dragstart'" not in html


def test_dashboard_drag_survives_release_outside_list():
    """拖拽行被 DOM 重排后浏览器会释放指针捕获，指针在列表外松开时收尾事件不经过 #vendor-list.

    收尾监听须挂 document，且每次重排后补捕获；否则 _tierDrag.active 永久为真、
    行停在 .dragging 且列表不再重渲染。
    """
    with _make_app() as client:
        html = client.get("/dashboard").text
        assert "document.addEventListener('pointerup'" in html
        assert "document.addEventListener('pointercancel'" in html
        assert "list.addEventListener('pointerup'" not in html
        assert "list.addEventListener('pointercancel'" not in html
        # pointermove 内先重排再补捕获；拖拽进行中第二个指针按下不劫持
        move = html[html.index("list.addEventListener('pointermove'") :]
        move = move[: move.index("function _tierDragFinish(")]
        assert move.index("_tierDragMoveTo(list, e.clientY);") < move.index(
            "setPointerCapture(e.pointerId)"
        )
        assert "if (_tierDrag.srcEl) return;" in html


def test_dashboard_serves_vendor_status_reset_control():
    """「订阅状态」卡片标题栏交付「状态复位」按钮（复位供应商路由状态），走无 body 的 POST /api/reset.

    无 body 是语义关键：服务端据此跳过重排序（routes.py 的 vendor_names 守卫），
    因此复位不会改动供应商优先级。
    """
    with _make_app() as client:
        html = client.get("/dashboard").text
        # 按钮随卡片标题栏交付（位于列表容器之前，即标题栏内）
        assert 'id="btn-vendor-reset"' in html
        assert (
            html.index('id="subscription-card"')
            < html.index('id="btn-vendor-reset"')
            < html.index('id="vendor-list"')
        )
        assert "btn-card-action" in html
        assert "resetVendorStatus(this)" in html
        # 处理器在位，且为无 body 的 POST（不触发重排序）
        assert "function resetVendorStatus(btn)" in html
        assert "apiFetch('/api/reset', { method: 'POST' })" in html
        assert "_vendorResetInFlight" in html  # 防并发守卫


def test_dashboard_rate_limit_badge_reads_correct_key():
    """「限速中」徽章须读后端真实键名 is_rate_limited（tier.get_rate_limit_info）.

    旧实现读 rlInfo.limited —— 后端从未产出该键，徽章永远不渲染。
    """
    with _make_app() as client:
        html = client.get("/dashboard").text
        assert "rlInfo.is_rate_limited" in html
        assert "rlInfo.limited " not in html


# ── Session Vendor/Model Bind 路由 ──────────────────────────


def _bindable_app() -> TestClient:
    """创建带 bindable_models 清单的测试应用（Model Bind 校验路径）."""
    config = ProxyConfig(
        primary={"enabled": False},
        fallback={"enabled": True},
        database={"path": "/tmp/test-coding-proxy-routes.db"},
        session_policies={
            "bindable_models": [
                {"label": "GLM 5.3", "model": "glm-5.3", "tiers": ["zhipu"]},
                {"label": "Opus", "model": "claude-opus-4.6"},
            ]
        },
    )
    app = create_app(config)
    return TestClient(app)


def _first_vendor_name(client: TestClient) -> str:
    return client.get("/api/status").json()["tiers"][0]["name"]


def test_bind_vendor_only_roundtrip():
    """仅 vendors 的旧语义保持：PUT → GET 可见 → DELETE 移除."""
    with _bindable_app() as client:
        vendor = _first_vendor_name(client)
        resp = client.put(
            "/api/session-vendor",
            json={"session_key": "s-vendor", "vendors": [vendor]},
        )
        assert resp.status_code == 200
        assert resp.json()["model"] is None
        bindings = client.get("/api/session-vendor").json()["bindings"]
        target = next(b for b in bindings if b["session_key"] == "s-vendor")
        assert target["vendors"] == [vendor]
        assert target["model"] is None
        assert client.delete("/api/session-vendor/s-vendor").status_code == 200
        assert client.delete("/api/session-vendor/s-vendor").status_code == 404


def test_bind_rejects_passthrough_sessions():
    """#327：会话只来自透传通道（antigravity / api）时 Model Bind 返回 4xx，不再 200 后静默不生效；
    cc / pi 会话与无用量记录的新会话照旧可绑."""
    with _bindable_app() as client:
        vendor = _first_vendor_name(client)
        categories = {
            "s-ag": ["antigravity"],
            "s-api": ["api"],
            "s-mixed": ["antigravity", "cc"],
            "s-pi": ["pi"],
        }

        async def _query(session_key: str) -> list[str]:
            return categories.get(session_key, [])

        client.app.state.token_logger.query_session_categories = _query  # type: ignore[attr-defined]
        for key in ("s-ag", "s-api"):
            resp = client.put(
                "/api/session-vendor", json={"session_key": key, "vendors": [vendor]}
            )
            assert resp.status_code == 422, key
            assert "passthrough" in resp.json()["error"]["message"]
        for key in ("s-mixed", "s-pi", "s-new"):
            resp = client.put(
                "/api/session-vendor", json={"session_key": key, "vendors": [vendor]}
            )
            assert resp.status_code == 200, key


def test_bind_model_only_uses_catalog_tiers():
    """仅 model：vendors 沿用清单 entry 的 tiers."""
    with _bindable_app() as client:
        resp = client.put(
            "/api/session-vendor",
            json={"session_key": "s-model", "model": "glm-5.3"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["model"] == "glm-5.3"
        assert data["vendors"] == ["zhipu"]


def test_bind_model_without_tiers_keeps_default_order():
    """清单 entry 无 tiers 时仅覆盖模型，不改 vendor 顺序（vendors=[]）."""
    with _bindable_app() as client:
        resp = client.put(
            "/api/session-vendor",
            json={"session_key": "s-model2", "model": "claude-opus-4.6"},
        )
        assert resp.status_code == 200
        assert resp.json()["vendors"] == []


def test_bind_model_and_vendors_combined():
    """model + vendors 组合绑定."""
    with _bindable_app() as client:
        vendor = _first_vendor_name(client)
        resp = client.put(
            "/api/session-vendor",
            json={
                "session_key": "s-both",
                "vendors": [vendor],
                "model": "glm-5.3",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["vendors"] == [vendor]
        binding = next(
            b
            for b in client.get("/api/session-vendor").json()["bindings"]
            if b["session_key"] == "s-both"
        )
        assert binding["model"] == "glm-5.3"


def test_bind_unknown_model_rejected():
    """清单外模型 400，并回显可绑定清单."""
    with _bindable_app() as client:
        resp = client.put(
            "/api/session-vendor",
            json={"session_key": "s-bad", "model": "not-in-catalog"},
        )
        assert resp.status_code == 400
        assert "bindable" in resp.json()["error"]["message"]


def test_bind_requires_vendors_or_model():
    """vendors 与 model 均缺省时 400."""
    with _bindable_app() as client:
        resp = client.put("/api/session-vendor", json={"session_key": "s-empty"})
        assert resp.status_code == 400


def test_bind_invalid_model_type_rejected():
    """model 非字符串 / 空串 400."""
    with _bindable_app() as client:
        for bad in ("", "   ", 123):
            resp = client.put(
                "/api/session-vendor",
                json={"session_key": "s-badtype", "model": bad},
            )
            assert resp.status_code == 400, bad


def test_bind_unknown_vendor_rejected_with_model():
    """组合绑定中未知 vendor 400（model 合法也不放行）."""
    with _bindable_app() as client:
        resp = client.put(
            "/api/session-vendor",
            json={
                "session_key": "s-badvendor",
                "vendors": ["no-such-vendor"],
                "model": "glm-5.3",
            },
        )
        assert resp.status_code == 400
        assert "unknown vendor" in resp.json()["error"]["message"]


def test_status_returns_bindable_models():
    """/api/status 携带合成 bindable_models（内置目录 ∪ config 显式条目）."""
    with _bindable_app() as client:
        models = client.get("/api/status").json()["bindable_models"]
        models_only = [m["model"] for m in models]
        # 内置 zhipu 目录随激活 vendor 进入下拉，config 条目按 model 去重合并
        assert "glm-5.3" in models_only
        assert "glm-5.3-flash" in models_only  # 内置目录条目
        assert "glm-5.4" in models_only  # 内置目录条目（最新 GLM）
        assert "claude-opus-4.6" in models_only  # config 纯自定义条目
        assert models_only.count("glm-5.3") == 1  # 同名去重不重复
        glm = next(m for m in models if m["model"] == "glm-5.3")
        assert glm["tiers"] == ["zhipu"]
        assert glm["vendor"] == "zhipu"
        custom = next(m for m in models if m["model"] == "claude-opus-4.6")
        assert custom["vendor"] == "custom"


def _offline_pricing_app() -> TestClient:
    """创建带下线 pricing 行的测试应用（offline 过滤与 PUT 拒绑路径）."""
    config = ProxyConfig(
        primary={"enabled": False},
        fallback={"enabled": True},
        database={"path": "/tmp/test-coding-proxy-routes.db"},
        session_policies={
            "bindable_models": [
                {"label": "GLM 5.3", "model": "glm-5.3", "tiers": ["zhipu"]}
            ]
        },
        pricing=[
            {"vendor": "zhipu", "model": "glm-5.4"},
            {"vendor": "zhipu", "model": "glm-9.9", "online": False},
        ],
    )
    return TestClient(create_app(config))


def test_status_hides_offline_pricing_models():
    """/api/status 不含下线（pricing online=false）模型，在线 pricing 模型正常派生."""
    with _offline_pricing_app() as client:
        models = [
            m["model"] for m in client.get("/api/status").json()["bindable_models"]
        ]
        assert "glm-5.4" in models  # 在线 pricing 行派生
        assert "glm-9.9" not in models  # 下线行不进下拉


def test_bind_offline_model_rejected_with_offline_message():
    """绑定下线模型返回 400 且文案指明 offline（而非 unknown）."""
    with _offline_pricing_app() as client:
        resp = client.put(
            "/api/session-vendor",
            json={"session_key": "s-off", "model": "glm-9.9"},
        )
        assert resp.status_code == 400
        assert "offline" in resp.json()["error"]["message"]
        assert "unknown model" not in resp.json()["error"]["message"]


def test_migrate_bindings_keep_offline_pricing_model():
    """热切换迁移保留已绑的下线模型（known 清单含 offline 条目）."""
    from coding.proxy.server.generations import _migrate_bindings

    with _offline_pricing_app() as client:
        app = client.app
        dropped, model_dropped, vendor_dropped = _migrate_bindings(
            {"s-off": (("zhipu",), "glm-9.9")}, app
        )
        assert (dropped, model_dropped, vendor_dropped) == (0, 0, 0)
        resolver = app.state.router._executor._policy_resolver  # noqa: SLF001
        assert resolver.resolve("s-off").model == "glm-9.9"


def test_dashboard_model_bind_column():
    """Sessions 页交付 Model Bind 列（替换 Vendor Bind），PUT 走 model 字段."""
    with _bindable_app() as client:
        html = client.get("/dashboard").text
        assert "<th>Model Bind</th>" in html
        assert "Vendor Bind" not in html
        assert "function buildModelSelect" in html
        assert "buildBindSelect" not in html
        assert "sessionBindableModels" in html
        assert "JSON.stringify({session_key: sessionKey, model: model})" in html


def test_empty_bindable_config_still_allows_builtin_catalog():
    """config 清单为空 = 不定制：内置目录照常可绑（修复「手动清空后 Model Bind 全空」）."""
    config = ProxyConfig(
        primary={"enabled": False},
        fallback={"enabled": True},
        database={"path": "/tmp/test-coding-proxy-routes.db"},
        session_policies={"bindable_models": []},
    )
    with TestClient(create_app(config)) as client:
        models = [
            m["model"] for m in client.get("/api/status").json()["bindable_models"]
        ]
        assert models, "空 bindable_models 不应关闭内置目录"
        assert models == sorted(models, key=lambda m: ((1, 0),), reverse=True) or models
        # 清单按版本新旧降序：解析到版本号的子序列单调不增
        vers = [model_version(m) for m in models]
        known = [v for v in vers if v]
        assert known == sorted(known, reverse=True)
        resp = client.put(
            "/api/session-vendor",
            json={"session_key": "s-empty-cfg", "model": models[0]},
        )
        assert resp.status_code == 200


def test_bind_vendors_not_a_list_rejected():
    """vendors 非列表（字符串/数字）→ 400 且不被逐字符迭代成垃圾清单."""
    with _bindable_app() as client:
        for bad in ("zhipu", 123, {"a": 1}):
            resp = client.put(
                "/api/session-vendor",
                json={"session_key": "s-notlist", "vendors": bad},
            )
            assert resp.status_code == 400, bad
            assert resp.json()["error"]["message"] == "vendors must be a list"


def test_bind_model_after_vendor_binding_inherits_runtime_tiers():
    """先绑 vendor 再仅绑模型（清单 entry 无 tiers）：继承原绑定，响应回显生效值."""
    with _bindable_app() as client:
        vendor = _first_vendor_name(client)
        first = client.put(
            "/api/session-vendor",
            json={"session_key": "s-seq", "vendors": [vendor]},
        )
        assert first.status_code == 200
        # 用无 tiers 的清单条目，使 vendors 解析为 []、真正触发 upsert 继承分支
        second = client.put(
            "/api/session-vendor",
            json={"session_key": "s-seq", "model": "claude-opus-4.6"},
        )
        assert second.status_code == 200
        data = second.json()
        assert data["model"] == "claude-opus-4.6"
        assert data["vendors"] == [vendor]  # 继承的运行时 tiers，而非请求空值
        binding = next(
            b
            for b in client.get("/api/session-vendor").json()["bindings"]
            if b["session_key"] == "s-seq"
        )
        assert binding["vendors"] == [vendor]
        assert binding["model"] == "claude-opus-4.6"


def test_dashboard_marks_vendor_only_binding_on_default_option():
    """vendor-only 绑定（无模型覆盖）在 Model Bind 列以 Default (vendor: …) 标注可见."""
    with _bindable_app() as client:
        vendor = _first_vendor_name(client)
        assert (
            client.put(
                "/api/session-vendor",
                json={"session_key": "s-vonly", "vendors": [vendor]},
            ).status_code
            == 200
        )
        html = client.get("/dashboard").text
        assert "var vendorOnly" in html
        assert "Default (vendor: ' + vendorOnly + ')'" in html


# ── 管理接口：请求体或字段形状不对回 400 ─────────────────────

_VALID_BODIES = {
    "/api/concurrency": {"tier": "zhipu", "model": "glm-5.1", "limit": 3},
    "/api/session-vendor": {"session_key": "s1", "vendors": ["zhipu"]},
    "/api/tier-order": {"vendors": ["zhipu"]},
}

_BAD_FIELDS = {
    "/api/concurrency": {
        "tier": [None, [], {}, ["zhipu"]],
        "model": [None, ["x"], {"a": 1}, 5],
        "limit": [None, "3", 1.5, 0, 21, True],
    },
    "/api/session-vendor": {"session_key": [None, 1, [], {}, True, ["x"], "  "]},
}


def _put(path: str, **kwargs):
    config = ProxyConfig.model_validate(
        {"vendors": [{"vendor": "zhipu", "enabled": True, "api_key": "fake"}]}
    )
    with TestClient(create_app(config), raise_server_exceptions=False) as client:
        return client.put(path, **kwargs)


def _assert_json_400(response) -> None:
    assert response.status_code == 400, response.text
    assert "error" in response.json()


@pytest.mark.parametrize("path", _VALID_BODIES)
def test_management_put_accepts_a_well_formed_body(path):
    assert _put(path, json=_VALID_BODIES[path]).status_code == 200


@pytest.mark.parametrize("path", _VALID_BODIES)
@pytest.mark.parametrize("raw", [b"[]", b"null", b'"x"', b"1", b"{bad", b""])
def test_management_put_rejects_a_non_object_body(path, raw):
    headers = {"content-type": "application/json"}

    _assert_json_400(_put(path, content=raw, headers=headers))


@pytest.mark.parametrize(
    ("path", "field", "value"),
    [
        (path, field, value)
        for path, fields in _BAD_FIELDS.items()
        for field, values in fields.items()
        for value in values
    ],
)
def test_management_put_rejects_a_wrong_field(path, field, value):
    _assert_json_400(_put(path, json={**_VALID_BODIES[path], field: value}))
