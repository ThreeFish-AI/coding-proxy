"""订阅状态聚合测试 — 被动信号解析、三家 fetcher、TTL 服务与端点."""

from __future__ import annotations

import time

import httpx
import pytest
from fastapi.testclient import TestClient

from coding.proxy.config.schema import AnthropicConfig, FailoverConfig, ProxyConfig
from coding.proxy.routing.subscription_signals import (
    capture_anthropic_ratelimit,
    get_anthropic_snapshot,
    get_vendor_idle_seconds,
    mark_vendor_active,
    parse_unified_ratelimit,
    reset_anthropic_snapshot,
    reset_vendor_activity,
)
from coding.proxy.server.app import create_app
from coding.proxy.server.subscription_status import (
    AntigravityUsageFetcher,
    SubscriptionError,
    SubscriptionStatusService,
    ZhipuUsageFetcher,
    _ag_group_label,
)
from coding.proxy.vendors.anthropic import AnthropicVendor
from coding.proxy.vendors.token_manager import (
    TokenAcquireError,
    TokenErrorKind,
)

_UNIFIED_HEADERS = {
    "anthropic-ratelimit-unified-5h-utilization": "0.42",
    "anthropic-ratelimit-unified-5h-reset": "1731750000",
    "anthropic-ratelimit-unified-7d-utilization": "0.18",
    "anthropic-ratelimit-unified-7d-reset": "1732200000",
    "anthropic-ratelimit-unified-status": "allowed",
}


@pytest.fixture(autouse=True)
def _isolated_signal_store():
    reset_anthropic_snapshot()
    reset_vendor_activity()
    yield
    reset_anthropic_snapshot()
    reset_vendor_activity()


# ── 被动信号解析 ─────────────────────────────────────────────


def test_parse_unified_ratelimit_full_headers():
    snap = parse_unified_ratelimit(_UNIFIED_HEADERS)
    assert snap is not None
    assert snap.five_hour_percent == pytest.approx(42.0)
    assert snap.five_hour_reset_epoch == 1731750000
    assert snap.seven_day_percent == pytest.approx(18.0)
    assert snap.status == "allowed"


def test_parse_unified_ratelimit_case_insensitive():
    snap = parse_unified_ratelimit(
        httpx.Headers({"Anthropic-Ratelimit-Unified-5h-Utilization": "0.5"})
    )
    assert snap is not None
    assert snap.five_hour_percent == pytest.approx(50.0)
    assert snap.seven_day_percent is None


def test_parse_unified_ratelimit_no_unified_headers_returns_none():
    """API key 流量不返回 unified 头，解析为 None（不清空既有快照）."""
    assert parse_unified_ratelimit({"x-request-id": "req_123"}) is None
    assert parse_unified_ratelimit({}) is None


def test_parse_unified_ratelimit_malformed_values_tolerated():
    snap = parse_unified_ratelimit(
        {
            "anthropic-ratelimit-unified-5h-utilization": "not-a-number",
            "anthropic-ratelimit-unified-5h-reset": "oops",
        }
    )
    assert snap is not None
    assert snap.five_hour_percent is None
    assert snap.five_hour_reset_epoch is None


def test_parse_unified_ratelimit_over_utilization_clamped():
    snap = parse_unified_ratelimit(
        {"anthropic-ratelimit-unified-7d-utilization": "1.4"}
    )
    assert snap is not None
    assert snap.seven_day_percent == 100.0


def test_signal_store_capture_and_reset():
    capture_anthropic_ratelimit(_UNIFIED_HEADERS)
    snap = get_anthropic_snapshot()
    assert snap is not None and snap.five_hour_percent == pytest.approx(42.0)
    # 非 unified 头不清空快照
    capture_anthropic_ratelimit({"content-type": "application/json"})
    assert get_anthropic_snapshot() is snap
    reset_anthropic_snapshot()
    assert get_anthropic_snapshot() is None


async def test_anthropic_vendor_hook_captures_on_success():
    """AnthropicVendor 透传链路旁路采集 unified 头（非流式 + 流式）."""
    vendor = AnthropicVendor(AnthropicConfig(), FailoverConfig())
    vendor._client = httpx.AsyncClient(
        base_url="https://api.anthropic.com",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={"id": "msg_1", "usage": {"input_tokens": 1, "output_tokens": 1}},
                headers=_UNIFIED_HEADERS,
            )
        ),
    )
    try:
        await vendor.send_message({"messages": []}, {"authorization": "Bearer x"})
        snap = get_anthropic_snapshot()
        assert snap is not None
        assert snap.five_hour_percent == pytest.approx(42.0)

        reset_anthropic_snapshot()
        chunks = [
            chunk
            async for chunk in vendor.send_message_stream(
                {"messages": [], "stream": True}, {"authorization": "Bearer x"}
            )
        ]
        assert chunks
        assert get_anthropic_snapshot() is not None
    finally:
        await vendor.close()


# ── GLM fetcher ──────────────────────────────────────────────


def _zhipu_fetcher(handler) -> ZhipuUsageFetcher:
    return ZhipuUsageFetcher(
        "test-key",
        "https://open.bigmodel.cn/api/anthropic",
        transport=httpx.MockTransport(handler),
    )


async def test_zhipu_fetcher_official_shape():
    """官方插件形态：data.level + limits[]（unit/number 编码窗口）."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert (
            str(request.url) == "https://open.bigmodel.cn/api/monitor/usage/quota/limit"
        )
        # 裸 key 鉴权（无 Bearer 前缀）
        assert request.headers["authorization"] == "test-key"
        return httpx.Response(
            200,
            json={
                "code": 200,
                "success": True,
                "data": {
                    "level": "pro",
                    "limits": [
                        {
                            "type": "TOKENS_LIMIT",
                            "percentage": 42,
                            "unit": 3,
                            "number": 5,
                            "nextResetTime": 1731750000000,
                        },
                        {
                            "type": "TOKENS_LIMIT",
                            "percentage": 10,
                            "unit": 6,
                            "number": 1,
                            "nextResetTime": 1732200000000,
                        },
                        {"type": "TIME_LIMIT", "usage": 3, "remaining": 97},
                    ],
                },
            },
        )

    result = await _zhipu_fetcher(handler).fetch()
    assert result["plan"] == "Pro"
    assert [w["id"] for w in result["windows"]] == ["5h", "weekly"]
    assert [w["window"] for w in result["windows"]] == ["5h", "weekly"]
    assert result["windows"][0]["used_percent"] == pytest.approx(42.0)
    assert result["windows"][0]["reset_epoch"] == 1731750000  # ms → s
    assert result["windows"][1]["label"] == "每周"


async def test_zhipu_fetcher_legacy_shape():
    """社区历史形态：used_percent / reset_time 字段名."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "level": "lite",
                    "limits": [
                        {
                            "type": "TOKENS_LIMIT",
                            "used_percent": 77.5,
                            "unit": 3,
                            "number": 5,
                            "reset_time": 1731750000,
                        }
                    ],
                }
            },
        )

    result = await _zhipu_fetcher(handler).fetch()
    assert result["plan"] == "Lite"
    assert result["windows"][0]["used_percent"] == pytest.approx(77.5)
    assert result["windows"][0]["reset_epoch"] == 1731750000


async def test_zhipu_fetcher_http_error():
    fetcher = _zhipu_fetcher(lambda request: httpx.Response(401, json={}))
    with pytest.raises(SubscriptionError, match="401"):
        await fetcher.fetch()


async def test_zhipu_fetcher_missing_data():
    fetcher = _zhipu_fetcher(lambda request: httpx.Response(200, json={"code": 0}))
    with pytest.raises(SubscriptionError, match="data"):
        await fetcher.fetch()


# ── Antigravity fetcher ──────────────────────────────────────


def _ag_transport(state: dict) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        state.setdefault("calls", []).append(request.url.path)
        assert request.headers["user-agent"].startswith("Antigravity/")
        assert request.headers["x-client-name"] == "antigravity"
        if request.url.path.endswith(":loadCodeAssist"):
            return httpx.Response(
                200,
                json={
                    "currentTier": {"id": "standard-tier", "name": "Google AI Pro"},
                    "cloudaicompanionProject": "aicode-consumers",
                },
            )
        if request.url.path.endswith(":retrieveUserQuotaSummary"):
            assert '"aicode-consumers"' in request.content.decode()
            return httpx.Response(
                200,
                json={
                    "groups": [
                        {
                            "displayName": "Gemini Models",
                            "buckets": [
                                {
                                    "bucketId": "gemini-5h",
                                    "window": "5h",
                                    "remainingFraction": 0.25,
                                    "resetTime": "2026-11-16T12:00:00Z",
                                },
                                {
                                    "bucketId": "gemini-weekly",
                                    "window": "weekly",
                                    "remainingFraction": 1.0,
                                    "resetTime": "2026-11-20T00:00:00Z",
                                },
                            ],
                        },
                        {
                            "displayName": "Claude and GPT Models",
                            "buckets": [
                                {
                                    "bucketId": "3p-5h",
                                    "window": "5h",
                                    "remainingFraction": 0.0,
                                    "resetTime": "2026-11-16T13:00:00Z",
                                    "disabled": True,
                                },
                            ],
                        },
                    ]
                },
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


async def test_antigravity_fetcher_groups_and_tier_cache():
    state: dict = {}
    fetcher = AntigravityUsageFetcher(
        lambda: _async_return("tok"), transport=_ag_transport(state)
    )
    result = await fetcher.fetch()
    assert result["plan"] == "Google AI Pro"
    by_id = {w["id"]: w for w in result["windows"]}
    assert by_id["gemini-5h"]["used_percent"] == pytest.approx(75.0)
    assert by_id["gemini-5h"]["label"] == "Gemini Models 5h"
    assert by_id["gemini-5h"]["window"] == "5h"
    assert by_id["gemini-5h"]["group"] == "Gemini"
    assert by_id["gemini-5h"]["reset_epoch"] is not None
    assert by_id["gemini-weekly"]["used_percent"] == pytest.approx(0.0)
    assert by_id["3p-5h"]["exhausted"] is True
    assert by_id["3p-5h"]["used_percent"] == 100.0
    assert by_id["3p-5h"]["group"] == "Claude+GPT"

    # 第二次 fetch：loadCodeAssist 命中缓存，仅重查配额汇总
    calls_before = list(state["calls"])
    await fetcher.fetch()
    assert state["calls"] == calls_before + ["/v1internal:retrieveUserQuotaSummary"]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Gemini Models", "Gemini"),
        ("Claude and GPT models", "Claude+GPT"),
        ("Gemini 3 Pro", "Gemini 3 Pro"),  # 上游改名：原样返回
        ("  Models  ", "Models"),  # 缩完为空时退回原名
        ("", ""),
    ],
)
def test_ag_group_label_shortens_display_name(name: str, expected: str):
    assert _ag_group_label(name) == expected


def _ag_3p_only_transport(state: dict, models_response=None) -> httpx.MockTransport:
    """free-tier 形态：配额汇总只有 Claude+GPT 组，Gemini 只能走模型级回退."""

    def handler(request: httpx.Request) -> httpx.Response:
        state.setdefault("calls", []).append(request.url.path)
        if request.url.path.endswith(":loadCodeAssist"):
            return httpx.Response(
                200,
                json={
                    "currentTier": {"id": "free-tier", "name": "Antigravity"},
                    "cloudaicompanionProject": "aicode-consumers",
                },
            )
        if request.url.path.endswith(":retrieveUserQuotaSummary"):
            return httpx.Response(
                200,
                json={
                    "groups": [
                        {
                            "displayName": "Claude and GPT models",
                            "buckets": [
                                {
                                    "bucketId": "3p-5h",
                                    "window": "5h",
                                    "remainingFraction": 1.0,
                                }
                            ],
                        }
                    ]
                },
            )
        if request.url.path.endswith(":fetchAvailableModels"):
            assert request.url.host == "daily-cloudcode-pa.googleapis.com"
            if models_response is None:
                return httpx.Response(500, json={})
            return httpx.Response(200, json=models_response)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


_GEMINI_MODELS_RESPONSE = {
    "models": {
        "claude-sonnet-5-5-low": {"quotaInfo": {"remainingFraction": 1}},
        "tab_flash_lite_preview": {"quotaInfo": {"remainingFraction": 0.5}},
        "gemini-3.8-flash-tiered": {
            "quotaInfo": {
                "remainingFraction": 0.9688786,
                "resetTime": "2026-12-09T13:26:26Z",
            }
        },
        "gemini-2.5-flash": {
            "quotaInfo": {
                "remainingFraction": 0.9688786,
                "resetTime": "2026-12-09T13:26:26Z",
            }
        },
        "gemini-broken": {"quotaInfo": {"remainingFraction": "NaN"}},
        "gemini-noquota": {},
    }
}


async def test_antigravity_fetcher_falls_back_to_gemini_model_quota():
    state: dict = {}
    fetcher = AntigravityUsageFetcher(
        lambda: _async_return("tok"),
        transport=_ag_3p_only_transport(state, _GEMINI_MODELS_RESPONSE),
    )
    result = await fetcher.fetch()
    assert result["plan"] == "Antigravity"
    assert [w["id"] for w in result["windows"]] == ["3p-5h", "gemini"]
    gemini = result["windows"][1]
    assert gemini["group"] == "Gemini"
    assert gemini["window"] == ""
    assert gemini["label"] == "配额"
    assert gemini["used_percent"] == pytest.approx(100.0 * (1 - 0.9688786))
    assert gemini["reset_epoch"] is not None
    assert gemini["exhausted"] is False
    assert state["calls"][-1] == "/v1internal:fetchAvailableModels"


async def test_antigravity_fetcher_fallback_failure_keeps_group_windows():
    state: dict = {}
    fetcher = AntigravityUsageFetcher(
        lambda: _async_return("tok"), transport=_ag_3p_only_transport(state)
    )
    result = await fetcher.fetch()
    assert [w["id"] for w in result["windows"]] == ["3p-5h"]


async def test_antigravity_fetcher_fallback_tolerates_malformed_models():
    state: dict = {}
    fetcher = AntigravityUsageFetcher(
        lambda: _async_return("tok"),
        transport=_ag_3p_only_transport(state, {"models": ["gemini-3-flash"]}),
    )
    result = await fetcher.fetch()
    assert [w["id"] for w in result["windows"]] == ["3p-5h"]


async def test_antigravity_fetcher_skips_fallback_when_gemini_group_present():
    state: dict = {}
    fetcher = AntigravityUsageFetcher(
        lambda: _async_return("tok"), transport=_ag_transport(state)
    )
    result = await fetcher.fetch()
    assert "gemini-5h" in {w["id"] for w in result["windows"]}
    assert "/v1internal:fetchAvailableModels" not in state["calls"]


async def test_antigravity_fetcher_tolerates_missing_group_and_window():
    """上游缺 displayName / window / bucketId：group 与 window 置空，label 退回「配额」."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(":loadCodeAssist"):
            return httpx.Response(200, json={"cloudaicompanionProject": "p"})
        return httpx.Response(
            200, json={"groups": [{"buckets": [{"remainingFraction": 0.6}]}]}
        )

    fetcher = AntigravityUsageFetcher(
        lambda: _async_return("tok"), transport=httpx.MockTransport(handler)
    )
    result = await fetcher.fetch()
    assert result["plan"] is None
    assert result["windows"] == [
        {
            "id": "配额",
            "label": "配额",
            "window": "",
            "group": "",
            "used_percent": 40.0,
            "reset_epoch": None,
            "exhausted": False,
        }
    ]


async def test_antigravity_fetcher_403_gate():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={})

    fetcher = AntigravityUsageFetcher(
        lambda: _async_return("tok"), transport=httpx.MockTransport(handler)
    )
    with pytest.raises(SubscriptionError, match="403"):
        await fetcher.fetch()


async def test_antigravity_fetcher_invalid_credentials_token():
    async def bad_token() -> str:
        raise TokenAcquireError.with_kind(
            "Google refresh_token 已失效",
            kind=TokenErrorKind.INVALID_CREDENTIALS,
            needs_reauth=True,
        )

    fetcher = AntigravityUsageFetcher(
        bad_token, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))
    )
    with pytest.raises(SubscriptionError, match="重新登录"):
        await fetcher.fetch()


async def _async_return(value: str) -> str:
    return value


# ── 聚合服务 ─────────────────────────────────────────────────


class _FakeFetcher:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result = result or {"plan": "Fake", "windows": []}
        self.error = error
        self.calls = 0

    async def fetch(self) -> dict:
        self.calls += 1
        if self.error:
            raise self.error
        return dict(self.result)


async def test_service_ttl_cache_and_claude_waiting():
    glm = _FakeFetcher({"plan": "Pro", "windows": []})
    ag = _FakeFetcher(None)
    service = SubscriptionStatusService(
        config=None, router=None, zhipu_fetcher=glm, antigravity_fetcher=ag
    )
    status = await service.get_status()
    keys = [v["key"] for v in status["vendors"]]
    assert keys == ["claude", "glm", "antigravity"]
    assert status["vendors"][0]["status"] == "waiting"  # 无被动快照
    assert status["vendors"][1]["plan"] == "Pro"

    await service.get_status()
    assert glm.calls == 1 and ag.calls == 1  # TTL 内命中缓存

    capture_anthropic_ratelimit(_UNIFIED_HEADERS)
    status = await service.get_status()
    claude = status["vendors"][0]
    assert claude["status"] == "allowed"
    assert [w["id"] for w in claude["windows"]] == ["5h", "weekly"]
    assert [w["window"] for w in claude["windows"]] == ["5h", "weekly"]


async def test_service_error_isolation():
    glm = _FakeFetcher(error=SubscriptionError("HTTP 429"))
    ag = _FakeFetcher({"plan": "Google AI Ultra", "windows": []})
    service = SubscriptionStatusService(
        config=None, router=None, zhipu_fetcher=glm, antigravity_fetcher=ag
    )
    status = await service.get_status()
    glm_entry, ag_entry = status["vendors"][1], status["vendors"][2]
    assert glm_entry["status"] == "error" and glm_entry["error"] == "HTTP 429"
    assert ag_entry["plan"] == "Google AI Ultra"

    # 错误同样入缓存：TTL 内不重试（防刷新风暴打未文档化端点）
    await service.get_status()
    assert glm.calls == 1


async def test_service_not_configured():
    service = SubscriptionStatusService(config=None, router=None)
    status = await service.get_status()
    assert status["vendors"][1]["status"] == "not_configured"
    assert status["vendors"][2]["status"] == "not_configured"


# ── 端点 ─────────────────────────────────────────────────────


def _minimal_app() -> TestClient:
    config = ProxyConfig(
        primary={"enabled": False},
        fallback={"enabled": True},
        database={"path": "/tmp/test-coding-proxy-subscriptions.db"},
    )
    return TestClient(create_app(config))


def test_subscriptions_endpoint_minimal_app():
    with _minimal_app() as client:
        resp = client.get("/api/dashboard/subscriptions")
        assert resp.status_code == 200
        vendors = resp.json()["vendors"]
        keys = [v["key"] for v in vendors]
        assert keys == ["claude", "glm", "antigravity"]
        assert vendors[0]["status"] == "waiting"
        assert vendors[1]["status"] == "not_configured"
        assert vendors[2]["status"] == "not_configured"


def test_subscriptions_endpoint_reflects_passive_snapshot():
    with _minimal_app() as client:
        capture_anthropic_ratelimit(_UNIFIED_HEADERS)
        resp = client.get("/api/dashboard/subscriptions")
        claude = resp.json()["vendors"][0]
        assert claude["windows"][0]["used_percent"] == pytest.approx(42.0)
        assert claude["windows"][0]["reset_epoch"] == 1731750000


# ── 按需探测策略：闲置不探 / 活跃节流 / force / 失败退避 ─────


def _service(
    glm: _FakeFetcher, ag: _FakeFetcher, ttl: float = 0.0
) -> SubscriptionStatusService:
    return SubscriptionStatusService(
        config=None,
        router=None,
        zhipu_fetcher=glm,
        antigravity_fetcher=ag,
        ttl_seconds=ttl,
    )


async def test_idle_vendor_is_never_reprobed():
    """探测过一次后供应商无流量：Dashboard 再怎么读都不打上游（含多页签）."""
    glm, ag = _FakeFetcher(), _FakeFetcher()
    service = _service(glm, ag)
    first = await service.get_status()
    assert glm.calls == 1 and ag.calls == 1
    assert first["vendors"][1]["updated_at"] > 0
    for _ in range(5):
        await service.get_status()
    assert glm.calls == 1 and ag.calls == 1


async def test_active_vendor_reprobed_after_interval_only():
    """有流量：距上次探测 ≥ ttl 才重探；ttl 内仍走缓存；无流量的一家不动."""
    glm, ag = _FakeFetcher(), _FakeFetcher()
    service = _service(glm, ag, ttl=60.0)
    await service.get_status()
    mark_vendor_active("antigravity")
    # 节流窗口内：活跃也不重探
    await service.get_status()
    assert ag.calls == 1
    service._ttl = 0.0  # 模拟节流窗口已过
    await service.get_status()
    assert ag.calls == 2 and glm.calls == 1  # glm 闲置，不跟随
    # GLM 的活动信号 key 是 vendor 名 zhipu，不是条目 key glm
    mark_vendor_active("zhipu")
    service._ttl = 0.0
    await service.get_status()
    assert glm.calls == 2 and ag.calls == 2
    # 活动早于上次探测 → 又回到闲置
    service._ttl = 60.0
    await service.get_status()
    assert ag.calls == 2 and glm.calls == 2


async def test_force_reprobes_only_named_vendors():
    glm, ag = _FakeFetcher(), _FakeFetcher()
    service = _service(glm, ag, ttl=3600.0)
    await service.get_status()
    await service.get_status({"antigravity"})
    assert ag.calls == 2 and glm.calls == 1
    await service.get_status({"glm", "antigravity"})
    assert glm.calls == 2 and ag.calls == 3


async def test_error_backoff_ladder(monkeypatch: pytest.MonkeyPatch):
    """连续失败按阶梯退避（120/300/900/3600 封顶），成功后清零；force 可提前重试."""
    import coding.proxy.server.subscription_status as mod

    monkeypatch.setattr(mod, "_ERROR_BACKOFF", (10.0, 20.0, 30.0))
    glm = _FakeFetcher(error=SubscriptionError("HTTP 403"))
    ag = _FakeFetcher()
    service = _service(glm, ag, ttl=3600.0)
    probed_at = time.monotonic()
    entry = (await service.get_status())["vendors"][1]
    assert entry["status"] == "error"
    # 第一次失败后 5s：未到 10s 阶梯，不重试
    service._cache["glm"] = (probed_at - 5.0, entry, 1)
    await service.get_status()
    assert glm.calls == 1
    # 15s：超过第一阶 → 重试，失败计数 +1
    service._cache["glm"] = (probed_at - 15.0, entry, 1)
    await service.get_status()
    assert glm.calls == 2
    # 第二阶 20s 未到
    service._cache["glm"] = (probed_at - 15.0, entry, 2)
    await service.get_status()
    assert glm.calls == 2
    service._cache["glm"] = (probed_at - 25.0, entry, 2)
    await service.get_status()
    assert glm.calls == 3
    # 第三阶之后封顶 30s
    service._cache["glm"] = (probed_at - 25.0, entry, 9)
    await service.get_status()
    assert glm.calls == 3
    service._cache["glm"] = (probed_at - 35.0, entry, 9)
    await service.get_status()
    assert glm.calls == 4
    # 恢复成功 → 计数清零
    glm.error = None
    service._cache["glm"] = (probed_at - 35.0, entry, 1)
    status = await service.get_status()
    assert status["vendors"][1]["status"] == "ok" and glm.calls == 5


def test_subscriptions_endpoint_force_param():
    with _minimal_app() as client:
        base = client.get("/api/dashboard/subscriptions").json()["vendors"]
        forced = client.get(
            "/api/dashboard/subscriptions?force=glm,antigravity,bogus"
        ).json()
        assert [v["key"] for v in forced["vendors"]] == [v["key"] for v in base]
        assert client.get("/api/dashboard/subscriptions?force=").status_code == 200


# ── 活动信号：vendor 响应抵达打点 ────────────────────────────


async def test_vendor_activity_marked_on_success_only():
    """BaseVendor 透传链路：2xx 打点、4xx 不打点（anthropic 走 base，无需凭证）."""
    assert get_vendor_idle_seconds("anthropic") is None
    vendor = AnthropicVendor(AnthropicConfig(), FailoverConfig())
    vendor._client = httpx.AsyncClient(
        base_url="https://api.anthropic.com",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(401, json={"error": "bad"})
        ),
    )
    try:
        await vendor.send_message({"messages": []}, {"authorization": "Bearer x"})
        assert get_vendor_idle_seconds("anthropic") is None
        vendor._client = httpx.AsyncClient(
            base_url="https://api.anthropic.com",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"id": "m", "usage": {}})
            ),
        )
        await vendor.send_message({"messages": []}, {"authorization": "Bearer x"})
        assert get_vendor_idle_seconds("anthropic") < 1.0
        assert get_vendor_idle_seconds("glm") is None  # 不串行
    finally:
        await vendor.close()


# ── 畸形数值边界（NaN/Infinity） ────────────────────────────


def test_epoch_seconds_malformed_values():
    """NaN/Infinity/1e400 等畸形 reset 值不得抛异常，回落 None（窗口跳过倒计时）."""
    from coding.proxy.server.subscription_status import _epoch_seconds

    for bad in ("NaN", "Infinity", "-Infinity", "1e400", "nan", "inf", None, "", "x"):
        assert _epoch_seconds(bad) is None, bad


def test_unified_reset_malformed_values_tolerated():
    """被动链路 reset 头为 inf/nan 时解析为 None，不拖垮快照."""
    snap = parse_unified_ratelimit(
        {
            "anthropic-ratelimit-unified-5h-utilization": "0.5",
            "anthropic-ratelimit-unified-5h-reset": "Infinity",
        }
    )
    assert snap is not None
    assert snap.five_hour_percent == pytest.approx(50.0)
    assert snap.five_hour_reset_epoch is None
    # utilization 为 NaN 时窗口百分比解析为 None
    snap2 = parse_unified_ratelimit(
        {"anthropic-ratelimit-unified-7d-utilization": "NaN"}
    )
    assert snap2.seven_day_percent is None


async def test_zhipu_fetcher_malformed_reset_keeps_window():
    """GLM 畸形 reset 值只丢弃倒计时，不拖垮整家条目."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "level": "pro",
                    "limits": [
                        {
                            "type": "TOKENS_LIMIT",
                            "percentage": 40,
                            "unit": 3,
                            "number": 5,
                            "nextResetTime": "NaN",
                        }
                    ],
                }
            },
        )

    result = await _zhipu_fetcher(handler).fetch()
    assert result["plan"] == "Pro"
    assert result["windows"][0]["used_percent"] == pytest.approx(40.0)
    assert result["windows"][0]["reset_epoch"] is None


# ── Antigravity fetcher 回退构建 ─────────────────────────────


def test_antigravity_fallback_builder_from_token_store():
    """vendor 未进链路时，用 config + token store 合成独立 token manager."""
    from types import SimpleNamespace

    from coding.proxy.server.subscription_status import _build_antigravity_fetcher

    entry = SimpleNamespace(
        vendor="antigravity",
        enabled=True,
        client_id="",
        client_secret="",
        refresh_token="",
    )
    config = SimpleNamespace(vendors=[entry])
    store = SimpleNamespace(
        get=lambda key: (
            SimpleNamespace(refresh_token="1//abc", scope="")
            if key == "google"
            else SimpleNamespace(refresh_token="", scope="")
        )
    )
    fetcher = _build_antigravity_fetcher(None, config, store)
    assert isinstance(fetcher, AntigravityUsageFetcher)
    # 配额查询 host 默认对齐 gateway 漂移敏感默认值
    assert fetcher._quota_summary_url.startswith(
        "https://daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary"
    )

    # 回退路径按凭证可得性判定，不看 entry.enabled（resolver 会为未配置用户合成
    # enabled=False 默认条目，若按 enabled 门控，gateway 用户永远「未启用」）
    disabled = SimpleNamespace(**{**vars(entry), "enabled": False})
    disabled_fetcher = _build_antigravity_fetcher(
        None, SimpleNamespace(vendors=[disabled]), store
    )
    assert isinstance(disabled_fetcher, AntigravityUsageFetcher)
    # config.antigravity_gateway.base_url 覆写被尊重
    override_cfg = SimpleNamespace(
        vendors=[entry],
        antigravity_gateway=SimpleNamespace(
            base_url="https://cloudcode-pa.googleapis.com"
        ),
    )
    fetcher2 = _build_antigravity_fetcher(None, override_cfg, store)
    assert fetcher2._quota_summary_url.startswith(
        "https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary"
    )

    # token store 无凭证 → None
    empty_store = SimpleNamespace(
        get=lambda key: SimpleNamespace(refresh_token="", scope="")
    )
    assert _build_antigravity_fetcher(None, config, empty_store) is None
    # 缺 config/store 也 → None（仅 vendor 通道）
    assert _build_antigravity_fetcher(None, None, None) is None


def test_clamp_percent_nan_rejected_at_fetchers():
    """NaN/Infinity 百分比不进窗口（min/max 位置效应会伪造 100%，取值处拒绝）."""
    from coding.proxy.server.subscription_status import _is_finite_number

    assert not _is_finite_number(float("nan"))
    assert not _is_finite_number(float("inf"))
    assert _is_finite_number(0)
    assert _is_finite_number(100.5)
    assert not _is_finite_number("40")
    assert not _is_finite_number(None)


async def test_zhipu_nan_percentage_window_skipped():
    """GLM percentage=NaN 的窗口整体跳过，不显示伪造的 100%."""

    def handler(request: httpx.Request) -> httpx.Response:
        # 上游真实形态是 JSON 文本里的 NaN 字面量（json.loads 宽容解析为 nan；
        # httpx 的 json= 序列化拒绝 NaN，故用原始 content 模拟）
        return httpx.Response(
            200,
            content=(
                b'{"data": {"level": "pro", "limits": ['
                b'{"type": "TOKENS_LIMIT", "percentage": NaN, "unit": 3, "number": 5}'
                b"]}}"
            ),
            headers={"content-type": "application/json"},
        )

    result = await _zhipu_fetcher(handler).fetch()
    assert result["plan"] == "Pro"
    assert result["windows"] == []
