"""运行时 OAuth 重认证协调器 — 后台触发浏览器登录并热更新凭证."""

from __future__ import annotations

import asyncio
import enum
import logging
import time
from collections.abc import Callable
from typing import Any

from .providers.base import LoginPrompt, OAuthProvider
from .store import TokenStoreManager

logger = logging.getLogger(__name__)


class ReauthState(enum.Enum):
    """重认证状态."""

    IDLE = "idle"
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"


class RuntimeReauthCoordinator:
    """运行时 OAuth 重认证协调器.

    当 TokenManager 报告 needs_reauth=True 时，Router 调用
    ``request_reauth()`` 在后台触发浏览器登录流程。

    与熔断器的协同:
    - 重认证期间 TokenManager 持续抛 TokenAcquireError
    - Router 触发 failover → 熔断器 OPEN → 请求路由到下一层级
    - 重认证完成后 TokenManager 获得新凭证 → 熔断器恢复 → 后端可用

    .. warning::
        ``server/generations.py`` 的 generation 交接逻辑直接读写本类私有属性
        （``_providers`` / ``_states`` / ``_locks`` / ``_last_error`` /
        ``_last_completed`` / ``_token_updaters`` / ``_token_store``），
        行为由 ``tests/test_generations_app.py`` 锁定。重命名属性、加
        ``__slots__`` 或改动数据结构时必须同步 ``_relay_reauth`` /
        ``_finish_relay`` / ``_forward_tokens``。

    登录进行中时 ``get_status()`` 带 ``prompt``（授权链接 / 设备码，#283）：
    Dashboard 与 CLI 据此回显「用户接下来要做什么」，不再依赖服务进程所在
    主机的浏览器弹出。prompt 只含公开的授权 URL 与用户码，不含任何 token。
    """

    def __init__(
        self,
        token_store: TokenStoreManager,
        providers: dict[str, OAuthProvider],
        token_updaters: dict[str, Callable[[str], None]],
    ) -> None:
        """
        Args:
            token_store: Token 持久化管理器
            providers: provider_name → OAuthProvider 实例
            token_updaters: provider_name → 更新 TokenManager 凭证的回调
        """
        self._token_store = token_store
        self._providers = providers
        self._token_updaters = token_updaters
        self._states: dict[str, ReauthState] = {
            name: ReauthState.IDLE for name in providers
        }
        self._locks: dict[str, asyncio.Lock] = {
            name: asyncio.Lock() for name in providers
        }
        self._last_error: dict[str, str] = {}
        self._last_completed: dict[str, float] = {}
        self._prompts: dict[str, LoginPrompt] = {}

    async def request_reauth(self, provider_name: str) -> None:
        """请求对指定 provider 进行重认证（幂等，后台执行）.

        若已在进行中，直接返回不重复触发。
        """
        if provider_name not in self._providers:
            logger.warning("未知 provider: %s", provider_name)
            return

        if self._states.get(provider_name) == ReauthState.PENDING:
            return  # 已在进行中

        asyncio.create_task(self._do_reauth(provider_name))

    async def _do_reauth(self, provider_name: str) -> None:
        """执行重认证流程（带锁保护的幂等实现）."""
        lock = self._locks[provider_name]
        if lock.locked():
            return  # 另一个任务正在执行

        async with lock:
            self._states[provider_name] = ReauthState.PENDING
            logger.info("开始 %s 重认证...", provider_name)

            def _on_prompt(prompt: LoginPrompt) -> None:
                self._prompts[provider_name] = prompt
                logger.info(
                    "%s 重认证等待用户授权: %s",
                    provider_name,
                    prompt.auth_url or prompt.verification_url or "",
                )

            try:
                provider = self._providers[provider_name]
                tokens = await provider.login(on_prompt=_on_prompt)
                self._token_store.set(provider_name, tokens)

                # 调用热更新回调
                updater = self._token_updaters.get(provider_name)
                if updater:
                    # GitHub → access_token, Google → refresh_token
                    if provider_name == "github":
                        updater(tokens.access_token)
                    elif provider_name == "google":
                        updater(tokens.refresh_token)

                self._states[provider_name] = ReauthState.COMPLETED
                self._last_completed[provider_name] = time.monotonic()
                self._last_error.pop(provider_name, None)
                logger.info("%s 重认证成功", provider_name)

            except Exception as exc:
                self._states[provider_name] = ReauthState.FAILED
                self._last_error[provider_name] = str(exc)
                logger.error("%s 重认证失败: %s", provider_name, exc)
            finally:
                self._prompts.pop(provider_name, None)

    def get_status(self) -> dict[str, dict[str, Any]]:
        """返回所有 provider 的重认证状态（进行中带 ``prompt``）."""
        result: dict[str, dict[str, Any]] = {}
        for name in self._providers:
            info: dict[str, Any] = {"state": self._states[name].value}
            if name in self._last_error:
                info["error"] = self._last_error[name]
            if name in self._last_completed:
                info["completed_ago_seconds"] = str(
                    int(time.monotonic() - self._last_completed[name])
                )
            prompt = self._prompts.get(name)
            if prompt is not None and self._states[name] is ReauthState.PENDING:
                info["prompt"] = prompt.as_dict()
            result[name] = info
        return result
