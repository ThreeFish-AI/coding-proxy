"""Dashboard Sessions 页对非 cc 会话的渲染（#327）：静态断言 + Node 渲染行为."""

from __future__ import annotations

import shutil
import subprocess
import textwrap

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coding.proxy.server.dashboard import register_dashboard_routes

_NODE = shutil.which("node")


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    register_dashboard_routes(app)
    return TestClient(app, base_url="http://127.0.0.1:3392")


def _inline_script(html: str) -> str:
    return html[html.index("<script>\n") :]


def _extract_function(html: str, signature: str) -> str:
    start = html.index(signature)
    i = html.index("{", start)
    depth = 0
    for j in range(i, len(html)):
        if html[j] == "{":
            depth += 1
        elif html[j] == "}":
            depth -= 1
            if depth == 0:
                return html[start : j + 1]
    raise AssertionError(signature)


def test_sessions_render_wiring(client: TestClient):
    html = client.get("/dashboard").text
    script = _inline_script(html)
    assert "function sessionMetaLine(s, parsed)" in script
    assert "function modelBindBindable(s)" in script
    row = _extract_function(script, "function renderSessionPage(")
    # 行模板不再写死「dev: · acct:」，第二行按会话形态生成
    assert "shortId(parsed.device_id" not in row
    assert "modelBindBindable(s)" in row
    assert "透传会话不经路由链，Model Bind 不适用" in row
    assert "(metaLine ?" in row
    # 详情行：没有 device / account 时不再渲染两个空占位
    assert "(hasIdentity ?" in row
    assert ".session-tag-muted" in html


@pytest.mark.skipif(_NODE is None, reason="node 不可用")
def test_sessions_render_non_cc_rows(client: TestClient, tmp_path):
    script = _inline_script(client.get("/dashboard").text)
    harness = (
        textwrap.dedent(
            r"""
        const assert = require('assert');
        function escapeHtml(s) { return String(s).replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
        function relativeTime() { return '刚刚'; }
        function fmtNum(n) { return String(n); }
        function fmtTokens(n) { return String(n); }
        function fmtDuration() { return '1s'; }
        function successBarHtml() { return '–'; }
        function formatSessionTags() { return '–'; }
        function formatVendorTags() { return '–'; }
        function buildModelSelect(key) { return '<select data-key="' + key + '"></select>'; }
        function categoryLabel(t) { return ({ cc: 'Claude Code', pi: 'PI', antigravity: 'Antigravity', api: 'API' })[t] || t; }
        function sessionVendorLabel(v) { return v; }
        function formatCategories(c) { return c.split(',').map(function (x) { return '<span class="session-tag">' + x + '</span>'; }).join(''); }
        const document = { getElementById: () => ({}) };
        """
        )
        + "\n".join(
            _extract_function(script, sig)
            for sig in (
                "function truncateKey(",
                "function parseSessionKey(",
                "function shortId(",
                "function sessionMetaLine(",
                "function modelBindBindable(",
                "function visibleSessions(",
                "function renderSessionPage(",
            )
        )
        + textwrap.dedent(
            r"""
        var allSessions = [
          { session_key: JSON.stringify({ device_id: 'dev-1234567890', account_uuid: 'acc-abcdef', session_id: 'cc-sess' }), client_categories: 'cc', title: 't' },
          { session_key: '0bdb9eea-0d1a-4b97-bae8-492e961a2c8b', client_categories: 'antigravity', title: 'Optimize Slack' },
          { session_key: '01a23fbc-0331-7091-881e-593db28ff3d4', client_categories: 'pi', title: '' },
          { session_key: 'no-cat', client_categories: '', title: '' },
        ];
        var sessionBindMap = {}, sessionBindableModels = [], sessionPage = 0, sessionPageSize = 12, sessionShowAux = false;
        var out;
        document.getElementById = (id) => id === 'sessions-tbody' ? { set innerHTML(v) { out = v; } } : { set textContent(v) {} };
        renderSessionPage();
        assert.ok(out, 'rows rendered');
        // cc：dev/acct 行与下拉照旧
        var cc = out.slice(0, out.indexOf('<tr class="row-detail">'));
        assert.ok(cc.includes('dev:dev-1234… · acct:acc-abcd…'), cc);
        assert.ok(cc.includes('<select data-key='));
        // antigravity：第二行是客户端类别 + 透传标记，没有空的 dev/acct，也没有下拉
        var ag = out.slice(out.indexOf('0bdb9eea'), out.indexOf('<tr class="row-detail">', out.indexOf('0bdb9eea')));
        assert.ok(ag.includes('<span class="session-meta-note">Antigravity</span>'), ag);
        assert.ok(!ag.includes('dev:'), ag);
        assert.ok(!ag.includes('<select'), ag);
        assert.ok(ag.includes('session-tag-muted'), ag);
        // pi：有类别行、无 dev/acct；仍可 Model Bind（走路由链）
        var pi = out.slice(out.indexOf('01a23fbc'), out.indexOf('<tr class="row-detail">', out.indexOf('01a23fbc')));
        assert.ok(pi.includes('<span class="session-meta-note">PI</span>'), pi);
        assert.ok(!pi.includes('Model Bind 不适用'), pi);
        assert.ok(pi.includes('<select data-key='), pi);
        // 无类别：不出第二行，仍可绑
        var none = out.slice(out.indexOf('no-cat'), out.indexOf('<tr class="row-detail">', out.indexOf('no-cat')));
        assert.ok(!none.includes('session-meta"'), none);
        assert.ok(none.includes('<select data-key='), none);
        // 详情行：cc 有 Device/Account，antigravity 没有
        var ccDetail = out.slice(out.indexOf('<tr class="row-detail">'), out.indexOf('</tr>', out.indexOf('<tr class="row-detail">')));
        assert.ok(ccDetail.includes('>Device</div>'), ccDetail);
        var agDetailStart = out.indexOf('<tr class="row-detail">', out.indexOf('0bdb9eea'));
        var agDetail = out.slice(agDetailStart, out.indexOf('</tr>', agDetailStart));
        assert.ok(!agDetail.includes('>Device</div>'), agDetail);
        assert.ok(agDetail.includes('Client</div><div class="detail-value">antigravity'), agDetail);
        // 辅助会话：默认隐藏、计数提示；开关打开后带「辅助」tag 显示
        allSessions = [
          { session_key: 'aux-1', client_categories: 'pi', title: '[分支命名] File: README.md', auxiliary: true },
          { session_key: 'main-1', client_categories: 'pi', title: 'File: README.md', auxiliary: false },
        ];
        var info; document.getElementById = (id) => id === 'sessions-tbody' ? { set innerHTML(v) { out = v; } } : { set textContent(v) { if (id === 'page-info') info = v; } };
        sessionPage = 0; renderSessionPage();
        assert.ok(!out.includes('aux-1'), out);
        assert.ok(info.includes('已隐藏 1 个辅助会话'), info);
        sessionShowAux = true; renderSessionPage();
        assert.ok(out.includes('aux-1') && out.includes('>辅助</span>'), out);
        assert.ok(!info.includes('已隐藏'), info);
        console.log('SESSIONS_OK');
        """
        )
    )
    path = tmp_path / "sessions_harness.js"
    path.write_text(harness, encoding="utf-8")
    result = subprocess.run(
        [_NODE, str(path)], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, f"node harness failed:\n{result.stderr}"
    assert "SESSIONS_OK" in result.stdout


def test_sessions_api_marks_auxiliary(tmp_path):
    """API 层按标题族给 auxiliary 标记（db 层保持纯数据，避免 routing 逆向依赖）."""
    import asyncio
    from pathlib import Path

    from coding.proxy.logging.db import TokenLogger

    async def seed() -> TokenLogger:
        tl = TokenLogger(Path(tmp_path) / "api.db")
        await tl.init()
        await tl.log(
            vendor="zhipu", model_requested="m", model_served="m", session_key="aux"
        )
        await tl.log(
            vendor="zhipu", model_requested="m", model_served="m", session_key="main"
        )
        await tl.set_session_title("aux", "[分支命名] File: README.md")
        return tl

    tl = asyncio.run(seed())
    app = FastAPI()
    app.state.token_logger = tl
    register_dashboard_routes(app)
    try:
        data = (
            TestClient(app, base_url="http://127.0.0.1:3392")
            .get("/api/dashboard/sessions")
            .json()
        )
    finally:
        asyncio.run(tl.close())
    sessions = {s["session_key"]: s for s in data["sessions"]}
    assert sessions["aux"]["auxiliary"] is True
    assert sessions["main"]["auxiliary"] is False
