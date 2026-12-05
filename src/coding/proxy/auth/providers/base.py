"""OAuth Provider 抽象基类."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass

from ..store import ProviderTokens


@dataclass(frozen=True)
class LoginPrompt:
    """交互式登录的引导信息（授权链接 / 设备码），供 CLI 与 Dashboard 回显.

    服务进程所在主机未必有人看着浏览器（容器 / 远程主机 / 托管启动），登录流程
    把「用户需要做什么」经 ``on_prompt`` 回传给调用方：CLI 打印到终端，Dashboard
    经 ``/api/reauth/status`` 展示链接与代码（#283）。
    """

    provider: str
    auth_url: str = ""
    verification_url: str = ""
    user_code: str = ""

    def as_dict(self) -> dict[str, str]:
        data = {"provider": self.provider}
        if self.auth_url:
            data["auth_url"] = self.auth_url
        if self.verification_url:
            data["verification_url"] = self.verification_url
        if self.user_code:
            data["user_code"] = self.user_code
        return data


class OAuthProvider(ABC):
    """OAuth 登录提供者抽象基类."""

    @abstractmethod
    async def login(
        self,
        *,
        on_prompt: Callable[[LoginPrompt], None] | None = None,
        open_browser: bool = True,
    ) -> ProviderTokens:
        """执行 OAuth 登录流程，返回获取到的 Token.

        ``on_prompt``：拿到授权链接 / 设备码时回调（等待用户授权之前）。
        ``open_browser=False``：不在本机弹浏览器（远端触发 reauth 时只回传链接）。
        """

    @abstractmethod
    async def refresh(self, tokens: ProviderTokens) -> ProviderTokens:
        """使用 refresh_token 刷新 access_token."""

    @abstractmethod
    async def validate(self, tokens: ProviderTokens) -> bool:
        """验证当前 Token 是否仍然有效."""

    def needs_login(self, tokens: ProviderTokens) -> bool:
        """判断是否需要重新登录（默认：无凭证或已过期且无 refresh_token）."""
        if not tokens.has_credentials:
            return True
        if tokens.is_expired and not tokens.refresh_token:
            return True
        return False


__all__ = ["LoginPrompt", "OAuthProvider"]
