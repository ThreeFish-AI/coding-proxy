"""Antigravity 透传会话标题推导 — 从请求信封的 user 文本取会话开篇意图.

客户端把用户手输回合包在 ``<USER_REQUEST>`` 壳内，壳后紧跟
``<ADDITIONAL_METADATA>``（本地时间）与 ``<USER_SETTINGS_CHANGE>``
（模式 / 权限策略）等注入块；同一请求里还会出现 ``<SYSTEM_MESSAGE>``、
``<COMPACTED_HISTORY>``（上下文压缩摘要）、sub-agent 父 prompt 等无壳文本。
标题首写胜出且没有修改入口，写错即永久占位，所以准入 fail-closed：只认有
wire / 客户端模板证据的形态，其余一律不成题，只留原因码供 DEBUG 取证。

已确认的形态（证据见 I-017 / #329）：

1. ``<USER_REQUEST>\\n…\\n</USER_REQUEST>`` 壳：壳内文成题。同一 text part 出现
   两个壳时只取第一个闭合壳（首个开标签到其后的第一个闭标签）。
2. 首个 user 回合任何位置带 ``<COMPACTED_HISTORY>``（上下文压缩后才被 proxy
   看到的长会话；压缩块也可能落在壳内、或以裸文本说明起头）：原始首回合已不在
   wire 上，整条不成题；只有压缩块内带独立的 ``<INITIAL_USER_REQUEST>`` 块
   （客户端 ``buildCompactedHistory`` 模板：保留 initial user request /
   checkpoint / user messages）时，取其内文并复用同一准入规则（内文本身是壳才
   成题）。
3. sub-agent 轨迹（桌面版，父 agent 派发任务）：首条 user 文本是固定的
   ``The following is a <SYSTEM_MESSAGE> not actually sent by the user…`` 说明 +
   ``<SYSTEM_MESSAGE>\\n[Message] timestamp=… sender=<父会话 uuid>
   priority=… content=<任务正文>\\n</SYSTEM_MESSAGE>``；任务正文即会话开篇
   意图，成题。模板头部（含 sender uuid）全部精确匹配才算命中。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import NamedTuple

# 复用 cc 路由链路的标题推导器（单一事实源：噪声剥离、豁免前缀、600 字上限；
# 纯文本模块，不依赖 executor，#328）
from ..routing.session_title import derive_title_from_user_texts

# 开壳：``(?=[\s>])`` 挡住 <USER_REQUESTS> / <USER_REQUEST-X> 这类同前缀标签，
# ``[^>]*>`` 兼容带属性的变体
_USER_REQUEST_OPEN_RE = re.compile(r"\s*<USER_REQUEST(?=[\s>])[^>]*>")
_USER_REQUEST_CLOSE = "</USER_REQUEST>"
_TAG_NAME_RE = re.compile(r"^</?([A-Za-z_][A-Za-z0-9_.:-]{0,39})")
_SYSTEM_MESSAGE_MARK_RE = re.compile(r"</?SYSTEM_MESSAGE(?=[\s>/])")
# 系统提醒前缀的探测窗口：模板开头是一句裸文本说明，标签在其后出现
_SYSTEM_MESSAGE_WINDOW = 200
_COMPACTED_HISTORY_OPEN_RE = re.compile(r"<COMPACTED_HISTORY(?=[\s>])[^>]*>")
_INITIAL_USER_REQUEST_OPEN = "<INITIAL_USER_REQUEST>"
_INITIAL_USER_REQUEST_CLOSE = "</INITIAL_USER_REQUEST>"
# sub-agent 派发消息模板（客户端 transcripts 实测 5/5 同形）：说明句 + <SYSTEM_MESSAGE>
# 头 + ``[Message] timestamp=… sender=<uuid> priority=… content=`` 字段行
_SUBAGENT_MESSAGE_RE = re.compile(
    r"^\s*The following is a <SYSTEM_MESSAGE> not actually sent by the user\."
    r" It is provided by the system as important information to pay attention to\."
    r"\s*<SYSTEM_MESSAGE>\s*"
    r"\[Message\]\s+timestamp=\S+\s+sender=[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\s+priority=\S+\s+content=",
    re.DOTALL,
)
_SYSTEM_MESSAGE_CLOSE = "</SYSTEM_MESSAGE>"


class SessionTitle(NamedTuple):
    """标题推导结果：``title`` 为空时 ``skipped`` 列出各文本 part 被跳过的原因."""

    title: str
    skipped: tuple[str, ...] = ()


def _shell_inner(text: str) -> tuple[str, str | None]:
    """``<USER_REQUEST>`` 壳的内文；不成候时返回原因码.

    两个壳落在同一 part 时只取第一个闭合壳（首个开标签 → 其后第一个闭标签），
    不会把中段的标签字面量与第二个壳一起截进标题。
    """
    open_match = _USER_REQUEST_OPEN_RE.match(text)
    if not open_match:
        return "", "NO_SHELL"
    close = text.find(_USER_REQUEST_CLOSE, open_match.end())
    if close < 0:
        return "", "UNCLOSED_SHELL"
    inner = text[open_match.end() : close].strip()
    if not inner:
        return "", "EMPTY_SHELL"
    if _COMPACTED_HISTORY_OPEN_RE.search(inner):
        return "", "COMPACTED_HISTORY_BLOCK"
    return inner, None


def _from_compacted(text: str, exempt_prefixes: list[str]) -> SessionTitle:
    """首个 user 回合带 ``<COMPACTED_HISTORY>``：只有内含 ``<INITIAL_USER_REQUEST>``
    块且其内文本身是壳时才成题，其余整条不成题."""
    block = "COMPACTED_HISTORY_BLOCK"
    open_at = text.find(_INITIAL_USER_REQUEST_OPEN)
    if open_at < 0:
        return SessionTitle("", (block,))
    close = text.find(_INITIAL_USER_REQUEST_CLOSE, open_at)
    if close < 0:
        return SessionTitle("", (block, "INITIAL_USER_REQUEST_UNCLOSED"))
    inner = text[open_at + len(_INITIAL_USER_REQUEST_OPEN) : close].strip()
    candidate, reason = _shell_inner(inner)
    if not candidate:
        return SessionTitle("", (block, f"INITIAL_USER_REQUEST:{reason}"))
    title = derive_title_from_user_texts([candidate], exempt_prefixes=exempt_prefixes)
    return SessionTitle(title, () if title else ("EXEMPT_OR_SANITIZED",))


def derive_session_title(
    user_texts: Sequence[str], exempt_prefixes: Sequence[str] | None = None
) -> SessionTitle:
    """从首个 user 回合的文本 part 推导会话标题（严格准入，fail-closed）.

    只有以 ``<USER_REQUEST>`` 开头且闭合的壳，其内文才成为候选；候选交给
    ``derive_title_from_user_texts``（与 cc 路由链路同一推导器），首个有效
    候选即标题。任何位置出现 ``<COMPACTED_HISTORY>`` 的 part 见 :func:`_from_compacted`；
    sub-agent 派发消息的任务正文同样是候选。
    """
    candidates: list[str] = []
    skipped: list[str] = []
    notes: list[str] = []  # 命中形态的取证码（成题时不出现）
    prefixes = list(exempt_prefixes or [])
    for text in user_texts:
        if _COMPACTED_HISTORY_OPEN_RE.search(text):
            compacted = _from_compacted(text, prefixes)
            if compacted.title:
                return compacted
            return SessionTitle("", (*skipped, *notes, *compacted.skipped))
        inner, reason = _shell_inner(text)
        if inner:
            candidates.append(inner)
            continue
        if reason != "NO_SHELL":
            skipped.append(reason or "NO_SHELL")
            continue
        stripped = text.lstrip()
        if stripped.startswith("<"):
            tag = _TAG_NAME_RE.match(stripped)
            name = tag.group(1) if tag else "unparsed"
            skipped.append(f"XML_BLOCK:{name}")
            continue
        subagent = _SUBAGENT_MESSAGE_RE.match(text)
        if subagent:
            body = text[subagent.end() :]
            close = body.rfind(_SYSTEM_MESSAGE_CLOSE)
            if close >= 0:
                body = body[:close]
            body = body.strip()
            if body:
                candidates.append(body)
                notes.append("SUBAGENT_MESSAGE")
            else:
                skipped.append("SUBAGENT_MESSAGE:EMPTY")
            continue
        if _SYSTEM_MESSAGE_MARK_RE.search(stripped[:_SYSTEM_MESSAGE_WINDOW]):
            skipped.append("BARE_TEXT:system_message")
        else:
            skipped.append("BARE_TEXT")

    title = derive_title_from_user_texts(candidates, exempt_prefixes=prefixes)
    if title:
        return SessionTitle(title, ())
    if candidates:
        skipped.extend(notes)
        skipped.append("EXEMPT_OR_SANITIZED")
    return SessionTitle("", tuple(skipped))
