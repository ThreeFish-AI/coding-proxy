"""会话标题的纯文本推导（Level 1）— cc 路由链与 Antigravity 透传通道共用.

只依赖 ``re`` / ``html`` / ``logging`` 与 Canonical 类型：噪声剥离、注入式 Prompt
家族识别、CC 标题探测消息识别、豁免前缀与长度上限都在这里；按 Canonical
消息编排的多层级回退（Level 2~4）留在 :mod:`routing.executor`。透传通道
（``antigravity_gateway.title``）只应依赖本模块，不碰 executor 的私有符号
（#328）。
"""

from __future__ import annotations

import html
import logging
import re

from ..compat.canonical import CanonicalPartType
from ..model.compat import CanonicalMessagePart

logger = logging.getLogger(__name__)


SESSION_TITLE_MAX_LEN = 600
# 回退标题截取长度 — 工具结果等非用户直接输入的摘要上限。
FALLBACK_TITLE_MAX_LEN = 80
# 注入式载荷标题截取长度 — 家族标签 + 载荷合计上限，保持列表可扫读。
INJECTED_PAYLOAD_TITLE_MAX_LEN = 160

# Claude Code 注入的"噪声"标签 — 系统级上下文,不应进入 Session 标题。
# 这些标签由 CC harness 在首个 user 消息 content 中拼接,高度同质,
# 直接用作标题会导致跨会话标题无差异化,丧失辨识度。
_NOISE_TAG_PATTERN = re.compile(
    r"<(?P<tag>system-reminder|user-preferences|"
    r"local-command-stdout|local-command-stderr|"
    r"bash-input|bash-stdout|bash-stderr|"
    r"ide_selection|ide_opened_file|stdin|system_instruction|session|"
    r"artifactMetadata|thinking|tools-used-before-summary|"
    r"browser_instruction|local-command-caveat)\b[^>]*>"
    r".*?</(?P=tag)>",
    flags=re.DOTALL | re.IGNORECASE,
)

# <session> 标签需要特殊处理:当用户文本在 <session> 标签内部时,
# 完整块剥离会连同用户文本一起删除。此模式仅去除外壳标签(保留内容),
# 用于首轮完整剥离结果为空时的二次回退提取。
_SESSION_TAG_WRAPPER = re.compile(r"</?session\b[^>]*>", flags=re.IGNORECASE)

# Slash command 子标签:用于识别 /commit、/review 等命令式调用,
# 合成"命令 + 参数"式标题。
_CMD_NAME_PATTERN = re.compile(r"<command-name>(.*?)</command-name>", flags=re.DOTALL)
_CMD_ARGS_PATTERN = re.compile(r"<command-args>(.*?)</command-args>", flags=re.DOTALL)
# 残留 command-* 包裹标签清除(command-message/command-stdout 等次要标签)。
_CMD_WRAPPER_PATTERN = re.compile(
    r"<command-[\w-]+>.*?</command-[\w-]+>", flags=re.DOTALL
)

# PI 的 Skill 调用：消息以整份 SKILL.md 的 <skill name="..."> 块开头，块后可跟参数；
# 与 slash command 同口径合成 "/名称 参数"。
_SKILL_INVOCATION_PATTERN = re.compile(
    r"^\s*<skill\s+name=\"(?P<name>[^\"]+)\"[^>]*>.*?</skill>(?P<args>.*)$",
    flags=re.DOTALL,
)

# <pasted_content> 仅剥外壳标签保留内容 — 粘贴体本身是真实用户输入。
_PASTED_CONTENT_WRAPPER = re.compile(r"</?pasted_content\b[^>]*>", re.IGNORECASE)

# [Image #N] 粘贴图片占位符 — 剥离后保留周边真实文本。
_IMAGE_PLACEHOLDER_PATTERN = re.compile(r"\[Image #\d+\]\s*", re.IGNORECASE)

# 空白折叠
_WHITESPACE_PATTERN = re.compile(r"\s+")


def sanitize_user_text(raw: str) -> str:
    """剔除 Claude Code 注入的系统级 XML 块,还原真实用户输入。

    处理顺序:
    1. Slash command 优先识别 — 若检测到 <command-name>,合成"命令 + 参数"
       式标题(因为残留文本通常为空,直接取标签内容更有意义)。
    2. 通用噪声剥离 — 移除已知白名单内的 system-reminder 等标签。
    3. <session> 二次回退 — 若首轮剥离后为空,说明用户文本可能在 <session>
       标签内部;此时仅去除外壳标签,保留内部文本再做噪声剥离。
    4. 残留 command-* 包裹清除 — 兜底去除 command-message 等次要标签。
    5. 前后空白归一化 — 折叠连续空白为单空格。
    """
    if not raw:
        return ""

    # 阶段一: slash command 短路
    cmd = _CMD_NAME_PATTERN.search(raw)
    if cmd:
        name = cmd.group(1).strip()
        args_match = _CMD_ARGS_PATTERN.search(raw)
        args = args_match.group(1).strip() if args_match else ""
        composed = f"{name} {args}".strip() if args else name
        if composed:
            return composed
    skill = _SKILL_INVOCATION_PATTERN.match(raw)
    if skill:
        args = _WHITESPACE_PATTERN.sub(" ", skill.group("args")).strip()
        return f"/{skill.group('name').strip()} {args}".strip()

    # 阶段二: 通用噪声剥离
    cleaned = _NOISE_TAG_PATTERN.sub("", raw)
    cleaned = _CMD_WRAPPER_PATTERN.sub("", cleaned)
    cleaned = _PASTED_CONTENT_WRAPPER.sub("", cleaned)
    cleaned = _IMAGE_PLACEHOLDER_PATTERN.sub("", cleaned)
    cleaned = _WHITESPACE_PATTERN.sub(" ", cleaned).strip()
    if cleaned:
        return cleaned

    # 阶段三: <session> 二次回退
    # 当首轮全部剥离为空时,用户文本很可能被 <session> 标签完整包裹。
    # 此时不去除 <session> 块,而是仅剥掉外壳标签,保留内部文本后重新剥离。
    if "<session" in raw.lower():
        inner = _SESSION_TAG_WRAPPER.sub("", raw)
        cleaned = _NOISE_TAG_PATTERN.sub("", inner)
        cleaned = _CMD_WRAPPER_PATTERN.sub("", cleaned)
        cleaned = _WHITESPACE_PATTERN.sub(" ", cleaned).strip()
        if cleaned:
            return cleaned

    return ""


# ── Session 标题提取: 多层级回退策略 ──────────────────────────────
#
# Level 1: user TEXT → 噪声剥离 → 首条非空文本 (原有逻辑)
# Level 2: user TOOL_RESULT → text 截取 → "[Tool output] <snippet>"
# Level 3: user IMAGE → 计数 → "[1 Image]" / "[N Images]"
# Level 4: 请求元数据 → tool_names → "[Tool call] Bash, Read"
#          （模型名兜底已移除：合成模型名无业务语义）
# ─────────────────────────────────────────────────────────────────


# ── 注入式 Prompt（agent-as-tool 模板）载荷提取 ──────────────────
#
# Agent harness（记忆压缩器、会话命名器等）以子会话形式调用模型，首条 user
# 消息是固定话术模板（如 "You are a memory relevance compressor..."），
# 模板头无区分度，真实业务载荷内嵌在 "User query:" 等分隔符之后。
# 家族表按序匹配：(opener, 家族标签, 载荷分隔符, 尾部样板截断)；
# 命中后剥模板头截载荷，产出 "[家族标签] 载荷" 形式标题。
_INJECTED_PROMPT_FAMILIES: tuple[
    tuple[re.Pattern[str], str, re.Pattern[str], re.Pattern[str] | None, bool], ...
] = (
    (
        re.compile(r"(?i)^you are a memory relevance compressor\b"),
        "[记忆压缩]",
        re.compile(r"(?i)\bUser query\s*[:：]\s*"),
        re.compile(r"(?i)\bRetrieved\s+\S+\s+context fragments\b"),
        False,
    ),
    (
        re.compile(r"(?i)^Name this chat\b"),
        "[会话命名]",
        re.compile(r"(?i)\bFirst request\s*[:：]\s*"),
        re.compile(r"(?i)\bThis is a naming-only task\b"),
        False,
    ),
    (
        re.compile(r"(?i)^Generate a short git branch name\b"),
        "[分支命名]",
        re.compile(r"(?i)\bUser request\s*[:：]\s*"),
        None,
        False,
    ),
    (
        re.compile(r"(?i)^Use the \S+ tool to run exactly this one command\b"),
        "[单命令]",
        re.compile(r"(?i)(?:\band nothing else|The command is)\s*[:：]\s*"),
        None,
        False,
    ),
    # 通用兜底：其余 "You are ..." 注入式模板。分隔符要求句界锚定（防止真实
    # persona 消息中句中的 "task:"/"query:" 误截断）；无分隔符时按真实输入
    # 处理（fallback_real_input=True），避免误伤手打 "You are ..." 的用户消息。
    (
        re.compile(r"(?i)^you are\b"),
        "[注入任务]",
        re.compile(
            r"(?i)(?:^|(?<=[.。!?\n]))\s*(?:User query|User request|First request)\s*[:：]\s*"
        ),
        re.compile(r"(?i)\bRetrieved\s+\S+\s+context fragments\b"),
        True,
    ),
)
# Orca 后台记忆整理：固定话术无载荷，整条换成固定标题并归入辅助调用。
_ORCA_TIDY_UP_TAG = "[记忆整理]"
AUXILIARY_TITLE_TAGS: tuple[str, ...] = (
    *(tag for _, tag, _, _, _ in _INJECTED_PROMPT_FAMILIES),
    _ORCA_TIDY_UP_TAG,
)


def is_auxiliary_title(title: str) -> bool:
    """标题是否为 harness 注入式辅助调用（会话命名、分支命名、记忆压缩等）的产物."""
    return any(title.startswith(f"{tag} ") for tag in AUXILIARY_TITLE_TAGS)


# task-notification 载荷凝缩：注入载荷常为 harness 的任务通知 XML 块，
# 其中的 <summary> 行（如 Agent "xx" finished）才是可扫读标识；
# 无 summary 时整块剥离后取残余文本。
_TASK_SUMMARY_PATTERN = re.compile(r"<summary>\s*(.*?)\s*</summary>", re.DOTALL)
_TASK_NOTIFICATION_BLOCK = re.compile(
    r"<task-notification\b[^>]*>.*?</task-notification>", re.DOTALL | re.IGNORECASE
)
# 未闭合的 <task-notification ...> 开标签兜底（块正则不生效时剥开头标签）。
_NOTIFICATION_OPEN_TAG = re.compile(r"<task-notification\b[^>]*>", re.IGNORECASE)
# 已知元数据标签：成对剥除时连同内文一起移除（id/路径/状态无扫读价值），
# 避免剥壳留内文产生孤立 id 残段。
_NOTIFICATION_ID_PAIRS = re.compile(
    r"<(?P<tag>task-id|tool-use-id|output-file|status|event|note)\b[^>]*>"
    r".*?</(?P=tag)>",
    re.DOTALL | re.IGNORECASE,
)
# 未成对的残余元数据标签（截断形态）与 summary 外壳：剥标签本身、保留 summary 内文。
_NOTIFICATION_ID_TAGS = re.compile(
    r"</?(?:task-id|tool-use-id|output-file|status|event|note|summary)\b[^>]*/?>",
    re.IGNORECASE,
)
# 实体转义形态的通知标记（&lt;task-notification / &gt;task-notification）：
# 仅命中时才对载荷做全量实体解码（legacy 无分号实体随之解码，属可接受代价），
# 其余载荷只做下方安全五元组的定向解码，避免 &not→¬ 类改写真实业务文本。
_ESCAPED_NOTIFICATION_MARK = re.compile(
    r"&(?:lt|gt|quot);/?(?:task-notification)", re.IGNORECASE
)
_SAFE_ENTITIES_MAP = {
    "&lt;": "<",
    "&gt;": ">",
    "&amp;": "&",
    "&quot;": '"',
    "&#39;": "'",
}
_SAFE_ENTITY_PATTERN = re.compile(
    "|".join(re.escape(k) for k in _SAFE_ENTITIES_MAP), re.IGNORECASE
)


def _condense_notification_payload(payload: str) -> str:
    """注入载荷为任务通知 XML 块时凝缩为可读文本，否则原样返回.

    ``<summary>`` 提取限定在 task-notification 块内（载荷正文自身出现的
    ``<summary>`` 字面量不触发凝缩）；块未闭合时退化为剥标签取残余文本。
    """
    if "<task-notification" not in payload.lower():
        return payload
    block = _TASK_NOTIFICATION_BLOCK.search(payload)
    if block:
        m = _TASK_SUMMARY_PATTERN.search(block.group(0))
        if m and m.group(1).strip():
            return m.group(1).strip()
    # 未闭合/无 summary 兜底：成对元数据标签连同内文剥除，summary 剥壳保内文，
    # 使残余文本与闭合块路径口径一致（无孤立 id 残段、无残留标签）。
    stripped = _TASK_NOTIFICATION_BLOCK.sub(" ", payload)
    stripped = _NOTIFICATION_OPEN_TAG.sub(" ", stripped)
    stripped = _NOTIFICATION_ID_PAIRS.sub(" ", stripped)
    stripped = _NOTIFICATION_ID_TAGS.sub(" ", stripped)
    return _WHITESPACE_PATTERN.sub(" ", stripped).strip()


def _extract_injected_prompt_title(cleaned: str) -> str | None:
    """注入式 Prompt 载荷标题提取.

    Returns:
        ``None`` — 非注入式消息（调用方按真实用户输入处理）；
        ``""`` — 命中注入家族但无载荷（模板全同质、无区分度，调用方应跳过该条）；
        ``str`` — ``[家族标签] 载荷`` 形式的标题。
    """
    for opener, tag, delim, tail, fallback_real_input in _INJECTED_PROMPT_FAMILIES:
        if not opener.search(cleaned):
            continue
        m = delim.search(cleaned)
        if not m:
            # 具名家族模板高度特异，无载荷即整条跳过；通用家族 opener 宽松，
            # 无载荷时按真实输入处理以免误伤手打 "You are ..." 的用户消息。
            return None if fallback_real_input else ""
        payload = cleaned[m.end() :]
        if tail:
            t = tail.search(payload)
            if t:
                payload = payload[: t.start()]
        # 实体解码分两档：转义形态的通知 XML 全量解码（先于凝缩守卫，转义形态
        # 需还原为字面标签才能被识别）；其余载荷仅定向解码带分号的安全实体
        # （&lt;/&gt;/&amp;/&quot;/&#39;），避免 html.unescape 的 HTML5 legacy
        # 无分号规则（&not→¬ 等）改写真实业务文本。
        has_escaped_notification = bool(_ESCAPED_NOTIFICATION_MARK.search(payload))
        if has_escaped_notification:
            payload = html.unescape(payload)
        payload = _condense_notification_payload(payload)
        if not has_escaped_notification:
            payload = _SAFE_ENTITY_PATTERN.sub(
                lambda m: _SAFE_ENTITIES_MAP[m.group(0).lower()], payload
            )
        unwrapped = unwrap_orca_envelope(payload)
        if unwrapped is not None:
            # 外层家族标签已标明辅助调用，去掉交接标签避免双标签
            payload = unwrapped.removeprefix(f"{_ORCA_HANDOFF_TAG} ")
        payload = _WHITESPACE_PATTERN.sub(" ", payload).strip()
        if not payload:
            return ""
        return f"{tag} {payload}"[:INJECTED_PAYLOAD_TITLE_MAX_LEN]
    return None


# ── CC 会话标题探测消息（session-title probe）载荷提取 ─────────
#
# Claude Code 在会话早期发送内部标题探测请求（haiku，querySource=
# generate_session_title），user 文本为固定指令模板，形态取自 CC 2.1.325
# 取证：可选未闭合 <session> 壳 + "Write the title in ..." 指令句；
# legacy 变体为裸 <session> 壳直接包裹真实输入。指令内嵌首条用户消息
# 原文时剥离指令取载荷；纯指令无载荷时跳过该条，待延迟补写回填。
# 此前靠 title_exempt_prefixes 配置豁免（且 <session> 前缀形态漏匹配，
# 历史库残留 256 条垃圾标题），现收敛为代码内建识别，配置可清零。
# CC 2.1.346 起压缩后续跑的会话，探测文本在指令句前多出
# <tools-used-before-summary> 压缩占位块；该块已入 _NOISE_TAG_PATTERN 白名单
# 剥离，剥离后指令句回到行首，识别锚点无需放宽。
_PROBE_SESSION_TAG_PREFIX = re.compile(r"^\s*<session\b[^>]*>\s*", re.IGNORECASE)
_PROBE_INSTRUCTION_OPEN = re.compile(r"^\s*Write the title in\b", re.IGNORECASE)
# 指令块句尾锚定（当前两代模板 + legacy 逗号变体）；未命中的未知变体
# 整条跳过（返回 ""），宁可延迟补写也不产出垃圾标题。
_PROBE_INSTRUCTION_BLOCK = re.compile(
    r"Write the title in\b.*?"
    r"(?:in their original form\.|the English of these instructions\.|wrote in,)\s*",
    re.DOTALL | re.IGNORECASE,
)


def extract_session_probe_payload(cleaned: str) -> str | None:
    """CC 标题探测消息 → 真实业务载荷.

    Returns:
        ``None`` — 非探测消息（调用方按真实用户输入/注入家族继续处理）；
        ``""`` — 探测指令无载荷（调用方跳过该条，靠延迟补写回填）；
        ``str`` — 剥离壳与指令后的真实载荷（首条用户消息原文）。
    """
    tag = _PROBE_SESSION_TAG_PREFIX.match(cleaned)
    text = cleaned[tag.end() :] if tag else cleaned
    if not _PROBE_INSTRUCTION_OPEN.match(text):
        # 裸 <session> 壳包裹真实输入（legacy 形态）：标签后即载荷
        if tag:
            return text.strip()
        return None
    stripped = _PROBE_INSTRUCTION_BLOCK.sub("", text, count=1)
    if stripped == text:
        # 指令块句尾锚定未命中（未知模板变体）：整条按无载荷跳过
        return ""
    return stripped.strip()


# ── Orca 注入模板拆包 ─────────────────────────────────────────
#
# Orca（多 Agent IDE）以首条 user 消息承载自身模板，原文直接成题会把模板头
# 当标题。形态取自 Orca agy-sessions / PI 转录实录（I-028），均为整条消息开头
# 锚定；换行可能已被折叠（历史标题回填按存量标题重推），规则不依赖行首。
_ORCA_CARRY_OPEN = re.compile(
    r"^\[Conversation context carried over from an earlier agent in this chat\.[^\]]*\]"
)
_ORCA_CARRY_END = re.compile(r"\[End of prior conversation context\.[^\]]*\]")
# Orca 旁注与 Agent 邮件附注：方括号整块剥除，旁注紧跟的 <<< … >>> 数据块一并剥除
_ORCA_NOTE = re.compile(
    r"\[(?:Orca:|Agent mail\.|Payload:|To give this worker more work:)[^\]]*\]"
    r"(?:\s*<<<.*?>>>)?",
    re.DOTALL,
)
_ORCA_TRANSCRIPT_ROLE = re.compile(r"\[(?:user|assistant|system|tool[^\]]*)\]")
_ORCA_MAIL_HEADER = re.compile(r"─{3,} From:")
_ORCA_MAIL_SUBJECT = re.compile(r"Subject:[ \t]*([^\n]+)")
_ORCA_MAIL_RULE = re.compile(r"─{3,}(?:[^\n─]*─{3,})?")
_ORCA_TRUNCATED = re.compile(r"<truncated \d+ bytes>")
_ORCA_DISPATCH_OPEN = re.compile(
    r"^You are working inside Orca, a multi-agent IDE\.", re.IGNORECASE
)
_ORCA_TASK_SECTION = re.compile(r"=== ?TASK ?===")
_ORCA_SECTION = re.compile(r"=== ?[A-Z][A-Z ]*[A-Z] ?===")
_ORCA_TASK_HEADING = re.compile(
    r"^(?:#+\s*)?(?:(?:任务|Task)\s*[:：]\s*)?", re.IGNORECASE
)
_ORCA_HANDOFF_OPEN = re.compile(
    r"^Continue work from the prior Orca session using the context below\."
)
_ORCA_HANDOFF_SESSION = re.compile(
    r"\bSession:[ \t]*(.+?)\s*(?:\n|Original working directory:|$)"
)
_ORCA_HANDOFF_TAG = "[续接]"
_ORCA_TIDY_UP_OPEN = re.compile(r"^Tidy-up: tidy your memory\b")


def _strip_orca_notes(text: str) -> str:
    text = _ORCA_NOTE.sub(" ", text)
    text = _ORCA_TRUNCATED.sub(" ", text)
    return _ORCA_MAIL_RULE.sub(" ", text).strip()


def _carry_over_payload(body: str) -> str:
    """上下文续接：结束标记后的新消息，无标记时取最后一个 [user] 段；Agent 邮件取主题."""
    end = _ORCA_CARRY_END.search(body)
    if end:
        segment = body[end.end() :]
    else:
        users = [
            m for m in _ORCA_TRANSCRIPT_ROLE.finditer(body) if m.group(0) == "[user]"
        ]
        if not users:
            return ""
        segment = body[users[-1].end() :]
        nxt = _ORCA_TRANSCRIPT_ROLE.search(segment)
        if nxt:
            segment = segment[: nxt.start()]
    if _ORCA_MAIL_HEADER.search(segment):
        subjects = _ORCA_MAIL_SUBJECT.findall(segment)
        if subjects:
            return subjects[-1].strip()
    return _strip_orca_notes(segment)


def unwrap_orca_envelope(raw: str) -> str | None:
    """Orca 注入模板 → 可成题文本.

    Returns:
        ``None`` — 非 Orca 模板（调用方按原文处理）；
        ``""`` — 命中模板但无可用载荷（调用方跳过该条）；
        ``str`` — 拆包后的文本（续接新消息、派发任务正文）或成品标题
        （``[续接] 原会话名``、``[记忆整理] …``），交回调用方继续清洗。
    """
    text = _NOISE_TAG_PATTERN.sub("", raw).strip()
    if _ORCA_CARRY_OPEN.match(text):
        payload = _carry_over_payload(text[_ORCA_CARRY_OPEN.match(text).end() :])
        nested = unwrap_orca_envelope(payload) if payload else None
        return payload if nested is None else nested
    if _ORCA_DISPATCH_OPEN.match(text):
        task = _ORCA_TASK_SECTION.search(text)
        if not task:
            return ""
        body = text[task.end() :]
        nxt = _ORCA_SECTION.search(body)
        if nxt:
            body = body[: nxt.start()]
        return _ORCA_TASK_HEADING.sub("", body.strip(), count=1).strip()
    if _ORCA_HANDOFF_OPEN.match(text):
        session = _ORCA_HANDOFF_SESSION.search(text)
        name = session.group(1).strip() if session else ""
        return f"{_ORCA_HANDOFF_TAG} {name}" if name else ""
    if _ORCA_TIDY_UP_OPEN.match(text):
        return f"{_ORCA_TIDY_UP_TAG} Orca 后台记忆整理"
    return None


def derive_title_from_user_texts(
    texts, exempt_prefixes: list[str] | None = None
) -> str:
    """从一批用户原始文本推导标题 — 供请求路径与历史回填共用.

    逐条清洗 → 豁免前缀跳过 → 注入式载荷提取 → 首条真实输入。
    豁免前缀同时作用于清洗文本与派生的注入式标题（豁免家族标签时
    跳过该条继续查找，而非丢弃整个 Level 1）。
    全部跳过时返回空串（调用方按无候选处理）。
    """
    prefixes = [p for p in (exempt_prefixes or []) if p]

    def _exempt(candidate: str) -> bool:
        if any(candidate.startswith(p) for p in prefixes):
            logger.debug(
                "Title candidate skipped by exempt prefix (snippet=%r)",
                candidate[:60],
            )
            return True
        return False

    for raw in texts:
        unwrapped = unwrap_orca_envelope(raw)
        if unwrapped is not None:
            if not unwrapped:
                continue
            raw = unwrapped
        cleaned = sanitize_user_text(raw)
        if not cleaned:
            continue
        # 整条消息即 harness 固定话术：背景任务通知 / 会话续接摘要，无区分度。
        if cleaned.startswith("<task-notification") or cleaned.startswith(
            "This session is being continued"
        ):
            continue
        if _exempt(cleaned):
            continue
        probe = extract_session_probe_payload(cleaned)
        if probe is not None:
            # 探测家族命中：载荷即真实首条输入，直接成题；
            # 无载荷/未知变体跳过该条，靠延迟补写回填。
            if probe and not _exempt(probe):
                return probe[:SESSION_TITLE_MAX_LEN]
            continue
        injected = _extract_injected_prompt_title(cleaned)
        if injected is None:
            return cleaned[:SESSION_TITLE_MAX_LEN]
        if injected and not _exempt(injected):
            return injected
    return ""


def extract_title_from_user_text(
    messages: list[CanonicalMessagePart],
    exempt_prefixes: list[str] | None = None,
) -> str:
    """Level 1: 从 user TEXT 部分提取经噪声剥离后的首条非空文本.

    ``exempt_prefixes`` 非空时，清洗后文本以任一前缀开头则跳过该输入、继续向后
    查找——用于过滤注入式 Prompt，避免其被误用作 Session 标题。匹配作用于
    ``sanitize_user_text`` 清洗后的纯文本（而非带 XML 标签的原始 raw）。
    注入式模板消息（agent-as-tool 话术）经 ``_extract_injected_prompt_title``
    剥离模板头、截取业务载荷；无载荷则跳过该条继续查找。
    """
    texts = [
        part.text
        for part in messages
        if part.role == "user" and part.type == CanonicalPartType.TEXT
    ]
    return derive_title_from_user_texts(texts, exempt_prefixes=exempt_prefixes)


__all__ = [
    "SESSION_TITLE_MAX_LEN",
    "FALLBACK_TITLE_MAX_LEN",
    "INJECTED_PAYLOAD_TITLE_MAX_LEN",
    "sanitize_user_text",
    "extract_session_probe_payload",
    "unwrap_orca_envelope",
    "derive_title_from_user_texts",
    "extract_title_from_user_text",
]
