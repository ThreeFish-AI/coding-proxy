"""CLI Auth 子命令 — OAuth 登录、状态、重认证与登出."""

from __future__ import annotations

import asyncio
import inspect
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from rich.console import Console

from ..config.importer import StoredConfigInvalidError, load_offline_config
from ..config.loader import load_config
from ..config.secrets import MasterKeyError
from ..config.store import ConfigStoreError

if TYPE_CHECKING:
    from ..config.routing import VendorConfig
    from ..config.schema import ProxyConfig

app = typer.Typer(
    name="auth", help="管理 OAuth 登录凭证", pretty_exceptions_show_locals=False
)
console = Console()
err_console = Console(stderr=True)
logger = logging.getLogger(__name__)


def _offline_config(*, decrypt: bool) -> ProxyConfig:
    """离线读取配置：已迁移读 config.db，否则只读读取旧 YAML 并提示迁移."""
    try:
        cfg, hint = load_offline_config(decrypt=decrypt)
    except (ConfigStoreError, MasterKeyError, StoredConfigInvalidError) as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    if hint:
        err_console.print(f"[dim]{hint}[/dim]")
    return cfg


def _build_token_store(
    cfg_path: Path | None = None,
    *,
    cfg: ProxyConfig | None = None,
    decrypt: bool = True,
):
    """按配置解析 Token Store 路径并完成加载.

    ``cfg`` 优先；其次显式 YAML 路径（legacy 只读）；否则读取运行时配置。
    """
    from ..auth.store import TokenStoreManager

    if cfg is None:
        cfg = (
            load_config(cfg_path)
            if cfg_path is not None
            else _offline_config(decrypt=decrypt)
        )
    store = TokenStoreManager(
        store_path=Path(cfg.auth.token_store_path)
        if cfg.auth.token_store_path
        else None,
    )
    store.load()
    logger.debug(
        "OAuth token store loaded from config path: %s", cfg.auth.token_store_path
    )
    return cfg, store


# ── Auth 子命令 ─────────────────────────────────────────────


@app.command("login")
def auth_login(
    provider: str | None = typer.Option(
        None, "--provider", "-p", help="指定 provider (github/google)"
    ),
) -> None:
    """执行 OAuth 浏览器登录."""
    asyncio.run(_run_auth_login(provider))


async def _run_auth_login(provider: str | None) -> None:
    from ..auth.providers.github import GitHubDeviceFlowProvider
    from ..auth.providers.google import GoogleOAuthProvider

    cfg, store = _build_token_store()

    providers = []
    if provider == "github":
        providers = [("github", GitHubDeviceFlowProvider())]
    elif provider == "google":
        providers = [
            (
                "google",
                GoogleOAuthProvider(
                    client_id=cfg.auth.google_client_id,
                    client_secret=cfg.auth.google_client_secret,
                ),
            )
        ]
    elif provider is None:
        providers = [
            ("github", GitHubDeviceFlowProvider()),
            (
                "google",
                GoogleOAuthProvider(
                    client_id=cfg.auth.google_client_id,
                    client_secret=cfg.auth.google_client_secret,
                ),
            ),
        ]
    else:
        console.print(f"[red]未知 provider: {provider}[/red]")
        raise typer.Exit(1)

    for name, prov in providers:
        try:
            console.print(f"\n[bold cyan]登录 {name}...[/bold cyan]")
            tokens = await prov.login()
            store.set(name, tokens)
            console.print(f"[green]{name} 登录成功[/green]")
        except Exception as exc:
            console.print(f"[red]{name} 登录失败: {exc}[/red]")
        finally:
            await prov.close()


@app.command("status")
def auth_status() -> None:
    """查看已登录的 OAuth 凭证状态."""
    _, store = _build_token_store(decrypt=False)

    providers = store.list_providers()
    if not providers:
        console.print("[yellow]尚未登录任何 provider[/yellow]")
        return

    for name in providers:
        tokens = store.get(name)
        expired = tokens.is_expired
        status_text = "[red]已过期[/red]" if expired else "[green]有效[/green]"
        has_refresh = "有 refresh_token" if tokens.refresh_token else "无 refresh_token"
        console.print(f"  {name}: {status_text}  {has_refresh}")


@app.command("reauth")
def auth_reauth(
    provider: str = typer.Argument(..., help="provider 名称 (github/google)"),
    port: int = typer.Option(3392, "--port", "-p", help="代理服务端口"),
    wait: int = typer.Option(
        130, "--wait", help="等待登录完成的最长秒数（0 只触发不等待）"
    ),
) -> None:
    """触发运行中代理的 OAuth 重认证，并回显授权链接 / 设备码.

    浏览器在代理所在主机弹出；远程主机没有浏览器时，这里打印的链接与代码就是
    用户需要做的事（服务端经 ``/api/reauth/status`` 回传，#283）。
    """
    import time as _time

    import httpx as _httpx

    base = f"http://127.0.0.1:{port}"
    try:
        resp = _httpx.post(f"{base}/api/reauth/{provider}", timeout=5)
        if resp.status_code == 404:
            console.print("[red]重认证不可用（代理未启用对应后端）[/red]")
            return
        if resp.status_code != 202:
            console.print(f"[red]触发失败: {resp.status_code} {resp.text}[/red]")
            return
        console.print(f"[green]{provider} 重认证已触发，请在浏览器中完成登录[/green]")
        shown = False
        deadline = _time.monotonic() + max(0, wait)
        while _time.monotonic() < deadline:
            info = (
                _httpx.get(f"{base}/api/reauth/status", timeout=5)
                .json()
                .get("providers", {})
                .get(provider, {})
            )
            prompt = info.get("prompt") or {}
            if prompt and not shown:
                shown = True
                if prompt.get("auth_url"):
                    console.print("  🔗 请在浏览器中打开以下链接完成授权:")
                    console.print(f"  {prompt['auth_url']}")
                if prompt.get("verification_url"):
                    console.print(
                        f"  🔗 请在浏览器中打开: {prompt['verification_url']}"
                    )
                    console.print(f"  📋 并输入代码: {prompt.get('user_code', '')}")
            state = info.get("state")
            if state == "completed":
                console.print(f"[green]{provider} 重认证成功[/green]")
                return
            if state == "failed":
                console.print(
                    f"[red]{provider} 重认证失败: {info.get('error', '')}[/red]"
                )
                return
            _time.sleep(1)
        if wait:
            console.print(
                "[yellow]等待超时，登录仍在后台进行；稍后可用 `auth status` 查看[/yellow]"
            )
    except _httpx.ConnectError:
        console.print("[red]代理服务未运行[/red]")


@app.command("logout")
def auth_logout(
    provider: str | None = typer.Option(
        None, "--provider", "-p", help="指定 provider（不指定则全部登出）"
    ),
) -> None:
    """清除已存储的 OAuth 凭证."""
    _, store = _build_token_store(decrypt=False)

    if provider:
        store.remove(provider)
        console.print(f"[green]已登出 {provider}[/green]")
    else:
        for name in store.list_providers():
            store.remove(name)
        console.print("[green]已登出所有 provider[/green]")


# ── 自动登录辅助 ─────────────────────────────────────────────


# vendor 类型 → 判定「配置已显式提供凭证」的密钥字段
_VENDOR_SECRET_FIELDS = {"copilot": "github_token", "antigravity": "refresh_token"}


def _enabled_vendor(cfg: ProxyConfig, vendor_type: str) -> VendorConfig | None:
    """``vendors[]`` 中首个启用且未显式配置凭证的 ``vendor_type`` 条目.

    legacy flat 字段（``cfg.copilot`` / ``cfg.antigravity``）由 schema 校验器
    迁入 ``vendors``，vendors 列表格式下则只有列表本身——统一以 ``cfg.vendors``
    为准，避免列表格式下自动登录永不触发（#282）。
    """
    secret_field = _VENDOR_SECRET_FIELDS.get(vendor_type, "")
    for vendor in cfg.vendors:
        if vendor.vendor != vendor_type or not vendor.enabled:
            continue
        if secret_field and getattr(vendor, secret_field, ""):
            continue  # 配置已显式提供凭证，不走 OAuth
        return vendor
    return None


async def auto_login_if_needed(
    cfg_path: Path | None = None,
    *,
    cfg: ProxyConfig | None = None,
    interactive: bool = True,
) -> None:
    """检查各 Provider 是否缺少凭证，自动触发浏览器登录.

    仅对 ``vendors[]`` 中已启用、且未在配置里显式提供凭证的 copilot / antigravity
    做检查（#282：此前只读 legacy flat 字段，vendors 列表格式下永不触发）。
    对 Google/Antigravity，若本地存在 refresh_token 且 access_token 过期，
    优先执行静默刷新，避免每次启动都重新走浏览器 OAuth。

    三阶段检查:
    1. needs_login() — 快速本地判断（无凭证或已过期且无 refresh_token）
    2. refresh()    — Google access_token 过期且存在 refresh_token 时静默刷新
    3. validate()   — 网络验证已有凭证是否仍有效（仅在有凭证且未刷新时触发）

    ``interactive=False``（stdin 非 TTY：systemd / launchd / 容器等托管启动）时
    整体跳过：浏览器 OAuth 没有人可以完成，GitHub device flow 轮询最长会阻塞
    启动 5 分钟。只在 ``coding-proxy start`` 路径调用；Dashboard 的 restart /
    apply 走进程内 generation 热切换，不经过这里。
    """
    if not interactive:
        logger.debug("stdin 非 TTY，跳过启动自动登录")
        return

    from ..auth.providers.github import GitHubDeviceFlowProvider
    from ..auth.providers.google import GoogleOAuthProvider

    cfg, store = _build_token_store(cfg_path, cfg=cfg)

    async def _resolve_needs_login(provider, tokens) -> bool:
        result = provider.needs_login(tokens)
        if inspect.isawaitable(result):
            return bool(await result)
        return bool(result)

    # --- GitHub / Copilot ---
    if _enabled_vendor(cfg, "copilot") is not None:
        tokens = store.get("github")
        prov = GitHubDeviceFlowProvider()
        needs = await _resolve_needs_login(prov, tokens)
        if not needs and tokens.has_credentials:
            # 有凭证但可能过期/吊销 → 网络验证
            try:
                if not await prov.validate(tokens):
                    needs = True
            except Exception:
                pass  # 网络失败不阻塞启动
        if needs:
            console.print(
                "[bold cyan]Copilot 层缺少有效凭证，启动 GitHub OAuth 登录...[/bold cyan]"
            )
            try:
                tokens = await prov.login()
                store.set("github", tokens)
                console.print("[green]GitHub 登录成功[/green]")
            except Exception as exc:
                console.print(f"[red]GitHub 登录失败: {exc}[/red]")
            finally:
                await prov.close()
        else:
            await prov.close()

    # --- Google / Antigravity ---
    antigravity = _enabled_vendor(cfg, "antigravity")
    if antigravity is not None:
        tokens = store.get("google")
        prov = GoogleOAuthProvider(
            client_id=antigravity.client_id or cfg.auth.google_client_id,
            client_secret=(antigravity.client_secret or cfg.auth.google_client_secret),
        )
        needs = await _resolve_needs_login(prov, tokens)
        try:
            if not needs and tokens.is_expired and tokens.refresh_token:
                logger.info(
                    "Google access_token 已过期，尝试使用 refresh_token 静默刷新"
                )
                try:
                    tokens = await prov.refresh(tokens)
                    store.set("google", tokens)
                    logger.info("Google refresh_token 静默刷新成功")
                except Exception as exc:
                    logger.warning(
                        "Google refresh_token 静默刷新失败，回退交互登录: %s", exc
                    )
                    console.print(
                        "[bold cyan]Antigravity 凭证刷新失败，启动 Google OAuth 登录...[/bold cyan]"
                    )
                    tokens = await prov.login()
                    store.set("google", tokens)
                    console.print("[green]Google 登录成功[/green]")
            elif not needs and tokens.has_credentials:
                try:
                    if not await prov.validate(tokens):
                        needs = True
                except Exception:
                    pass

            if needs:
                console.print(
                    "[bold cyan]Antigravity 层缺少有效凭证，启动 Google OAuth 登录...[/bold cyan]"
                )
                tokens = await prov.login()
                store.set("google", tokens)
                console.print("[green]Google 登录成功[/green]")
        except Exception as exc:
            console.print(f"[red]Google 登录失败: {exc}[/red]")
        finally:
            await prov.close()


__all__ = ["app", "auto_login_if_needed"]
