"""供应商抽象基类 — 模板方法模式."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..model.constants import (  # noqa: F401
    PROXY_SKIP_HEADERS,
    RESPONSE_SANITIZE_SKIP_HEADERS,
)

# 从 model/ 模块正交导入所有类型、常量与工具函数，并 re-export 以保持向后兼容
from ..model.vendor import (  # noqa: F401
    CapabilityLossReason,
    CopilotExchangeDiagnostics,
    CopilotMisdirectedRequest,
    CopilotModelCatalog,
    NoCompatibleVendorError,
    RequestCapabilities,
    UsageInfo,
    VendorCapabilities,
    VendorResponse,
    decode_error_body,
    decode_json_body,
    extract_error_message,
    prompt_cached_tokens,
    sanitize_headers_for_synthetic_response,
    uncached_input_tokens,
)

# ── 废弃别名（向后兼容旧名称） ──────────────────────────
_decode_json_body = decode_json_body
_extract_error_message = extract_error_message
_sanitize_headers_for_synthetic_response = sanitize_headers_for_synthetic_response

from ..compat.canonical import (
    CanonicalRequest,
    CompatibilityDecision,
    CompatibilityProfile,
    CompatibilityStatus,
    CompatibilityTrace,
)
from ..compat.session_store import CompatSessionRecord
from ..config.schema import FailoverConfig
from .concurrency import ModelConcurrencyController

logger = logging.getLogger(__name__)


class BaseVendor(ABC):
    """供应商抽象基类，提供 HTTP 客户端管理和请求模板."""

    def __init__(
        self,
        base_url: str,
        timeout_ms: int,
        failover_config: FailoverConfig | None = None,
    ) -> None:
        self._base_url = base_url
        self._timeout_ms = timeout_ms
        self._failover_config = failover_config
        self._client: httpx.AsyncClient | None = None
        self._compat_trace: CompatibilityTrace | None = None
        self._compat_session_record: CompatSessionRecord | None = None
        # 默认 monitor 模式（仅计数不限流）；子类可覆盖为 limited 模式
        self._concurrency_controller = ModelConcurrencyController(None)

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=httpx.Timeout(self._timeout_ms / 1000.0),
            )
        return self._client

    @abstractmethod
    def get_name(self) -> str:
        """返回供应商名称（用于日志）."""

    @property
    def requires_client_credentials(self) -> bool:
        """是否依赖客户端自带凭证（如 Claude Code OAuth 登录态）.

        默认 False：供应商自带 API key / 自管 token，可承接任意客户端。
        透明代理型供应商（如 Anthropic 转发客户端请求头里的 OAuth token）
        应覆写为 True —— 未登录该客户端类别（如 PI）的流量不应路由到此层，
        否则必然失败并污染熔断/限速状态。
        """
        return False

    def map_model(self, model: str) -> str:
        """将请求模型名映射为供应商实际使用的模型名.

        默认实现为恒等映射（无转换）.
        有模型映射需求的供应商（如 Zhipu）应覆写此方法.
        """
        return model

    def map_model_with_reason(self, model: str) -> tuple[str, str]:
        """map_model 的带原因变体，返回 (target, reason).

        默认与 map_model 恒等，reason="vendor"（供应商自有解析语义，无
        default 回退概念）；经共享 ModelMapper 解析的供应商应覆写为真实
        命中原因（"exact" / "pattern" / "default"），供会话级模型覆盖的
        漂移告警区分等价映射与缺规则改写。
        """
        return self.map_model(model), "vendor"

    def supports_model(self, model: str) -> bool:
        """判定本 vendor 能否服务指定模型名（会话级模型绑定的门控依据）.

        默认按原生模型名前缀族判定（见 model_catalog.NATIVE_MODEL_PREFIXES）：
        本族前缀命中 → 支持；他族原生名（命中其他 vendor 的前缀族）→ 不支持；
        未知模型名（不在任何已知族）→ 宽容放行。默认实现只适合真透传
        vendor（如 anthropic）；经共享 ModelMapper 解析的 vendor（native 系、
        antigravity）必须覆写——其未知名走 default 回退静默改写而非透传，
        应对未知名返回 False 并要求显式 model_mapping 规则。
        """
        from .model_catalog import ALL_NATIVE_PREFIXES, NATIVE_MODEL_PREFIXES

        own = NATIVE_MODEL_PREFIXES.get(self.get_name(), ())
        if own and model.startswith(own):
            return True
        if model.startswith(ALL_NATIVE_PREFIXES):
            return False
        return True

    def get_capabilities(self) -> VendorCapabilities:
        """返回供应商能力声明.

        默认视为 Anthropic 兼容供应商。
        """
        return VendorCapabilities()

    def get_compatibility_profile(self) -> CompatibilityProfile:
        caps = self.get_capabilities()
        return CompatibilityProfile(
            thinking=self._compat_status_from_bool(caps.supports_thinking),
            tool_calling=self._compat_status_from_bool(caps.supports_tools),
            tool_streaming=CompatibilityStatus.SIMULATED
            if caps.supports_tools
            else CompatibilityStatus.UNSAFE,
            mcp_tools=CompatibilityStatus.UNKNOWN,
            images=self._compat_status_from_bool(caps.supports_images),
            metadata=self._compat_status_from_bool(caps.supports_metadata),
            json_output=CompatibilityStatus.UNKNOWN,
            usage_tokens=CompatibilityStatus.SIMULATED,
        )

    @staticmethod
    def _compat_status_from_bool(supported: bool) -> CompatibilityStatus:
        """将布尔能力映射为兼容性状态."""
        return CompatibilityStatus.NATIVE if supported else CompatibilityStatus.UNSAFE

    def make_compatibility_decision(
        self, request: CanonicalRequest
    ) -> CompatibilityDecision:
        profile = self.get_compatibility_profile()
        simulation_actions: list[str] = []
        unsupported: list[str] = []

        if (
            request.thinking.enabled
            and profile.thinking is CompatibilityStatus.SIMULATED
        ):
            simulation_actions.append("thinking_simulation")
        elif request.thinking.enabled and profile.thinking not in {
            CompatibilityStatus.NATIVE,
            CompatibilityStatus.SIMULATED,
        }:
            unsupported.append("thinking")

        if request.tool_names and profile.tool_calling is CompatibilityStatus.SIMULATED:
            simulation_actions.append("tool_calling_simulation")
        elif request.tool_names and profile.tool_calling not in {
            CompatibilityStatus.NATIVE,
            CompatibilityStatus.SIMULATED,
        }:
            unsupported.append("tools")

        if request.metadata and profile.metadata is CompatibilityStatus.SIMULATED:
            simulation_actions.append("metadata_projection")
        elif request.metadata and profile.metadata not in {
            CompatibilityStatus.NATIVE,
            CompatibilityStatus.SIMULATED,
        }:
            unsupported.append("metadata")

        if (
            request.supports_json_output
            and profile.json_output is CompatibilityStatus.SIMULATED
        ):
            simulation_actions.append("json_output_projection")
        elif request.supports_json_output and profile.json_output not in {
            CompatibilityStatus.NATIVE,
            CompatibilityStatus.SIMULATED,
        }:
            unsupported.append("response_format")

        if unsupported:
            return CompatibilityDecision(
                status=CompatibilityStatus.UNSAFE,
                simulation_actions=simulation_actions,
                unsupported_semantics=unsupported,
            )
        if simulation_actions:
            return CompatibilityDecision(
                status=CompatibilityStatus.SIMULATED,
                simulation_actions=simulation_actions,
            )
        return CompatibilityDecision(status=CompatibilityStatus.NATIVE)

    def set_compat_context(
        self,
        *,
        trace: CompatibilityTrace,
        session_record: CompatSessionRecord | None,
    ) -> None:
        self._compat_trace = trace
        self._compat_session_record = session_record

    def get_compat_trace(self) -> CompatibilityTrace | None:
        return self._compat_trace

    def supports_request(
        self,
        request_caps: RequestCapabilities,
    ) -> tuple[bool, list[CapabilityLossReason]]:
        """判断供应商是否能无损承接该请求."""
        vendor_caps = self.get_capabilities()
        reasons: list[CapabilityLossReason] = []

        if request_caps.has_tools and not vendor_caps.supports_tools:
            reasons.append(CapabilityLossReason.TOOLS)
        if request_caps.has_thinking and not vendor_caps.supports_thinking:
            reasons.append(CapabilityLossReason.THINKING)
        if request_caps.has_images and not vendor_caps.supports_images:
            reasons.append(CapabilityLossReason.IMAGES)
        if request_caps.has_metadata and not vendor_caps.supports_metadata:
            reasons.append(CapabilityLossReason.METADATA)
        if request_caps.has_tools and vendor_caps.emits_vendor_tool_events:
            reasons.append(CapabilityLossReason.VENDOR_TOOLS)

        return len(reasons) == 0, reasons

    @abstractmethod
    async def _prepare_request(
        self,
        request_body: dict[str, Any],
        headers: dict[str, str],
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """准备请求体和请求头，由子类实现差异化逻辑（支持异步操作）."""

    def _get_endpoint(self) -> str:
        """返回 API 端点路径（默认 /v1/messages）."""
        return "/v1/messages"

    # ── 响应处理钩子 ──────────────────────────────────────

    def _pre_send_check(
        self, request_body: dict[str, Any], headers: dict[str, str]
    ) -> None:
        """发送前检查钩子. 子类可覆写以实现快速失败（如缺少 API key）.

        默认实现为空操作（no-op）.
        """

    def _normalize_error_response(
        self,
        status_code: int,
        response: httpx.Response,
        vendor_resp: VendorResponse,
    ) -> VendorResponse:
        """错误响应归一化钩子. 子类可覆写以定制错误格式.

        默认实现直接返回原始 vendor_resp（无修改，透传行为）.
        """
        return vendor_resp

    # ── 生命周期钩子 ─────────────────────────────────────

    def _on_upstream_response(self, status_code: int, headers: Any) -> None:
        """上游响应抵达钩子（含错误状态码，流式在首 chunk 前触发）.

        子类可覆写做旁路信号采集（如 Anthropic 订阅用量 unified 头），
        实现必须自吞异常，绝不影响转发链路。
        """

    def _mark_activity(self, status_code: int) -> None:
        """上游成功抵达即打活动点（订阅状态按需探测依据，见 routing.subscription_signals）.

        延迟导入：本模块不得在顶部引 routing 包（routing 下的 tier、executor
        等模块在顶部导入 vendors.base，会成环）。
        """
        if status_code < 400:
            from ..routing.subscription_signals import mark_vendor_active

            mark_vendor_active(self.get_name())

    def _on_error_status(self, status_code: int) -> None:
        """响应错误状态码时的钩子（如 token 失效标记）."""

    def get_diagnostics(self) -> dict[str, Any]:
        """返回供应商运行时诊断信息."""
        diagnostics: dict[str, Any] = {}
        if self._compat_trace is not None:
            diagnostics["compat"] = self._compat_trace.to_dict()
        concurrency = self._concurrency_controller.get_diagnostics()
        if concurrency:
            diagnostics["concurrency"] = concurrency
        return diagnostics

    def track_in_flight(self, mapped_model: str):
        """返回用于追踪在途请求的异步上下文管理器.

        空 model name 时返回 no-op context（防御性处理）。
        """
        if not mapped_model:
            from contextlib import nullcontext

            return nullcontext()
        return self._concurrency_controller.track(mapped_model)

    def update_concurrency(self, model: str, limit: int) -> None:
        """运行时更新指定模型的并发限制.

        默认实现委托给 ``_concurrency_controller.set_limit``。
        monitor 模式下抛 ``ValueError``。
        """
        self._concurrency_controller.set_limit(model, limit)

    def should_trigger_failover(
        self, status_code: int, body: dict[str, Any] | None
    ) -> bool:
        """基于 FailoverConfig 的通用故障转移判断.

        无 failover_config 时返回 False（终端供应商默认行为）.
        """
        if self._failover_config is None:
            return False
        if status_code not in self._failover_config.status_codes:
            return False
        if body and "error" in body:
            error = body["error"]
            error_type = error.get("type", "")
            # 响应体为空时执行器传进来的是 "message": None
            error_message = str(error.get("message") or "").lower()
            if error_type in self._failover_config.error_types:
                return True
            for pattern in self._failover_config.error_message_patterns:
                if pattern.lower() in error_message:
                    return True
        # 429/500/503/529 即使无法解析 body 也触发故障转移
        return status_code in (429, 500, 503, 529)

    async def check_health(self) -> bool:
        """检查供应商健康状态（轻量级探测）.

        默认实现返回 True（假定健康）。
        子类可覆写以实现低成本的认证层检查。
        """
        return True

    async def send_message_stream(
        self,
        request_body: dict[str, Any],
        headers: dict[str, str],
    ) -> AsyncIterator[bytes]:
        """发送消息并返回 SSE 字节流."""
        self._pre_send_check(request_body, headers)
        body, prepared_headers = await self._prepare_request(request_body, headers)
        client = self._get_client()
        endpoint = self._get_endpoint()

        async with client.stream(
            "POST",
            endpoint,
            json=body,
            headers=prepared_headers,
        ) as response:
            self._on_upstream_response(response.status_code, response.headers)
            self._mark_activity(response.status_code)
            if response.status_code >= 400:
                self._on_error_status(response.status_code)
                error_body = await response.aread()
                logger.warning(
                    "%s stream error: status=%d body=%s",
                    self.get_name(),
                    response.status_code,
                    decode_error_body(error_body),
                )
                raise httpx.HTTPStatusError(
                    f"{self.get_name()} API error: {response.status_code}",
                    request=response.request,
                    response=httpx.Response(
                        response.status_code,
                        content=error_body,
                        headers=_sanitize_headers_for_synthetic_response(
                            response.headers
                        ),
                        request=response.request,
                    ),
                )
            async for chunk in response.aiter_bytes():
                yield chunk

    async def send_message(
        self,
        request_body: dict[str, Any],
        headers: dict[str, str],
    ) -> VendorResponse:
        """发送非流式消息请求."""
        self._pre_send_check(request_body, headers)
        body, prepared_headers = await self._prepare_request(request_body, headers)
        client = self._get_client()
        endpoint = self._get_endpoint()

        response = await client.post(
            endpoint,
            json=body,
            headers=prepared_headers,
        )
        self._on_upstream_response(response.status_code, response.headers)
        self._mark_activity(response.status_code)

        raw_content = response.content
        resp_body = _decode_json_body(response)

        if response.status_code >= 400:
            self._on_error_status(response.status_code)
            vendor_resp = VendorResponse(
                status_code=response.status_code,
                raw_body=raw_content,
                error_type=resp_body.get("error", {}).get("type")
                if isinstance(resp_body, dict)
                and isinstance(resp_body.get("error"), dict)
                else None,
                error_message=_extract_error_message(response, resp_body),
                response_headers=dict(response.headers),
            )
            return self._normalize_error_response(
                response.status_code, response, vendor_resp
            )

        usage = resp_body.get("usage") if isinstance(resp_body, dict) else None
        usage = usage if isinstance(usage, dict) else {}  # 上游可能写成 null
        input_tokens = usage.get("input_tokens", 0)
        cache_read = usage.get("cache_read_input_tokens", 0)
        if not input_tokens:  # 只有 prompt_tokens：它含缓存，和流式一样扣掉
            cache_read = prompt_cached_tokens(usage)
            input_tokens = uncached_input_tokens(usage.get("prompt_tokens"), cache_read)
        return VendorResponse(
            status_code=response.status_code,
            raw_body=raw_content,
            usage=UsageInfo(
                input_tokens=input_tokens,
                output_tokens=usage.get("output_tokens", 0)
                or usage.get("completion_tokens", 0),
                cache_creation_tokens=usage.get("cache_creation_input_tokens", 0),
                cache_read_tokens=cache_read,
                request_id=resp_body.get("id", "")
                if isinstance(resp_body, dict)
                else "",
            ),
            model_served=resp_body.get("model")
            if isinstance(resp_body, dict)
            else None,
        )

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()


# ═══════════════════════════════════════════════════════════════
# 向后兼容别名（v2 移除）
# ═══════════════════════════════════════════════════════════════

BaseBackend = BaseVendor
NoCompatibleBackendError = NoCompatibleVendorError
