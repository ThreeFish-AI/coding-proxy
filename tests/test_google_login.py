"""Google OAuth 回调等待（asyncio 版）单元测试 — #283."""

from __future__ import annotations

import asyncio
import re
from unittest.mock import MagicMock

import httpx
import pytest

from coding.proxy.auth.providers.base import LoginPrompt
from coding.proxy.auth.providers.google import GoogleOAuthProvider


def _provider(**kwargs) -> GoogleOAuthProvider:
    prov = GoogleOAuthProvider(login_timeout=kwargs.pop("login_timeout", 5.0), **kwargs)
    return prov


def _mock_exchange(prov: GoogleOAuthProvider) -> dict:
    calls: dict = {}

    async def _post(url, **kw):
        calls["url"] = url
        calls["data"] = kw.get("data")
        resp = MagicMock()
        resp.json.return_value = {
            "access_token": "ya29.new",
            "refresh_token": "1//new",
            "expires_in": 3600,
            "scope": " ".join(
                [
                    "https://www.googleapis.com/auth/cloud-platform",
                    "https://www.googleapis.com/auth/userinfo.email",
                    "https://www.googleapis.com/auth/userinfo.profile",
                    "https://www.googleapis.com/auth/cclog",
                    "https://www.googleapis.com/auth/experimentsandconfigs",
                ]
            ),
        }
        return resp

    prov._http.post = _post  # type: ignore[method-assign]
    return calls


@pytest.mark.asyncio
async def test_callback_completes_without_blocking_event_loop():
    """等待回调期间事件循环可继续调度其他协程；回调到达后交换 code 并返回 token."""
    prov = _provider()
    calls = _mock_exchange(prov)
    prompts: list[LoginPrompt] = []
    ticks = 0

    async def _pinger(stop: asyncio.Event) -> None:
        nonlocal ticks
        while not stop.is_set():
            await asyncio.sleep(0.01)
            ticks += 1

    login = asyncio.create_task(
        prov.login(on_prompt=prompts.append, open_browser=False)
    )
    await asyncio.sleep(0.05)
    assert not login.done(), "尚未收到回调，login 不应结束"
    redirect_uri = re.search(r"redirect_uri=([^&]+)", prompts[0].auth_url)
    assert redirect_uri, prompts[0].auth_url
    from urllib.parse import parse_qs, unquote, urlsplit

    callback = unquote(redirect_uri.group(1))
    state = parse_qs(urlsplit(prompts[0].auth_url).query)["state"][0]

    stop = asyncio.Event()
    pinger = asyncio.create_task(_pinger(stop))
    await asyncio.sleep(0.15)  # 等待回调期间：其他协程持续被调度
    assert ticks >= 5, "等待回调期间其他协程应持续被调度"
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{callback}?code=4/0A&state={state}")
    assert resp.status_code == 200 and "授权成功" in resp.text
    tokens = await asyncio.wait_for(login, 2)
    stop.set()
    await pinger
    assert tokens.access_token == "ya29.new"
    assert tokens.refresh_token == "1//new"
    assert calls["data"]["code"] == "4/0A"
    assert calls["data"]["redirect_uri"] == callback
    await prov.close()


@pytest.mark.asyncio
async def test_timeout_raises_without_callback():
    """超时未收到回调 → RuntimeError，事件循环全程不被占用."""
    prov = _provider(login_timeout=0.2)
    _mock_exchange(prov)
    ticks = 0
    login = asyncio.create_task(prov.login(open_browser=False))
    while not login.done():
        await asyncio.sleep(0.01)
        ticks += 1
    with pytest.raises(RuntimeError, match="超时"):
        await login
    assert ticks >= 5
    await prov.close()


@pytest.mark.asyncio
async def test_state_mismatch_rejected():
    prov = _provider()
    _mock_exchange(prov)
    prompts: list[LoginPrompt] = []
    login = asyncio.create_task(
        prov.login(on_prompt=prompts.append, open_browser=False)
    )
    await asyncio.sleep(0.05)
    callback = re.search(r"redirect_uri=([^&]+)", prompts[0].auth_url).group(1)
    from urllib.parse import unquote

    callback = unquote(callback)
    async with httpx.AsyncClient() as client:
        await client.get(f"{callback}?code=4/0A&state=forged")
    with pytest.raises(RuntimeError, match="state"):
        await asyncio.wait_for(login, 2)
    await prov.close()


@pytest.mark.asyncio
async def test_error_param_and_unknown_path():
    prov = _provider()
    _mock_exchange(prov)
    prompts: list[LoginPrompt] = []
    login = asyncio.create_task(
        prov.login(on_prompt=prompts.append, open_browser=False)
    )
    await asyncio.sleep(0.05)
    from urllib.parse import unquote

    callback = unquote(re.search(r"redirect_uri=([^&]+)", prompts[0].auth_url).group(1))
    base = callback[: -len("/callback")]
    async with httpx.AsyncClient() as client:
        assert (await client.get(f"{base}/other")).status_code == 404
        await client.get(f"{callback}?error=access_denied")
    with pytest.raises(RuntimeError, match="access_denied"):
        await asyncio.wait_for(login, 2)
    await prov.close()
