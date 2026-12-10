"""订阅状态聚合服务 — Overview「订阅状态」卡片的数据源.

三家订阅的档位与用量获取途径（均为上游未文档化接口，解析一律宽容式，
单家失败不影响其他家）：

- **GLM（智谱 Coding Plan）**：用已配置的 api_key 主动调官方监控端点
  ``GET {host}/api/monitor/usage/quota/limit``（智谱官方插件
  zai-coding-plugins 生产同款；``Authorization`` 为裸 key、无 Bearer 前缀，
  字段存在两种历史形态需防御式解析）。host 由 zhipu ``base_url`` 派生。
- **Antigravity（Google）**：用 vendor 已持有的 OAuth token 主动调
  ``v1internal:loadCodeAssist``（取订阅档位与 cloudaicompanionProject）
  + ``v1internal:retrieveUserQuotaSummary``（分组配额桶剩余比例）。
  UA 门控：请求必须带 Antigravity 客户端指纹（同
  :mod:`..vendors.antigravity`），否则 403。配额汇总并非对所有账号都下发
  Gemini 组（free-tier 实测只有 Claude+GPT 组），缺组时回退
  ``v1internal:fetchAvailableModels``，取 ``gemini-*`` 模型级 ``quotaInfo``
  合成单个 Gemini 窗口（无窗口类别，只带剩余比例与重置时间）。
- **Claude Code（Anthropic 订阅）**：纯透传不持有凭证，无主动通道；
  消费 :mod:`..routing.subscription_signals` 的被动快照（unified
  ratelimit 响应头旁路采集）。

上游错误一律收敛为短消息（不含凭证/URL 细节，遵循 I2 泄露纪律）。
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
import traceback
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from ..antigravity_gateway.config import _DEFAULT_UPSTREAM_BASE_URL
from ..config.schema import AntigravityConfig
from ..config.vendors import ZHIPU_DEFAULT_BASE_URL
from ..routing.subscription_signals import (
    get_anthropic_snapshot,
    get_vendor_idle_seconds,
)
from ..vendors.antigravity import (
    _V1INTERNAL_BASE_URL,
    _V1INTERNAL_CLIENT_NAME,
    _V1INTERNAL_CLIENT_VERSION,
    _V1INTERNAL_USER_AGENT,
    AntigravityVendor,
    GoogleOAuthTokenManager,
)
from ..vendors.token_manager import TokenAcquireError, TokenErrorKind
from .factory import _resolve_antigravity_credentials

logger = logging.getLogger(__name__)

# ── 上游契约常量 ──────────────────────────────────────────────

# 智谱监控端点路径（挂在 base_url 的 host 根下，非 /api/anthropic 路径）
_ZHIPU_QUOTA_PATH = "/api/monitor/usage/quota/limit"

# Antigravity v1internal：loadCodeAssist 在 cloudcode-pa（复用 vendors/antigravity
# 权威常量）；配额汇总 host 复用 antigravity_gateway 的漂移敏感默认值（可经
# config.antigravity_gateway.base_url 覆写）
_AG_LOAD_CODE_ASSIST_URL = f"{_V1INTERNAL_BASE_URL}:loadCodeAssist"
_AG_QUOTA_SUMMARY_PATH = "/v1internal:retrieveUserQuotaSummary"
_AG_AVAILABLE_MODELS_PATH = "/v1internal:fetchAvailableModels"
_AG_GEMINI_GROUP = "Gemini"
_AG_GEMINI_MODEL_PREFIX = "gemini"

# loadCodeAssist 结果（档位 + project）缓存时长：账号级事实，低频变化
_AG_PROJECT_CACHE_TTL = 3600.0

_WINDOW_LABELS = {"5h": "5 小时", "weekly": "每周"}

# 主动探测策略（GLM / Antigravity 同一套）：
# - 闲置（该供应商自上次探测后无成功流量）永不重探，直接回上次结果；
# - 有流量：距上次探测 ≥ _ACTIVE_INTERVAL 才重探（窗口 5h/周，15 分钟粒度足够）；
# - 人工触发（force）无视以上两者；
# - 失败按阶梯退避（防凭证失效时仍按周期空打），末值封顶。
# 活动信号见 routing.subscription_signals.mark_vendor_active。
_ACTIVE_INTERVAL = 900.0

# 订阅条目 key → 活动信号 key（vendor.get_name()）；三家只有 GLM 两者不同
_ACTIVITY_KEY = {"glm": "zhipu", "antigravity": "antigravity"}
_ERROR_BACKOFF = (120.0, 300.0, 900.0, 3600.0)


class SubscriptionError(Exception):
    """订阅查询失败（消息面向 Dashboard 展示，短且无敏感细节）."""


# ── 数值解析工具 ──────────────────────────────────────────────


def _clamp_percent(value: float) -> float:
    return max(0.0, min(100.0, float(value)))


def _is_finite_number(value: Any) -> bool:
    """数值守门：排除 NaN/Infinity（min/max 对 NaN 的位置效应会伪造 100%）."""
    return isinstance(value, (int, float)) and math.isfinite(value)


def _epoch_seconds(value: Any) -> int | None:
    """epoch 自适应：毫秒（>1e11）转秒，其余按秒；NaN/Infinity 等畸形值返回 None."""
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v <= 0:
        return None
    try:
        return int(v / 1000) if v > 1e11 else int(v)
    except (ValueError, OverflowError):
        return None


def _iso_to_epoch(value: Any) -> int | None:
    """ISO 8601（含 Z 后缀）→ epoch 秒."""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp())


def _pick(item: dict[str, Any], *keys: str) -> Any:
    """多形态字段防御式取值：返回第一个存在且非 None 的键值."""
    for key in keys:
        if key in item and item[key] is not None:
            return item[key]
    return None


def _zhipu_window_kind(item: dict[str, Any]) -> str | None:
    """按 unit/number 编码判定窗口类型（官方插件契约）.

    unit=3 & number=5 → 5 小时窗口；unit=6 & number=1 → 每周窗口。
    老套餐可能只有一条 TOKENS_LIMIT；未知组合返回 None（跳过）。
    """
    unit, number = item.get("unit"), item.get("number")
    if unit == 3 and number == 5:
        return "5h"
    if unit == 6 and number == 1:
        return "weekly"
    return None


# ── GLM fetcher ──────────────────────────────────────────────


class ZhipuUsageFetcher:
    """智谱 Coding Plan 套餐额度查询（官方监控端点，裸 key 鉴权）."""

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._api_key = api_key
        parsed = httpx.URL(base_url or ZHIPU_DEFAULT_BASE_URL)
        # httpx.URL.netloc 返回 bytes（f-string 会拼出 b'host' 非法值），用 host/port
        root = f"{parsed.scheme}://{parsed.host}"
        if parsed.port is not None:
            root = f"{root}:{parsed.port}"
        self._monitor_root = root
        self._transport = transport
        self._timeout = timeout

    def _get_client(self) -> httpx.AsyncClient:
        # 短生命周期 client（查询为低频操作，不值得常驻连接池）
        return httpx.AsyncClient(timeout=self._timeout, transport=self._transport)

    async def fetch(self) -> dict[str, Any]:
        """返回 ``{"plan": str|None, "windows": [...]}``，失败抛 SubscriptionError."""
        url = f"{self._monitor_root}{_ZHIPU_QUOTA_PATH}"
        headers = {
            # 官方插件契约：裸 key，无 Bearer 前缀（加 Bearer 会 401）
            "Authorization": self._api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        try:
            async with self._get_client() as client:
                resp = await client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("zhipu quota query network error: %s", type(exc).__name__)
            raise SubscriptionError("网络异常") from None
        if resp.status_code != 200:
            raise SubscriptionError(f"HTTP {resp.status_code}")
        try:
            payload = resp.json()
        except ValueError:
            raise SubscriptionError("响应非 JSON") from None

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise SubscriptionError("响应缺少 data")

        plan = data.get("level")
        windows: list[dict[str, Any]] = []
        for item in data.get("limits") or []:
            if not isinstance(item, dict) or item.get("type") != "TOKENS_LIMIT":
                continue
            kind = _zhipu_window_kind(item)
            percent = _pick(item, "percentage", "used_percent")
            if kind is None or not _is_finite_number(percent):
                continue
            windows.append(
                {
                    "id": kind,
                    "label": _WINDOW_LABELS[kind],
                    "window": kind,
                    "used_percent": _clamp_percent(percent),
                    "reset_epoch": _epoch_seconds(
                        _pick(item, "nextResetTime", "reset_time")
                    ),
                }
            )
        return {"plan": str(plan).capitalize() if plan else None, "windows": windows}


def _ag_group_label(name: str) -> str:
    """模型族短名（卡片展示用）：去掉冗余的 models 后缀，「and」缩成「+」.

    Gemini Models → Gemini；Claude and GPT models → Claude+GPT。上游改名时
    原样返回，完整名称仍留在窗口的 ``label`` 里。
    """
    short = re.sub(r"\s+models?$", "", name.strip(), flags=re.IGNORECASE)
    return re.sub(r"\s+and\s+", "+", short) or name


# ── Antigravity fetcher ──────────────────────────────────────


class AntigravityUsageFetcher:
    """Google Antigravity 订阅档位 + 分组配额查询（v1internal，OAuth token）."""

    def __init__(
        self,
        token_getter: Callable[[], Awaitable[str]],
        *,
        quota_summary_base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._token_getter = token_getter
        self._quota_summary_base_url = (
            quota_summary_base_url or _DEFAULT_UPSTREAM_BASE_URL
        ).rstrip("/")
        self._quota_summary_url = (
            f"{self._quota_summary_base_url}{_AG_QUOTA_SUMMARY_PATH}"
        )
        self._transport = transport
        self._timeout = timeout
        # loadCodeAssist 缓存：(tier_name, project, expires_at_monotonic)
        self._tier_cache: tuple[str, str, float] | None = None

    def _get_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self._timeout, transport=self._transport)

    def _headers(self, token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": _V1INTERNAL_USER_AGENT,
            "x-client-name": _V1INTERNAL_CLIENT_NAME,
            "x-client-version": _V1INTERNAL_CLIENT_VERSION,
        }

    async def _post_json(
        self, client: httpx.AsyncClient, url: str, token: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            resp = await client.post(url, json=body, headers=self._headers(token))
        except httpx.HTTPError as exc:
            logger.warning("antigravity query network error: %s", type(exc).__name__)
            raise SubscriptionError("网络异常") from None
        if resp.status_code == 403:
            # UA 门控 / 订阅不符 / project 缺失都会落 403，统一短消息
            raise SubscriptionError("无有效订阅许可 (403)")
        if resp.status_code != 200:
            raise SubscriptionError(f"HTTP {resp.status_code}")
        try:
            data = resp.json()
        except ValueError:
            raise SubscriptionError("响应非 JSON") from None
        if not isinstance(data, dict):
            raise SubscriptionError("响应结构异常")
        return data

    async def _ensure_tier(
        self, client: httpx.AsyncClient, token: str
    ) -> tuple[str, str]:
        """loadCodeAssist 取订阅档位 + cloudaicompanionProject（带缓存）."""
        if self._tier_cache and time.monotonic() < self._tier_cache[2]:
            return self._tier_cache[0], self._tier_cache[1]
        data = await self._post_json(
            client,
            _AG_LOAD_CODE_ASSIST_URL,
            token,
            {
                "metadata": {
                    "ideType": "ANTIGRAVITY",
                    "platform": "PLATFORM_UNSPECIFIED",
                    "pluginType": "GEMINI",
                }
            },
        )
        tier = data.get("currentTier") or data.get("paidTier") or {}
        tier_name = tier.get("name") if isinstance(tier, dict) else None
        raw_project = data.get("cloudaicompanionProject")
        if isinstance(raw_project, dict):
            project = raw_project.get("id") or raw_project.get("projectId") or ""
        else:
            project = raw_project if isinstance(raw_project, str) else ""
        if not project:
            raise SubscriptionError("loadCodeAssist 未返回 project")
        self._tier_cache = (
            str(tier_name or ""),
            project,
            time.monotonic() + _AG_PROJECT_CACHE_TTL,
        )
        return str(tier_name or ""), project

    async def fetch(self) -> dict[str, Any]:
        """返回 ``{"plan": str|None, "windows": [...]}``，失败抛 SubscriptionError."""
        try:
            token = await self._token_getter()
        except TokenAcquireError as exc:
            if exc.kind == TokenErrorKind.INVALID_CREDENTIALS:
                raise SubscriptionError("凭证失效，需重新登录") from None
            raise SubscriptionError("token 刷新失败") from None
        async with self._get_client() as client:
            plan, project = await self._ensure_tier(client, token)
            data = await self._post_json(
                client, self._quota_summary_url, token, {"project": project}
            )

        windows: list[dict[str, Any]] = []
        has_gemini_group = False
        for group in data.get("groups") or []:
            if not isinstance(group, dict):
                continue
            group_name = str(group.get("displayName") or "").strip()
            has_gemini_group |= "gemini" in group_name.lower()
            for bucket in group.get("buckets") or []:
                if not isinstance(bucket, dict):
                    continue
                remaining = bucket.get("remainingFraction")
                if not _is_finite_number(remaining):
                    continue
                window = str(bucket.get("window") or "").strip()
                label = " ".join(x for x in (group_name, window) if x) or str(
                    bucket.get("bucketId") or "配额"
                )
                windows.append(
                    {
                        "id": str(bucket.get("bucketId") or label),
                        "label": label,
                        "window": window,
                        "group": _ag_group_label(group_name),
                        "used_percent": _clamp_percent((1.0 - remaining) * 100.0),
                        "reset_epoch": _iso_to_epoch(bucket.get("resetTime")),
                        "exhausted": bool(bucket.get("disabled")) or remaining <= 0,
                    }
                )
        if not has_gemini_group:
            async with self._get_client() as client:
                gemini = await self._fetch_gemini_model_quota(client, token, project)
            if gemini is not None:
                windows.append(gemini)
        return {"plan": plan or None, "windows": windows}

    async def _fetch_gemini_model_quota(
        self, client: httpx.AsyncClient, token: str, project: str
    ) -> dict[str, Any] | None:
        """配额汇总缺 Gemini 组时的回退：模型级 quotaInfo 合成单窗口.

        ``gemini-*`` 模型共享同一份额度，取最小 remainingFraction（保守口径）
        与最早 resetTime；quotaInfo 不带窗口类别，``window`` 置空由前端回退
        label。回退失败只记日志，不影响已取到的分组窗口。
        """
        url = f"{self._quota_summary_base_url}{_AG_AVAILABLE_MODELS_PATH}"
        try:
            data = await self._post_json(client, url, token, {"project": project})
        except SubscriptionError as exc:
            logger.warning("antigravity gemini model quota fallback skipped: %s", exc)
            return None
        remaining_min: float | None = None
        reset_min: int | None = None
        models = data.get("models")
        for name, info in models.items() if isinstance(models, dict) else []:
            if not str(name).lower().startswith(
                _AG_GEMINI_MODEL_PREFIX
            ) or not isinstance(info, dict):
                continue
            quota = info.get("quotaInfo")
            if not isinstance(quota, dict):
                continue
            remaining = quota.get("remainingFraction")
            if not _is_finite_number(remaining):
                continue
            remaining_min = (
                min(remaining, remaining_min)
                if remaining_min is not None
                else float(remaining)
            )
            reset = _iso_to_epoch(quota.get("resetTime"))
            if reset is not None:
                reset_min = min(reset, reset_min) if reset_min is not None else reset
        if remaining_min is None:
            return None
        return {
            "id": _AG_GEMINI_MODEL_PREFIX,
            "label": "配额",
            "window": "",
            "group": _AG_GEMINI_GROUP,
            "used_percent": _clamp_percent((1.0 - remaining_min) * 100.0),
            "reset_epoch": reset_min,
            "exhausted": remaining_min <= 0,
        }


# ── 聚合服务 ──────────────────────────────────────────────────


def _build_zhipu_fetcher(config: Any) -> ZhipuUsageFetcher | None:
    vendors = getattr(config, "vendors", None) or []
    cfg = next(
        (v for v in vendors if getattr(v, "vendor", "") == "zhipu" and v.enabled),
        None,
    )
    if cfg is None or not getattr(cfg, "api_key", ""):
        return None
    return ZhipuUsageFetcher(cfg.api_key, cfg.base_url)


def _build_antigravity_fetcher(
    router: Any, config: Any = None, token_store: Any = None
) -> AntigravityUsageFetcher | None:
    """优先复用 vendor 通道的 token manager（reauth 热更新天然跟随）.

    回退路径：Antigravity vendor 未进路由链路（如仅用 IDE gateway 透传）时，
    用 config + token store 合成独立 manager；此时 CLI 重新登录后需重启才会
    对齐新凭证（Dashboard reauth 仅热更新 vendor 通道）。注意 gateway 通道
    （IDE 自带凭证）与凭证通道账号可能不同，本面板展示凭证通道口径。
    """
    for tier in getattr(router, "tiers", None) or []:
        vendor = getattr(tier, "vendor", None)
        if isinstance(vendor, AntigravityVendor):
            token_manager = vendor._token_manager  # noqa: SLF001 — 与 app.py reauth 装配同款访问
            return AntigravityUsageFetcher(
                token_manager.get_token, **_ag_quota_kwargs(config)
            )
    if config is None or token_store is None:
        return None
    entry = next(
        (
            v
            for v in getattr(config, "vendors", None) or []
            if getattr(v, "vendor", "") == "antigravity"
        ),
        None,
    )
    # 回退路径按「凭证可得性」判定，不看 entry.enabled：vendor 的 enabled 只管
    # 路由参与，不管订阅展示；且 config resolver 会为未配置的用户合成
    # enabled=False 的默认 antigravity 条目，若按 enabled 门控，仅用 IDE
    # gateway 透传（vendor 未启用）的用户即使 token store 有 google 凭证
    # 也会永远显示「未启用」。zhipu 不存在此问题：其凭证只存在于 vendor
    # 条目本身，disabled 即无可用凭证。
    cfg = AntigravityConfig(
        client_id=getattr(entry, "client_id", "") or "",
        client_secret=getattr(entry, "client_secret", "") or "",
        refresh_token=getattr(entry, "refresh_token", "") or "",
    )
    cfg = _resolve_antigravity_credentials(cfg, token_store)
    if not cfg.refresh_token:
        return None
    manager = GoogleOAuthTokenManager(
        cfg.client_id, cfg.client_secret, cfg.refresh_token
    )
    return AntigravityUsageFetcher(manager.get_token, **_ag_quota_kwargs(config))


def _ag_quota_kwargs(config: Any) -> dict[str, Any]:
    """从 config.antigravity_gateway.base_url 派生配额查询 host（尊重用户覆写）."""
    gw = getattr(config, "antigravity_gateway", None)
    base = getattr(gw, "base_url", "") or ""
    return {"quota_summary_base_url": base} if base else {}


class SubscriptionStatusService:
    """三家订阅状态聚合（按需探测 + per-vendor 失败隔离）.

    Dashboard 读取照旧，是否打上游由本服务决定：供应商闲置不探、有流量
    按 _ACTIVE_INTERVAL 节流、人工 force 无条件探；失败按 _ERROR_BACKOFF
    退避。多页签同时读在锁内合并，只打一次上游。
    """

    def __init__(
        self,
        config: Any,
        router: Any,
        *,
        token_store: Any = None,
        ttl_seconds: float = _ACTIVE_INTERVAL,
        zhipu_fetcher: ZhipuUsageFetcher | None = None,
        antigravity_fetcher: AntigravityUsageFetcher | None = None,
    ) -> None:
        self._ttl = ttl_seconds
        self._zhipu = (
            zhipu_fetcher if zhipu_fetcher is not None else _build_zhipu_fetcher(config)
        )
        self._antigravity = (
            antigravity_fetcher
            if antigravity_fetcher is not None
            else _build_antigravity_fetcher(router, config, token_store)
        )
        # key → (探测时刻 monotonic, 条目, 连续失败次数)
        self._cache: dict[str, tuple[float, dict[str, Any], int]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    @staticmethod
    def _needs_probe(
        key: str, hit: tuple[float, dict[str, Any], int], ttl: float
    ) -> bool:
        """判定是否打上游：失败 → 退避；成功 → 闲置不探、活跃按 ttl 节流."""
        probed_at, entry, failures = hit
        elapsed = time.monotonic() - probed_at
        if entry.get("status") == "error":
            return elapsed >= _ERROR_BACKOFF[min(failures - 1, len(_ERROR_BACKOFF) - 1)]
        if elapsed < ttl:
            return False
        # 从未活动或活动早于上次探测 → 闲置不探；fetcher 在构造时定死，
        # not_configured 重探也只会得到同一结果，同样不探
        if entry.get("status") != "ok":
            return False
        idle = get_vendor_idle_seconds(_ACTIVITY_KEY.get(key, key))
        return idle is not None and idle < elapsed

    @staticmethod
    def _claude_entry() -> dict[str, Any]:
        snapshot = get_anthropic_snapshot()
        if snapshot is None:
            return {
                "key": "claude",
                "plan": None,
                "status": "waiting",
                "windows": [],
            }
        windows = []
        if snapshot.five_hour_percent is not None:
            windows.append(
                {
                    "id": "5h",
                    "label": "5 小时",
                    "window": "5h",
                    "used_percent": snapshot.five_hour_percent,
                    "reset_epoch": snapshot.five_hour_reset_epoch,
                }
            )
        if snapshot.seven_day_percent is not None:
            windows.append(
                {
                    "id": "weekly",
                    "label": "7 天",
                    "window": "weekly",
                    "used_percent": snapshot.seven_day_percent,
                    "reset_epoch": snapshot.seven_day_reset_epoch,
                }
            )
        return {
            "key": "claude",
            "plan": None,
            "status": snapshot.status or "ok",
            "windows": windows,
            "updated_at": snapshot.captured_at_epoch,
        }

    async def _cached_entry(
        self,
        key: str,
        fetcher: Any,
        fetcher_label: str,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        async with self._lock(key):
            hit = self._cache.get(key)
            now = time.monotonic()
            if hit and not force and not self._needs_probe(key, hit, self._ttl):
                return hit[1]
            failures = hit[2] if hit else 0
            entry: dict[str, Any]
            if fetcher is None:
                entry = {"key": key, "status": "not_configured", "windows": []}
            else:
                try:
                    result = await fetcher.fetch()
                    entry = {"key": key, "status": "ok", **result}
                except SubscriptionError as exc:
                    failures += 1
                    entry = {
                        "key": key,
                        "status": "error",
                        "error": str(exc) or fetcher_label + " 查询失败",
                        "windows": [],
                    }
                    self._cache[key] = (now, entry, failures)
                    return entry
                except Exception as exc:
                    # I2 泄露纪律（对齐 executor._log_unexpected canon）：
                    # 类型 + 堆栈帧，不落 str(exc)（异常消息可能携带敏感细节）
                    logger.error(
                        "subscription fetch %s unexpected error: %s\n%s",
                        key,
                        type(exc).__name__,
                        "".join(traceback.format_tb(exc.__traceback__)),
                    )
                    failures += 1
                    entry = {
                        "key": key,
                        "status": "error",
                        "error": "查询异常",
                        "windows": [],
                    }
                    self._cache[key] = (now, entry, failures)
                    return entry
            # 成功：连续失败清零，带 epoch 时间戳供前端标「更新于」
            self._cache[key] = (now, {**entry, "updated_at": time.time()}, 0)
            return self._cache[key][1]

    async def get_status(self, force: set[str] | None = None) -> dict[str, Any]:
        """聚合三家快照（并发主动查询，单家失败隔离）；force 内的 key 无条件重探."""
        force = force or set()
        glm_task = self._cached_entry("glm", self._zhipu, "GLM", force="glm" in force)
        ag_task = self._cached_entry(
            "antigravity",
            self._antigravity,
            "Antigravity",
            force="antigravity" in force,
        )
        glm_entry, ag_entry = await asyncio.gather(glm_task, ag_task)
        return {"vendors": [self._claude_entry(), glm_entry, ag_entry]}
