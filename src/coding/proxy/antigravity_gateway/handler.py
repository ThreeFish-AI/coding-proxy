"""Antigravity Gateway 透传核心 — ``AntigravityGatewayHandler``.

设计原则（与 :mod:`..native_api.handler` 同源，机制经
:mod:`..passthrough_kernel` 共享）：

- **字节级透传** — 请求 / 响应体、query string、认证头原样转发，
  绝不改写（v1internal 为未文档化私有契约，任何改写都可能破坏客户端）；
- **旁路记账** — 请求侧解析 v1internal 信封取 ``model`` / ``requestId``
  （session 维度）与首个 user 回合文本，响应侧 tee 解析 ``usageMetadata``
  落账，并据此推导会话标题写入 ``session_meta``；解析失败静默降级，
  不影响主链路；
- **身份维度** — 落账 ``client_category='antigravity'``、
  ``vendor='antigravity-gateway'``（与反方向 vendor ``antigravity``
  的 cc 流量区分，避免定价/看板口径串台）；
- **在途计数** — 生成类请求按信封 ``model`` 计入 monitor 模式并发槽位
  （只计数、不排队），经 ``/api/status`` 的 ``passthrough`` 进入 Model Calling；
- **不保管凭据** — IDE 登录态的 ``Authorization: Bearer`` 由客户端自带。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import nullcontext
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

import httpx

from ..passthrough_kernel import (
    UPSTREAM_NETWORK_ERRORS,
    ExtractionResult,
    build_502_response_body,
    build_nonstream_evidence_records,
    build_not_enabled_response_body,
    build_upstream_url,
    filter_request_headers,
    filter_response_headers,
    iter_sse_tee,
)
from ..routing.subscription_signals import mark_vendor_active
from ..vendors.concurrency import ModelConcurrencyController
from .envelope import (
    RequestEnvelope,
    V1InternalStreamAccumulator,
    extract_v1internal_usage,
    parse_request_envelope,
)
from .operation import classify_v1internal_path
from .title import derive_session_title

if TYPE_CHECKING:
    from fastapi import Request
    from starlette.responses import Response as StarletteResponse

    from ..logging.db import TokenLogger
    from ..pricing import PricingTable
    from ..routing.usage_recorder import UsageRecorder
    from .config import AntigravityGatewayConfig

logger = logging.getLogger(__name__)

# usage_log.vendor 标签 — 'antigravity' 已被反方向 vendor（cc 链路）占用
VENDOR_LABEL = "antigravity-gateway"

# usage_log.client_category — 与 'cc' / 'api' 并列的第三类客户端身份
CLIENT_CATEGORY = "antigravity"


class AntigravityGatewayHandler:
    """Antigravity 客户端透传处理器.

    生命周期与 FastAPI app 同寿命（构造于 ``create_app``，关闭于 lifespan 结束）。
    持有独立 ``httpx.AsyncClient``，与 native_api / vendor client 均不共享。
    """

    def __init__(
        self,
        config: AntigravityGatewayConfig,
        token_logger: TokenLogger | None = None,
        pricing_table: PricingTable | None = None,
        usage_recorder: UsageRecorder | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        title_exempt_prefixes: list[str] | None = None,
    ) -> None:
        from ..routing.usage_recorder import UsageRecorder as _UR  # local import

        self._config = config
        self._token_logger = token_logger
        self._pricing_table = pricing_table
        self._usage_recorder = usage_recorder or _UR(
            token_logger=token_logger, pricing_table=pricing_table
        )
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        # 在途生成请求计数：monitor 模式只计数，透传不做限流
        self._in_flight = ModelConcurrencyController(None)
        # 豁免前缀名单：构造期二次归一化（strip + 去空），双重防御配置层
        # field_validator；存 tuple 以免别名持有配置上的可变 list
        self._title_exempt_prefixes: tuple[str, ...] = tuple(
            stripped
            for p in (title_exempt_prefixes or [])
            if isinstance(p, str) and (stripped := p.strip())
        )

    # ── 生命周期 ───────────────────────────────────────────────

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            timeout = httpx.Timeout(
                self._config.timeout_ms / 1000.0,
                connect=self._config.connect_timeout_ms / 1000.0,
            )
            self._client = httpx.AsyncClient(
                base_url=self._config.base_url.rstrip("/"),
                timeout=timeout,
                transport=self._transport,
                follow_redirects=False,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("antigravity gateway client close error: %s", exc)
            self._client = None

    def get_diagnostics(self) -> dict[str, Any]:
        """运行时诊断（形状同 ``BaseVendor.get_diagnostics``）；没有生成请求时为空."""
        concurrency = self._in_flight.get_diagnostics()
        return {"concurrency": concurrency} if concurrency else {}

    # ── 请求处理入口 ───────────────────────────────────────────

    async def dispatch(
        self,
        rest_path: str,
        request: Request,
    ) -> StarletteResponse:
        """处理单次 Antigravity 透传请求（``/api/antigravity/{rest_path}``）."""
        from fastapi.responses import Response as FastAPIResponse

        if not self._config.enabled:
            return FastAPIResponse(
                content=build_not_enabled_response_body("antigravity gateway"),
                status_code=404,
                media_type="application/json",
            )

        method = request.method.upper()
        # %3A → :（v1internal 冒号方法路径，与 native_api 同源防御）
        decoded_rest_path = unquote(rest_path)
        operation = classify_v1internal_path(method, decoded_rest_path)
        endpoint = (
            decoded_rest_path
            if decoded_rest_path.startswith("/")
            else f"/{decoded_rest_path}"
        )

        upstream_headers = filter_request_headers(dict(request.headers))
        upstream_headers["accept-encoding"] = "identity"
        body_bytes = await request.body()
        query_string = str(request.url.query)

        # 请求侧信封旁路解析（model / session_key / 首个 user 回合文本；失败静默）
        envelope = parse_request_envelope(body_bytes)

        # 生成请求计入在途：这里的槽位覆盖连接与首字节等待，SSE 返回后由流生成器
        # 另占一个；生成器从未被迭代（流开始前客户端就断开）时不会多计
        tracked_model = (
            (envelope.model or "unknown") if operation == "generate_content" else None
        )
        async with (
            self._in_flight.track(tracked_model)
            if tracked_model is not None
            else nullcontext()
        ):
            return await self._relay(
                method=method,
                endpoint=endpoint,
                query_string=query_string,
                upstream_headers=upstream_headers,
                body_bytes=body_bytes,
                operation=operation,
                envelope=envelope,
                tracked_model=tracked_model,
            )

    async def _relay(
        self,
        *,
        method: str,
        endpoint: str,
        query_string: str,
        upstream_headers: dict[str, str],
        body_bytes: bytes,
        operation: str,
        envelope: RequestEnvelope,
        tracked_model: str | None,
    ) -> StarletteResponse:
        """转发到上游并旁路记账；``tracked_model`` 非空时 SSE 流全程计入在途."""
        from fastapi.responses import Response as FastAPIResponse
        from fastapi.responses import StreamingResponse

        start_ts = time.perf_counter()
        client = self._get_client()
        upstream_url = build_upstream_url(endpoint, query_string)
        req = client.build_request(
            method=method,
            url=upstream_url,
            content=body_bytes if body_bytes else None,
            headers=upstream_headers,
        )

        try:
            upstream_resp = await client.send(req, stream=True)
        except UPSTREAM_NETWORK_ERRORS as exc:
            duration_ms = int((time.perf_counter() - start_ts) * 1000)
            await self._record_failure(
                operation=operation,
                endpoint=endpoint,
                duration_ms=duration_ms,
                reason=str(exc),
                envelope=envelope,
            )
            return FastAPIResponse(
                content=build_502_response_body(str(exc)),
                status_code=502,
                media_type="application/json",
            )

        content_type = upstream_resp.headers.get("content-type", "").lower()
        resp_headers = filter_response_headers(dict(upstream_resp.headers))
        status = upstream_resp.status_code
        # 生成类请求成功抵达 → 打活动点（IDE 透传通道也算「在用 Antigravity」）
        if status < 400 and operation == "generate_content":
            mark_vendor_active("antigravity")

        # ── 流式分支：SSE ──────────────────────────────────────
        if "text/event-stream" in content_type:
            return StreamingResponse(
                self._stream_and_accumulate(
                    upstream_resp,
                    operation=operation,
                    endpoint=endpoint,
                    start_ts=start_ts,
                    request_envelope=envelope,
                    tracked_model=tracked_model,
                ),
                status_code=status,
                headers=resp_headers,
                media_type=content_type,
            )

        # ── 非流式：读取全量 body，旁路抽取 usage ──────────────
        try:
            raw_body = await upstream_resp.aread()
        except UPSTREAM_NETWORK_ERRORS as exc:
            # 读体阶段断连与连接阶段同口径：502 + failure 落账（关闭交给 finally）
            duration_ms = int((time.perf_counter() - start_ts) * 1000)
            await self._record_failure(
                operation=operation,
                endpoint=endpoint,
                duration_ms=duration_ms,
                reason=str(exc),
                envelope=envelope,
            )
            return FastAPIResponse(
                content=build_502_response_body(str(exc)),
                status_code=502,
                media_type="application/json",
            )
        finally:
            await upstream_resp.aclose()

        duration_ms = int((time.perf_counter() - start_ts) * 1000)

        extraction = ExtractionResult(
            model_served=envelope.model,
            request_id=envelope.request_id,
        )
        if "application/json" in content_type and raw_body:
            try:
                parsed = json.loads(raw_body.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    body_extraction = extract_v1internal_usage(parsed)
                    # 响应侧抽取优先（含真实 usage）；信封兜底 model/requestId
                    extraction = ExtractionResult(
                        input_tokens=body_extraction.input_tokens,
                        output_tokens=body_extraction.output_tokens,
                        cache_read_tokens=body_extraction.cache_read_tokens,
                        request_id=body_extraction.request_id or envelope.request_id,
                        model_served=body_extraction.model_served or envelope.model,
                        extra_usage=body_extraction.extra_usage,
                        raw_usage=body_extraction.raw_usage,
                        source_field_map=body_extraction.source_field_map,
                        evidence_kind=body_extraction.evidence_kind,
                    )
            except (ValueError, UnicodeDecodeError):
                logger.debug("antigravity gateway non-json response ignored for usage")

        await self._record_usage(
            operation=operation,
            endpoint=endpoint,
            duration_ms=duration_ms,
            status=status,
            extraction=extraction,
            evidence_records=build_nonstream_evidence_records(
                vendor=VENDOR_LABEL, extraction=extraction
            ),
            envelope=envelope,
        )

        return FastAPIResponse(
            content=raw_body,
            status_code=status,
            headers=resp_headers,
            media_type=content_type or None,
        )

    # ── SSE 流式转发（同时累加 usage） ─────────────────────────

    async def _stream_and_accumulate(
        self,
        upstream_resp: httpx.Response,
        *,
        operation: str,
        endpoint: str,
        start_ts: float,
        request_envelope: RequestEnvelope,
        tracked_model: str | None = None,
    ) -> AsyncIterator[bytes]:
        acc = V1InternalStreamAccumulator()
        in_flight = (
            self._in_flight.track(tracked_model)
            if tracked_model is not None
            else nullcontext()
        )
        # try/finally：客户端中途断开（GeneratorExit 在 yield 处抛出）时，
        # 已累计的 usage 也要结算落账（Antigravity 取消生成是高频操作）
        try:
            async with in_flight:
                async for chunk in iter_sse_tee(
                    upstream_resp, acc.feed, log_name="antigravity gateway"
                ):
                    yield chunk
        finally:
            duration_ms = int((time.perf_counter() - start_ts) * 1000)
            extraction, evidence = acc.finalize(
                vendor=VENDOR_LABEL,
                model_served=request_envelope.model,
                request_id=request_envelope.request_id,
            )
            await self._record_usage(
                operation=operation,
                endpoint=endpoint,
                duration_ms=duration_ms,
                status=upstream_resp.status_code,
                extraction=extraction,
                evidence_records=evidence,
                envelope=request_envelope,
            )

    # ── 响应后记账：会话标题 + 用量（走 UsageRecorder 统一入口） ──

    async def _maybe_write_session_title(self, envelope: RequestEnvelope) -> None:
        """从信封的 user 文本推导会话标题并落库（旁路，失败不影响记账与透传）.

        标题与用量一样在响应之后写入，不占转发前的延迟；会话由 usage_log 行
        驱动进入 Sessions 页，首写胜出与延迟补写的语义见
        ``TokenLogger.set_session_title``。不成题时本模块只留 DEBUG 原因码
        （见 :mod:`.title`），供真机核对 wire 形态；豁免前缀命中时，共用的
        推导器会按 cc 链路既有口径，在 ``routing.session_title`` 的 DEBUG 日志里
        记录候选前 60 字符。
        """
        if self._usage_recorder is None or not envelope.session_key:
            return
        if not envelope.user_texts:
            logger.debug(
                "antigravity gateway session title not derived: session=%s "
                "reason=NO_USER_CONTENT roles=%s request_type=%s",
                envelope.log_key,
                ",".join(envelope.content_roles),
                envelope.request_type or "-",
            )
            return
        try:
            result = derive_session_title(
                envelope.user_texts, self._title_exempt_prefixes
            )
            if result.title:
                await self._usage_recorder.set_session_title(
                    envelope.session_key, result.title
                )
                return
            reason = ",".join(result.skipped) or "NO_CANDIDATE"
        except Exception as exc:
            logger.warning(
                "antigravity gateway session title write failed: session=%s %s",
                envelope.log_key,
                type(exc).__name__,
            )
            return
        logger.debug(
            "antigravity gateway session title not derived: session=%s reason=%s "
            "request_type=%s",
            envelope.log_key,
            reason,
            envelope.request_type or "-",
        )

    async def _record_usage(
        self,
        *,
        operation: str,
        endpoint: str,
        duration_ms: int,
        status: int,
        extraction: ExtractionResult,
        evidence_records: list[dict] | None,
        envelope: RequestEnvelope,
    ) -> None:
        await self._maybe_write_session_title(envelope)
        if self._usage_recorder is None:
            return
        usage = self._usage_recorder.build_usage_info(
            {
                "input_tokens": extraction.input_tokens,
                "output_tokens": extraction.output_tokens,
                "cache_read_tokens": extraction.cache_read_tokens,
                "request_id": extraction.request_id,
            }
        )
        model_served = extraction.model_served or "unknown"
        try:
            await self._usage_recorder.record(
                vendor=VENDOR_LABEL,
                model_requested=model_served,
                model_served=model_served,
                usage=usage,
                duration_ms=duration_ms,
                success=200 <= status < 400,
                failover=False,
                failover_from=None,
                evidence_records=evidence_records,
                client_category=CLIENT_CATEGORY,
                operation=operation,
                endpoint=endpoint,
                extra_usage=extraction.extra_usage or None,
                session_key=envelope.session_key,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "antigravity gateway record_usage failed op=%s: %s", operation, exc
            )

    async def _record_failure(
        self,
        *,
        operation: str,
        endpoint: str,
        duration_ms: int,
        reason: str,
        envelope: RequestEnvelope,
    ) -> None:
        await self._maybe_write_session_title(envelope)
        if self._usage_recorder is None:
            return
        usage = self._usage_recorder.build_usage_info({})
        try:
            await self._usage_recorder.record(
                vendor=VENDOR_LABEL,
                model_requested="unknown",
                model_served="unknown",
                usage=usage,
                duration_ms=duration_ms,
                success=False,
                failover=False,
                failover_from=None,
                evidence_records=None,
                client_category=CLIENT_CATEGORY,
                operation=operation,
                endpoint=endpoint,
                extra_usage={"failure_reason": reason[:200]},
                session_key=envelope.session_key,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "antigravity gateway record_failure failed op=%s: %s", operation, exc
            )


__all__ = ["AntigravityGatewayHandler", "CLIENT_CATEGORY", "VENDOR_LABEL"]
