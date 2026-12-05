"""Google OAuth2 Authorization Code Flow — 本地回调服务器.

回调等待全程 ``asyncio``（``asyncio.start_server`` + 超时），不再在事件循环里
同步跑 ``HTTPServer.handle_request()``：此前 ``POST /api/reauth/google`` 一次
请求即可把整个代理的事件循环挂起最多 2 分钟（#283）。
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Callable
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from ..store import ProviderTokens
from .base import LoginPrompt, OAuthProvider

logger = logging.getLogger(__name__)

# Antigravity Enterprise 公开 OAuth 凭据
# SOT（权威源）: coding.proxy.config.schema.AuthConfig
# 此处默认值仅作 fallback，生产环境应通过 config.yaml 的 auth 段覆盖
_DEFAULT_CLIENT_ID = (
    "1071006060591-tmhssin2h21lcre235vtolojh4g403ep.apps.googleusercontent.com"
)
_DEFAULT_CLIENT_SECRET = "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"

_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_SCOPES = [
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/cclog",
    "https://www.googleapis.com/auth/experimentsandconfigs",
]
_REQUIRED_SCOPE_SET = frozenset(_SCOPES)

LOGIN_TIMEOUT_SECONDS = 120.0
# 回调请求（请求行 + 头部）的最大读取量：浏览器只发一个 GET，超量即视为异常流量
_MAX_REQUEST_BYTES = 16 * 1024
_MAX_REQUEST_SECONDS = 10.0


class _CallbackResult:
    """一次登录的回调结果（auth_code / state / error 三者至多一个非空）."""

    def __init__(self) -> None:
        self.auth_code: str | None = None
        self.state: str | None = None
        self.error: str | None = None
        self.done = asyncio.Event()


class _CallbackServer:
    """loopback 回调服务器：``asyncio.start_server`` 绑定 127.0.0.1 随机端口."""

    def __init__(self, result: _CallbackResult, expected_state: str) -> None:
        self._result = result
        self._expected_state = expected_state
        self._server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> str:
        """启动并返回 ``redirect_uri``."""
        self._server = await asyncio.start_server(
            self._handle,
            "127.0.0.1",
            0,  # port 0：由 OS 分配，避免 TOCTOU 竞态
        )
        self.port = self._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{self.port}/callback"

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            request_line = await asyncio.wait_for(
                reader.readline(), timeout=_MAX_REQUEST_SECONDS
            )
            # 读完头部（到空行为止），上限 _MAX_REQUEST_BYTES；回调 GET 无 body
            size = len(request_line)
            while True:
                line = await asyncio.wait_for(
                    reader.readline(), timeout=_MAX_REQUEST_SECONDS
                )
                size += len(line)
                if line in (b"\r\n", b"\n", b"") or size > _MAX_REQUEST_BYTES:
                    break
            await self._dispatch(request_line.decode("latin-1"), writer)
        except (TimeoutError, ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass

    async def _dispatch(self, request_line: str, writer: asyncio.StreamWriter) -> None:
        parts = request_line.split()
        target = parts[1] if len(parts) > 1 else "/"
        parsed = urlparse(target)
        params = parse_qs(parsed.query)
        if parsed.path != "/callback":
            await self._respond(writer, "404 Not Found", "无效的路径。")
            return
        result = self._result
        if "error" in params:
            result.error = params["error"][0]
            await self._respond(writer, "200 OK", "授权失败，请关闭此页面返回终端。")
        elif "code" in params and "state" in params:
            result.auth_code = params["code"][0]
            result.state = params["state"][0]
            await self._respond(writer, "200 OK", "授权成功！请关闭此页面返回终端。")
        else:
            await self._respond(writer, "200 OK", "无效的回调参数。")
        result.done.set()

    @staticmethod
    async def _respond(writer: asyncio.StreamWriter, status: str, message: str) -> None:
        body = f"<html><body><h2>{message}</h2></body></html>".encode()
        writer.write(
            b"HTTP/1.1 " + status.encode("latin-1") + b"\r\n"
            b"content-type: text/html; charset=utf-8\r\n"
            b"content-length: " + str(len(body)).encode() + b"\r\n"
            b"connection: close\r\n\r\n" + body
        )
        await writer.drain()

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None


class GoogleOAuthProvider(OAuthProvider):
    """Google OAuth2 Authorization Code Flow 实现.

    启动本地 asyncio 回调服务器捕获 authorization code，
    交换为 access_token + refresh_token。等待全程异步且带超时，不阻塞事件循环。
    """

    def __init__(
        self,
        client_id: str = _DEFAULT_CLIENT_ID,
        client_secret: str = _DEFAULT_CLIENT_SECRET,
        *,
        login_timeout: float = LOGIN_TIMEOUT_SECONDS,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._login_timeout = login_timeout
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(30.0))

    def get_name(self) -> str:
        return "google"

    @staticmethod
    def has_required_scopes(scope: str) -> bool:
        granted = {item for item in scope.split() if item}
        return _REQUIRED_SCOPE_SET.issubset(granted)

    async def login(
        self,
        *,
        on_prompt: Callable[[LoginPrompt], None] | None = None,
        open_browser: bool = True,
    ) -> ProviderTokens:
        """执行 Google OAuth2 Code Flow，返回 Token.

        ``on_prompt`` 在打开浏览器前收到授权链接；``open_browser=False`` 时只回传
        不弹浏览器。超过 ``login_timeout`` 仍未收到回调 → ``RuntimeError``。
        """
        state = secrets.token_urlsafe(32)
        result = _CallbackResult()
        server = _CallbackServer(result, state)
        redirect_uri = await server.start()

        params = urlencode(
            {
                "client_id": self._client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": " ".join(_SCOPES),
                "state": state,
                "access_type": "offline",
                "prompt": "consent",
            }
        )
        auth_url = f"{_AUTH_URL}?{params}"

        prompt = LoginPrompt(provider="google", auth_url=auth_url)
        logger.info("请在浏览器中完成 Google 授权")
        print("\n  🔗 请在浏览器中访问以下链接完成授权:\n")
        print(f"  {auth_url}\n")
        if on_prompt is not None:
            try:
                on_prompt(prompt)
            except Exception as exc:  # 回显失败不影响登录流程本身
                logger.debug("login prompt callback failed: %s", type(exc).__name__)
        if open_browser:
            import webbrowser

            webbrowser.open(auth_url)

        try:
            await asyncio.wait_for(result.done.wait(), timeout=self._login_timeout)
        except TimeoutError:
            raise RuntimeError("Google OAuth 超时，请重试") from None
        finally:
            await server.close()

        if result.error:
            raise RuntimeError(f"Google OAuth 错误: {result.error}")

        if not result.auth_code:
            raise RuntimeError("Google OAuth 超时，请重试")

        if result.state != state:
            raise RuntimeError("OAuth state 不匹配，可能遭受 CSRF 攻击")

        # 交换 code → token
        return await self._exchange_code(result.auth_code, redirect_uri)

    async def _exchange_code(self, code: str, redirect_uri: str) -> ProviderTokens:
        """将 authorization code 交换为 access_token + refresh_token."""
        resp = await self._http.post(
            _TOKEN_URL,
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        resp.raise_for_status()
        data = resp.json()

        expires_at = 0.0
        if "expires_in" in data:
            expires_at = time.time() + data["expires_in"]

        return ProviderTokens(
            access_token=data.get("access_token", ""),
            refresh_token=data.get("refresh_token", ""),
            expires_at=expires_at,
            scope=data.get("scope", ""),
            token_type=data.get("token_type", "bearer"),
        )

    async def refresh(self, tokens: ProviderTokens) -> ProviderTokens:
        """使用 refresh_token 刷新 access_token."""
        if not tokens.refresh_token:
            return await self.login()

        resp = await self._http.post(
            _TOKEN_URL,
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "refresh_token": tokens.refresh_token,
                "grant_type": "refresh_token",
            },
            headers={"content-type": "application/x-www-form-urlencoded"},
        )

        if resp.status_code >= 400:
            logger.warning("Google token refresh 失败，需要重新登录")
            return await self.login()

        data = resp.json()
        expires_at = 0.0
        if "expires_in" in data:
            expires_at = time.time() + data["expires_in"]

        return ProviderTokens(
            access_token=data.get("access_token", ""),
            refresh_token=tokens.refresh_token,  # refresh_token 通常不变
            expires_at=expires_at,
            scope=data.get("scope", tokens.scope),
            token_type=data.get("token_type", "bearer"),
        )

    async def validate(self, tokens: ProviderTokens) -> bool:
        """验证 Google token 是否有效."""
        if not tokens.access_token:
            return False
        try:
            resp = await self._http.get(
                "https://www.googleapis.com/oauth2/v1/tokeninfo",
                params={"access_token": tokens.access_token},
            )
            if resp.status_code != 200:
                return False
            data = resp.json()
            return self.has_required_scopes(data.get("scope", tokens.scope))
        except httpx.HTTPError:
            return False

    async def close(self) -> None:
        if not self._http.is_closed:
            await self._http.aclose()
