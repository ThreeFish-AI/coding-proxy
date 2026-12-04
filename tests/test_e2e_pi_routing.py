"""应用级集成测试：PI 客户端路由与 Dashboard 归因（非凭证门控的 e2e 替身）.

覆盖链路：HTTP UA 识别（client_category）→ 路由层凭证过滤（PI 跳过
Claude Code 订阅层）→ 用量记账（client_category 落库）→ Dashboard
Sessions / Timeline API 聚合输出。真实的 tests/e2e 包需要 Antigravity
凭证且只覆盖 antigravity 供应商协议，不覆盖本文件的四条链路。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from coding.proxy.config.schema import ProxyConfig
from coding.proxy.model.compat import CompatibilityDecision, CompatibilityStatus
from coding.proxy.model.vendor import UsageInfo, VendorCapabilities, VendorResponse
from coding.proxy.routing.tier import VendorTier
from coding.proxy.server.app import create_app
from coding.proxy.vendors.base import BaseVendor

_CC_HEADERS = {"User-Agent": "claude-cli/2.0.0 (claude code)", "x-api-key": "sk-test"}
_PI_HEADERS = {"User-Agent": "pi/1.7.0", "x-api-key": "sk-test"}


def _body(session_tag: str) -> dict:
    return {
        "model": "claude-sonnet-4-6",
        "max_tokens": 32,
        "metadata": {"user_id": f"sess-{session_tag}"},
        "messages": [{"role": "user", "content": f"hello {session_tag}"}],
    }


def _mock_vendor(name: str, *, requires_credentials: bool = False) -> BaseVendor:
    """构建可注入 executor 的 mock vendor（与单测工厂同口径）."""
    from contextlib import nullcontext

    from coding.proxy.vendors.base import CapabilityLossReason

    vendor = MagicMock(spec=BaseVendor)
    vendor.get_name.return_value = name
    vendor.requires_client_credentials = requires_credentials
    vendor.map_model.return_value = name + "-model"
    vendor.map_model_with_reason.return_value = (name + "-model", "pattern")
    caps = VendorCapabilities()
    vendor.get_capabilities.return_value = caps
    vendor.get_compatibility_profile.return_value = MagicMock()
    vendor.make_compatibility_decision.return_value = CompatibilityDecision(
        status=CompatibilityStatus.NATIVE
    )
    vendor.get_compat_trace.return_value = None

    def _supports_request(request_caps):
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
    vendor.should_trigger_failover.return_value = False
    vendor.track_in_flight = MagicMock(return_value=nullcontext())
    return vendor


@pytest.fixture
def app_client(tmp_path: object) -> TestClient:
    """真实 create_app（临时 DB + lifespan），仅替换 executor 的 tier 清单."""
    config = ProxyConfig(
        primary={"enabled": True},
        fallback={"enabled": True},
        database={
            "path": str(tmp_path / "usage.db"),
            "compat_state_path": str(tmp_path / "compat.db"),
        },
    )
    app = create_app(config)
    cred_vendor = _mock_vendor("anthropic", requires_credentials=True)
    zhipu = _mock_vendor("zhipu")
    tiers = [VendorTier(vendor=cred_vendor), VendorTier(vendor=zhipu)]
    # 切片赋值保持列表引用同一性，executor 立即可见（与热切换同口径）
    app.state.router._executor._tiers[:] = tiers
    with TestClient(app) as client:
        # 供测试断言上游命中
        client._mock_vendors = {"anthropic": cred_vendor, "zhipu": zhipu}  # noqa: SLF001
        yield client


# ── PI 路由过滤：HTTP 层 → executor ──────────────────────────────────────


def test_pi_request_skips_anthropic_tier(app_client: TestClient):
    """PI UA 请求直接路由到 zhipu，anthropic 凭证层零调用."""
    resp = app_client.post("/v1/messages", json=_body("pi"), headers=_PI_HEADERS)
    assert resp.status_code == 200
    vendors = app_client._mock_vendors  # noqa: SLF001
    vendors["anthropic"].send_message.assert_not_called()
    vendors["zhipu"].send_message.assert_called_once()


def test_cc_request_still_hits_anthropic_first(app_client: TestClient):
    """Claude Code UA 请求仍以 anthropic 层为链头（默认行为不回归）."""
    resp = app_client.post("/v1/messages", json=_body("cc"), headers=_CC_HEADERS)
    assert resp.status_code == 200
    vendors = app_client._mock_vendors  # noqa: SLF001
    vendors["anthropic"].send_message.assert_called_once()
    vendors["zhipu"].send_message.assert_not_called()


# ── 记账与 Dashboard 聚合：client_category 落库 → Sessions/Timeline ─────


def test_usage_rows_record_category_and_surface_in_apis(app_client: TestClient):
    """PI 与 CC 各发一次请求：usage_log 按 category 分行，API 聚合可见."""
    assert (
        app_client.post(
            "/v1/messages", json=_body("cc"), headers=_CC_HEADERS
        ).status_code
        == 200
    )
    assert (
        app_client.post(
            "/v1/messages", json=_body("pi"), headers=_PI_HEADERS
        ).status_code
        == 200
    )

    timeline = app_client.get("/api/dashboard/timeline?days=7").json()
    keys = {(r["vendor"], r["client_category"]) for r in timeline["rows"]}
    assert ("anthropic", "cc") in keys  # CC 请求仍归因 anthropic 订阅层
    assert ("zhipu", "pi") in keys  # PI 请求直接归因 zhipu
    # PI 不应在 anthropic 层留下任何记账行
    assert ("anthropic", "pi") not in keys

    sessions = app_client.get("/api/dashboard/sessions?hours=24&limit=50").json()
    by_category = {}
    for s in sessions["sessions"]:
        for cat in (s.get("client_categories") or "").split(","):
            if cat:
                by_category.setdefault(cat.strip(), []).append(s)
    assert "pi" in by_category
    pi_session = by_category["pi"][0]
    assert pi_session["vendors"] == "zhipu"
    assert pi_session["total_requests"] >= 1


def test_dashboard_html_contains_new_label_helpers(app_client: TestClient):
    """Dashboard 内联脚本携带 category 拆分标签与 PI 过滤逻辑（前端降级防线）."""
    html = app_client.get("/dashboard").text
    for needle in (
        "function formatVendorKeyLabel(",
        "function vendorKeyOf(",
        "function sessionVendorLabel(",
    ):
        assert needle in html
