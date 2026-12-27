"""路由注册 — 将 FastAPI 路由端点按职责分组注册到 app 实例."""

from __future__ import annotations

import json
import logging
import traceback
from typing import Any

import httpx
from fastapi import Request, Response
from fastapi.responses import RedirectResponse, StreamingResponse

from ..config.vendors import is_valid_concurrency
from ..vendors.base import NoCompatibleVendorError

# 向后兼容别名
NoCompatibleBackendError = NoCompatibleVendorError  # noqa: F401  (deprecated)
from ..vendors.token_manager import TokenAcquireError
from .config_routes import in_flight
from .responses import (
    extract_stream_http_error,
    json_error_response,
    stream_error_event,
)

logger = logging.getLogger(__name__)


def _log_unexpected(scope: str, exc: BaseException) -> None:
    """记录未预期异常：类型 + 堆栈帧，不含 ``str(exc)``（I2）.

    供应商请求头构建失败等异常的消息体会携带密钥明文（如非法 header value 的
    bytes repr），只记类型与调用栈即可定位，不落异常消息。
    """
    logger.error(
        "%s 未预期异常: %s\n%s",
        scope,
        type(exc).__name__,
        "".join(traceback.format_tb(exc.__traceback__)),
    )


async def _stream_proxy(router: Any, body: dict, headers: dict) -> Any:
    """流式代理生成器."""
    try:
        async for chunk, vendor_name in router.route_stream(body, headers):
            yield chunk
    except NoCompatibleVendorError as exc:
        yield (
            "event: error\n"
            f"data: {json.dumps({'type': 'error', 'error': {'type': 'invalid_request_error', 'message': str(exc), 'details': exc.reasons}}, ensure_ascii=False)}\n\n"
        ).encode()
    except TokenAcquireError as exc:
        yield (
            "event: error\n"
            f"data: {json.dumps({'type': 'error', 'error': {'type': 'authentication_error', 'message': str(exc)}}, ensure_ascii=False)}\n\n"
        ).encode()
    except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError) as exc:
        yield stream_error_event("api_error", f"上游不可达: {exc}")
    except httpx.HTTPStatusError as exc:
        error_type, message = extract_stream_http_error(exc)
        yield stream_error_event(error_type, message)
    except Exception as exc:
        _log_unexpected("_stream_proxy", exc)
        yield stream_error_event(
            "api_error",
            f"内部错误: {type(exc).__name__}",
        )


def register_core_routes(app: Any, router: Any) -> None:
    """注册核心 API 路由：消息代理与 Token 计数."""

    @app.post("/v1/messages")
    async def messages(request: Request) -> Response:
        """Anthropic Messages API 代理端点."""
        body = await request.json()
        headers = dict(request.headers)
        is_streaming = body.get("stream", False)

        if is_streaming:
            return StreamingResponse(
                _stream_proxy(router, body, headers),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
            )

        try:
            resp = await router.route_message(body, headers)
        except NoCompatibleVendorError as exc:
            return json_error_response(
                400,
                error_type="invalid_request_error",
                message=str(exc),
                details=exc.reasons,
            )
        except TokenAcquireError as exc:
            return json_error_response(
                503, error_type="authentication_error", message=str(exc)
            )
        except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError) as exc:
            return json_error_response(
                502, error_type="api_error", message=f"上游不可达: {exc}"
            )
        except Exception as exc:
            _log_unexpected("messages() 非流式路径", exc)
            return json_error_response(
                500, error_type="api_error", message=f"内部错误: {type(exc).__name__}"
            )

        # 对上游返回的非标准错误格式输出诊断日志（如 Zhipu 使用 code 而非 type）
        if resp.status_code >= 500 and resp.raw_body:
            try:
                payload = json.loads(resp.raw_body)
                if isinstance(payload, dict) and "error" in payload:
                    err = payload["error"]
                    if isinstance(err, dict) and "type" not in err and "code" in err:
                        logger.debug(
                            "检测到非标准上游错误格式（含 code 非 type）: vendor_error=%s",
                            json.dumps(err, ensure_ascii=False)[:200],
                        )
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass

        return Response(
            content=resp.raw_body or b"{}",
            status_code=resp.status_code,
            media_type="application/json",
        )

    @app.post("/v1/messages/count_tokens")
    async def count_tokens(request: Request) -> Response:
        """Token 计数 API 透传 — 使用主供应商转发.

        支持所有提供 Anthropic 兼容端点的供应商（anthropic, zhipu 等）。
        """
        from .factory import _find_count_tokens_vendor

        target_vendor = _find_count_tokens_vendor(router)
        if target_vendor is None:
            return Response(
                content=b'{"error":{"type":"not_implemented","message":"no available vendor for count_tokens"}}',
                status_code=501,
                media_type="application/json",
            )

        body = await request.json()
        headers = dict(request.headers)

        # count_tokens 绕过 executor 直接调用 vendor，此处通过内容感知推断源供应商
        # 后触发对应的 source→target 通道，使兼容性处理与 /v1/messages 保持一致。
        from ..convert.vendor_channels import (
            get_transition_channel,
            infer_source_vendor_from_body,
        )

        source = infer_source_vendor_from_body(body)
        if source:
            target_name = target_vendor.get_name()
            channel_fn = get_transition_channel(source, target_name)
            if channel_fn is not None:
                body, adaptations = channel_fn(body)
                if adaptations:
                    logger.debug(
                        "count_tokens channel %s → %s: %s",
                        source,
                        target_name,
                        ", ".join(adaptations),
                    )

        prepared_body, prepared_headers = await target_vendor._prepare_request(
            body, headers
        )

        client = target_vendor._get_client()
        url = "/v1/messages/count_tokens"
        if request.query_params:
            url = f"{url}?{request.query_params}"

        try:
            response = await client.post(
                url, json=prepared_body, headers=prepared_headers
            )
            return Response(
                content=response.content,
                status_code=response.status_code,
                media_type="application/json",
            )
        except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError) as exc:
            logger.warning("count_tokens proxy failed: %s", exc)
            return Response(
                content=b'{"error":{"type":"api_error","message":"count_tokens upstream unreachable"}}',
                status_code=502,
                media_type="application/json",
            )


def register_health_routes(app: Any) -> None:
    """注册健康检查与连通性探测路由."""

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.head("/")
    async def root_head() -> Response:
        """根路径连通性探测 — Claude Code 在建连前发送 HEAD / 作为 health probe."""
        return Response(status_code=200)

    @app.get("/")
    async def root_get() -> RedirectResponse:
        """GET / 重定向到 Dashboard."""
        return RedirectResponse(url="/dashboard", status_code=307)


def register_status_route(app: Any, router: Any) -> None:
    """注册状态查询路由."""

    @app.get("/api/status")
    async def status(request: Request) -> dict:
        result: dict[str, Any] = {"tiers": [], "in_flight": in_flight(request.app)}
        for tier in router.tiers:
            info: dict[str, Any] = {"name": tier.name}
            if tier.circuit_breaker:
                info["circuit_breaker"] = tier.circuit_breaker.get_info()
            if tier.quota_guard and tier.quota_guard.enabled:
                info["quota_guard"] = tier.quota_guard.get_info()
            if tier.weekly_quota_guard and tier.weekly_quota_guard.enabled:
                info["weekly_quota_guard"] = tier.weekly_quota_guard.get_info()
            info["rate_limit"] = tier.get_rate_limit_info()
            diagnostics = tier.vendor.get_diagnostics()
            if diagnostics:
                info["diagnostics"] = diagnostics
            result["tiers"].append(info)
        # 透传通道不在路由链里，单列：tiers 还被排序 / 重置等按 tier 名消费
        passthrough: list[dict[str, Any]] = []
        gateway = getattr(app.state, "antigravity_handler", None)
        if gateway is not None:
            from ..antigravity_gateway.handler import VENDOR_LABEL

            diagnostics = gateway.get_diagnostics()
            if diagnostics:
                passthrough.append({"name": VENDOR_LABEL, "diagnostics": diagnostics})
        result["passthrough"] = passthrough
        result["bindable_models"] = router.get_bindable_models()
        return result


def _persist_concurrency(
    app: Any, vendor_type: str, model: str, limit: int
) -> dict[str, Any]:
    """并行度写穿到 config.db 的 vendors section（#285）；不可写时只改内存."""
    from .runtime_config import RuntimeConfigNotPersisted, persist_concurrency

    try:
        revision = persist_concurrency(app, vendor_type, model, limit)
    except RuntimeConfigNotPersisted as exc:
        logger.warning("concurrency write-through skipped: %s", exc.reason)
        return {"persisted": False, "persist_error": exc.reason}
    return {"persisted": True, "vendors_revision": revision}


def register_concurrency_route(app: Any, router: Any) -> None:
    """注册运行时并发限制调整路由（同时写穿 config.db，重启后保持）."""

    @app.put("/api/concurrency")
    async def update_concurrency(request: Request) -> Response:
        try:
            body = await request.json()
        except Exception:
            return json_error_response(
                400, error_type="invalid_request_error", message="body must be JSON"
            )
        if not isinstance(body, dict):
            return json_error_response(
                400,
                error_type="invalid_request_error",
                message="body must be a JSON object",
            )
        tier_name = body.get("tier")
        model = body.get("model")
        limit = body.get("limit")
        names = (tier_name, model)
        if limit is None or not all(isinstance(n, str) and n for n in names):
            return json_error_response(
                400,
                error_type="invalid_request_error",
                message="requires tier, model, limit",
            )
        if not is_valid_concurrency(limit):
            return json_error_response(
                400,
                error_type="invalid_request_error",
                message="limit must be an integer between 1 and 20",
            )
        for tier in router.tiers:
            if tier.name == tier_name:
                vendor = tier.vendor
                if (denied := _require_runtime_write(request.app, request)) is not None:
                    return denied
                try:
                    vendor.update_concurrency(model, limit)
                except ValueError as exc:
                    return json_error_response(
                        422,
                        error_type="invalid_request_error",
                        message=str(exc),
                    )
                except AttributeError as exc:
                    return json_error_response(
                        400, error_type="invalid_request_error", message=str(exc)
                    )
                return Response(
                    content=json.dumps(
                        {
                            "ok": True,
                            "tier": tier_name,
                            "model": model,
                            "limit": limit,
                            **_persist_concurrency(
                                request.app, tier_name, model, limit
                            ),
                        },
                        ensure_ascii=False,
                    ).encode(),
                    status_code=200,
                    media_type="application/json",
                )
        return json_error_response(
            404, error_type="not_found", message=f"tier '{tier_name}' not found"
        )


def register_copilot_routes(app: Any, router: Any) -> None:
    """注册 Copilot 诊断与模型探测路由."""
    from .factory import _find_copilot_vendor

    @app.get("/api/copilot/diagnostics")
    async def copilot_diagnostics() -> Response:
        """返回 Copilot 认证与交换链路的脱敏诊断信息."""
        vendor = _find_copilot_vendor(router)
        if vendor is None:
            return json_error_response(
                404, error_type="not_found", message="copilot vendor not enabled"
            )
        return Response(
            content=json.dumps(vendor.get_diagnostics(), ensure_ascii=False).encode(),
            status_code=200,
            media_type="application/json",
        )

    @app.get("/api/copilot/models")
    async def copilot_models() -> Response:
        """按需探测当前 Copilot 会话可见模型列表."""
        vendor = _find_copilot_vendor(router)
        if vendor is None:
            return json_error_response(
                404, error_type="not_found", message="copilot vendor not enabled"
            )
        try:
            probe = await vendor.probe_models()
        except TokenAcquireError as exc:
            return json_error_response(
                503, error_type="authentication_error", message=str(exc)
            )
        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            return json_error_response(
                502,
                error_type="api_error",
                message=f"copilot models probe failed: {exc}",
            )
        return Response(
            content=json.dumps(probe, ensure_ascii=False).encode(),
            status_code=200 if probe.get("probe_status") == "ok" else 502,
            media_type="application/json",
        )


def register_admin_routes(app: Any, router: Any) -> None:
    """注册管理操作路由（重置等）."""

    @app.post("/api/reset")
    async def reset_circuit(request: Request) -> Response:
        """重置所有层级的熔断器/配额守卫/rate limit.

        可选 JSON body ``{"vendors": ["v1", "v2", ...]}`` 支持运行时重排序：
        - 单个 vendor → 提升至最高优先级，其余保持相对顺序
        - 多个 vendor → 替换整个 N-tier 链路顺序（需覆盖所有 vendor）
        """
        # 解析可选 body
        vendor_names: list[str] | None = None
        try:
            body = await request.json()
            if isinstance(body, dict):
                raw = body.get("vendors")
                if isinstance(raw, list) and raw:
                    vendor_names = [str(v) for v in raw]
        except Exception:
            # 无 body 或非 JSON → 仅 reset（向后兼容）
            pass

        # 重排序（如果指定）：与 /api/tier-order 同样写穿到 config.db 的 tiers
        persisted: dict[str, Any] = {}
        if vendor_names is not None:
            names = (
                [vendor_names[0]]
                + [n for n in router.get_vendor_names() if n != vendor_names[0]]
                if len(vendor_names) == 1
                else vendor_names
            )
            if (invalid := _validate_tier_order(router, names)) is not None:
                return json_error_response(
                    400, error_type="invalid_request_error", message=invalid
                )
            if (denied := _require_runtime_write(request.app, request)) is not None:
                return denied
            persisted = _persist_tier_order(request.app, names)
            if len(vendor_names) == 1:
                router.promote_vendor(vendor_names[0])
            else:
                router.reorder_tiers(vendor_names)

        # 全量 reset
        for tier in router.tiers:
            if tier.circuit_breaker:
                tier.circuit_breaker.reset()
            if tier.quota_guard:
                tier.quota_guard.reset()
            if tier.weekly_quota_guard:
                tier.weekly_quota_guard.reset()
            tier.reset_rate_limit()

        result: dict[str, Any] = {"status": "ok"}
        if vendor_names is not None:
            result["tier_order"] = router.get_vendor_names()
            result.update(persisted)

        return Response(
            content=json.dumps(result, ensure_ascii=False).encode(),
            status_code=200,
            media_type="application/json",
        )


def _validate_tier_order(router: Any, vendor_names: list[str]) -> str | None:
    """与 ``router.reorder_tiers`` 同款校验（重复 / 未知 / 未覆盖），只校验不改顺序."""
    try:
        order = list(router.get_vendor_names())
        if len(vendor_names) != len(set(vendor_names)):
            seen: set[str] = set()
            dups = [n for n in vendor_names if n in seen or seen.add(n)]  # type: ignore[func-returns-value]
            raise ValueError(f"vendor 名称重复: {', '.join(dups)}")
        unknown = [n for n in vendor_names if n not in order]
        if unknown:
            raise ValueError(
                f"未知 vendor: {', '.join(unknown)}; 可用: {', '.join(sorted(order))}"
            )
        missing = set(order) - set(vendor_names)
        if missing:
            raise ValueError(f"缺少 vendor: {', '.join(sorted(missing))}")
    except ValueError as exc:
        return str(exc)
    return None


def _require_runtime_write(app: Any, request: Request) -> Response | None:
    """运行时调整现在会写穿到 config.db：远程管理面（#287）要求 admin token.

    本机 loopback 访问沿用旧行为（无 token 也可写），与 ``/api/config`` 的口径不同：
    这两个入口同时也是 CLI ``coding reset -v`` 的路径，不宜强制 token。
    """
    from .config_routes import _configured_token
    from .security import RemoteAdminDenied, admin_surface_level, admin_token_matches

    try:
        level = admin_surface_level(request.scope, app)
    except RemoteAdminDenied as exc:
        return json_error_response(403, error_type="forbidden", message=str(exc))
    if level == "token":
        provided = request.headers.get("X-Coding-Proxy-Admin")
        if not (provided and admin_token_matches(provided, _configured_token())):
            return json_error_response(
                401, error_type="admin_token_required", message="admin token required"
            )
    return None


def _persist_tier_order(app: Any, vendor_names: list[str]) -> dict[str, Any]:
    """写穿 tiers；不可写时退回只改内存，并在响应里说明."""
    from .runtime_config import RuntimeConfigNotPersisted, persist_tier_order

    try:
        revision = persist_tier_order(app, vendor_names)
    except RuntimeConfigNotPersisted as exc:
        logger.warning("tier order write-through skipped: %s", exc.reason)
        return {"persisted": False, "persist_error": exc.reason}
    return {"persisted": True, "tiers_revision": revision}


def register_tier_order_route(app: Any, router: Any) -> None:
    """注册运行时 N-tier 链路顺序调整路由（纯重排序，不重置熔断器/配额守卫）.

    顺序同时写穿到 config.db 的 ``tiers`` section（#285），重启后保持。
    """

    @app.put("/api/tier-order")
    async def update_tier_order(request: Request) -> Response:
        app = request.app
        """替换整个 N-tier 链路顺序.

        JSON body: ``{"vendors": ["v1", "v2", ...]}``（需覆盖所有当前启用的 vendor）。
        与 ``/api/reset`` 的重排序语义一致，但**不会**重置熔断器/配额守卫/rate limit，
        以保留当日用量统计（供 Web 拖拽调整优先级使用）。
        """
        try:
            body = await request.json()
        except Exception:
            return json_error_response(
                400, error_type="invalid_request_error", message="body must be JSON"
            )
        if not isinstance(body, dict):
            return json_error_response(
                400,
                error_type="invalid_request_error",
                message="body must be a JSON object",
            )
        raw = body.get("vendors")
        if not isinstance(raw, list) or not raw:
            return json_error_response(
                400,
                error_type="invalid_request_error",
                message="requires non-empty 'vendors' list",
            )
        vendor_names = [str(v) for v in raw]
        # 先校验再写穿：存储拒绝时运行时顺序不动（UI 据非 2xx 回滚到服务端顺序）
        if (invalid := _validate_tier_order(router, vendor_names)) is not None:
            return json_error_response(
                400, error_type="invalid_request_error", message=invalid
            )
        if (denied := _require_runtime_write(app, request)) is not None:
            return denied
        persisted = _persist_tier_order(app, vendor_names)
        router.reorder_tiers(vendor_names)
        return Response(
            content=json.dumps(
                {
                    "ok": True,
                    "tier_order": router.get_vendor_names(),
                    **persisted,
                },
                ensure_ascii=False,
            ).encode(),
            status_code=200,
            media_type="application/json",
        )


# Model Bind 由路由链的 _RouteExecutor 消费；只有走 /v1/messages 的客户端类别生效，
# 透传通道（antigravity gateway / native api）的会话绑定是静默 no-op（#327）
BINDABLE_CLIENT_CATEGORIES: frozenset[str] = frozenset({"cc", "pi"})


def register_session_vendor_routes(app: Any, router: Any) -> None:
    """注册 Session-Vendor 运行时绑定路由."""

    @app.put("/api/session-vendor")
    async def bind_session_vendor(request: Request) -> Response:
        """为指定 session key 绑定 vendor 优先级列表与可选的会话级模型覆盖."""
        try:
            body = await request.json()
        except Exception:
            return json_error_response(
                400, error_type="invalid_request_error", message="body must be JSON"
            )
        if not isinstance(body, dict):
            return json_error_response(
                400,
                error_type="invalid_request_error",
                message="body must be a JSON object",
            )
        session_key = body.get("session_key")
        session_key = session_key.strip() if isinstance(session_key, str) else ""
        vendors = body.get("vendors")
        model = body.get("model")
        if not session_key:
            return json_error_response(
                400,
                error_type="invalid_request_error",
                message="session_key is required",
            )
        if (denied := await _reject_unbindable_session(app, session_key)) is not None:
            return denied
        if model is not None and (not isinstance(model, str) or not model.strip()):
            return json_error_response(
                400,
                error_type="invalid_request_error",
                message="model must be a non-empty string",
            )
        bindable = router.get_bindable_models()
        if model is not None:
            model = model.strip()
            if not any(m.get("model") == model for m in bindable):
                known = {str(m.get("model")) for m in router.get_known_models()}
                if model in known:
                    message = (
                        f"model is offline (pricing online=false): {model}; "
                        "set the pricing row online to re-enable binding"
                    )
                else:
                    message = f"unknown model: {model}; bindable: " + ", ".join(
                        str(m.get("model", "")) for m in bindable
                    )
                return json_error_response(
                    400,
                    error_type="invalid_request_error",
                    message=message,
                )
        if vendors is None and model is not None:
            # 仅绑模型：沿用清单 entry 的 tiers（空 = 不改 vendor 顺序）
            vendors = next(
                m.get("tiers", []) for m in bindable if m.get("model") == model
            )
        elif vendors is None:
            vendors = []
        if not isinstance(vendors, list):
            return json_error_response(
                400,
                error_type="invalid_request_error",
                message="vendors must be a list",
            )
        vendors = [str(v).strip() for v in vendors if str(v).strip()]
        if not vendors and model is None:
            return json_error_response(
                400,
                error_type="invalid_request_error",
                message="vendors must be a non-empty list or model is required",
            )
        available = set(router.get_vendor_names())
        unknown = [v for v in vendors if v not in available]
        if unknown:
            return json_error_response(
                400,
                error_type="invalid_request_error",
                message=(
                    f"unknown vendor(s): {', '.join(unknown)}; "
                    f"available: {', '.join(sorted(available))}"
                ),
            )
        resolver = router._executor._policy_resolver  # noqa: SLF001
        policy = resolver.upsert(session_key, vendors, model=model)
        # 回显生效值：仅绑模型且发生 tiers 继承时，生效顺序 ≠ 请求值
        return Response(
            content=json.dumps(
                {
                    "status": "ok",
                    "session_key": session_key,
                    "vendors": policy.tiers,
                    "model": policy.model,
                },
                ensure_ascii=False,
            ).encode(),
            status_code=200,
            media_type="application/json",
        )

    @app.delete("/api/session-vendor/{session_key}")
    async def unbind_session_vendor(session_key: str) -> Response:
        """解除指定 session key 的 vendor 绑定."""
        resolver = router._executor._policy_resolver  # noqa: SLF001
        removed = resolver.remove(session_key)
        if not removed:
            return Response(
                content=json.dumps(
                    {"status": "not_found", "session_key": session_key},
                    ensure_ascii=False,
                ).encode(),
                status_code=404,
                media_type="application/json",
            )
        return Response(
            content=json.dumps(
                {"status": "removed", "session_key": session_key},
                ensure_ascii=False,
            ).encode(),
            status_code=200,
            media_type="application/json",
        )

    @app.get("/api/session-vendor")
    async def list_session_vendors() -> Response:
        """列出所有运行时 session-vendor 绑定."""
        resolver = router._executor._policy_resolver  # noqa: SLF001
        bindings = resolver.list_runtime_bindings()
        return Response(
            content=json.dumps({"bindings": bindings}, ensure_ascii=False).encode(),
            status_code=200,
            media_type="application/json",
        )


async def _reject_unbindable_session(app: Any, session_key: str) -> Response | None:
    """会话只来自透传通道（usage_log 里无 cc / pi 记录）时拒绝 Model Bind.

    运行时绑定只被路由链消费，对透传会话是静默 no-op；此前返回 200 让人以为已生效。
    无用量记录的会话（尚未发请求的新会话）不拒绝，保持原有行为。
    """
    logger_obj = getattr(app.state, "token_logger", None)
    query = getattr(logger_obj, "query_session_categories", None)
    if query is None:
        return None
    try:
        categories = await query(session_key)
    except Exception as exc:  # 查询失败不阻断绑定（与记账路径同款降级）
        logger.warning("session categories lookup failed: %s", type(exc).__name__)
        return None
    if categories and not set(categories) & BINDABLE_CLIENT_CATEGORIES:
        return json_error_response(
            422,
            error_type="invalid_request_error",
            message=(
                "model bind is not supported for passthrough sessions "
                f"(client: {', '.join(categories)}); it only applies to routed "
                "clients (Claude Code / PI)"
            ),
        )
    return None


def register_reauth_routes(app: Any, reauth_coordinator: Any) -> None:
    """注册重认证路由."""

    @app.get("/api/reauth/status")
    async def reauth_status() -> dict:
        """查询运行时重认证状态."""
        if not reauth_coordinator:
            return {"providers": {}}
        return {"providers": reauth_coordinator.get_status()}

    @app.post("/api/reauth/{provider}")
    async def trigger_reauth(provider: str) -> Response:
        """手动触发指定 provider 的运行时重认证."""
        if not reauth_coordinator:
            return Response(
                content=b'{"error":"reauth not available"}',
                status_code=404,
                media_type="application/json",
            )
        await reauth_coordinator.request_reauth(provider)
        return Response(
            content=b'{"status":"reauth requested"}',
            status_code=202,
            media_type="application/json",
        )


def register_all_routes(
    app: Any, router: Any, reauth_coordinator: Any | None = None
) -> None:
    """一次性注册所有路由分组.

    注意：原生 API catch-all（``/api/{openai,gemini,anthropic}/*``）必须在所有具体管理
    路由（``/api/status`` / ``/api/copilot/*`` / ``/api/reset`` / ``/api/reauth/*``）
    注册完成后再注册，避免 FastAPI 匹配优先级陷阱。
    """
    register_core_routes(app, router)
    register_health_routes(app)
    register_status_route(app, router)
    register_concurrency_route(app, router)
    register_copilot_routes(app, router)
    register_admin_routes(app, router)
    register_tier_order_route(app, router)
    register_session_vendor_routes(app, router)
    if reauth_coordinator:
        register_reauth_routes(app, reauth_coordinator)

    from .dashboard import register_dashboard_routes

    register_dashboard_routes(app)

    # 原生 API 透传 catch-all — 最后注册以保证具体路由优先
    native_handler = getattr(app.state, "native_handler", None)
    if native_handler is not None:
        from ..native_api import register_native_api_routes

        register_native_api_routes(app, native_handler)

    # Antigravity 客户端透传 catch-all — 同样最后注册
    antigravity_handler = getattr(app.state, "antigravity_handler", None)
    if antigravity_handler is not None:
        from ..antigravity_gateway.routes import register_antigravity_gateway_routes

        register_antigravity_gateway_routes(app, antigravity_handler)
