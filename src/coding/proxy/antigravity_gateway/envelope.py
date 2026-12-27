"""v1internal 信封旁路解析 — 仅用于记账，绝不改写请求/响应体.

Antigravity 的 Cloud Code ``v1internal`` 协议在标准 Gemini
``GenerateContentRequest`` / ``GenerateContentResponse`` 外包一层信封：

- 请求体：``{"project": "aicode-consumers", "requestId": ..., "model": ...,
  "userAgent": "antigravity", "requestType": ..., "request": {...}}``；
  会话身份在内层 ``request.systemInstruction`` 的
  ``Conversation ID: <uuid>`` 标签（信封 ``request.sessionId`` 字段恒为
  FNV-1a 空串常量，不可用作会话标识）；首个 user 回合的文本与 ``requestType``
  一并带出，供 :mod:`.title` 推导会话标题与 DEBUG 取证；
- 响应（流式 SSE 帧与非流式 JSON 同构）：
  ``{"response": <GenerateContentResponse>, "traceId": ..., "metadata": {}}``；
  真实流存在多行 ``data:``（pretty-printed JSON）与 CRLF 行尾，解析须按
  SSE 事件语义聚合。

本模块只做旁路（tee）解析供 ``usage_log`` 落账与 session 维度提取；
解析失败一律静默降级（空结果），不影响透传主链路。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from ..model.vendor import uncached_input_tokens
from ..passthrough_kernel import ExtractionResult
from ..routing.usage_parser import (
    append_usage_evidence,
    build_usage_evidence_records,
    set_uncached_input,
)

logger = logging.getLogger(__name__)

# systemInstruction 内的稳定会话标签（与 bili / Antigravity 逆向结论对齐）。
# 同一格式族还有 ``Conversation ID: <uuid>, Title: <title>``，但它只出现在
# ``conversationDetailsFromScopeItem``（把「被引用的其它会话」渲染进 prompt 的
# scope item），自我标识行（``UserInformationSection.Content``）恒为无 Title 形态；
# 因此会话身份只认无 Title 的行，带 Title 的行描述的是别的会话（#326 静态取证）。
_CONVERSATION_ID_RE = re.compile(
    r"Conversation ID:\s*([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12})(?![0-9a-fA-F-])(?!,[ \t]*Title:)"
)

# requestId 已知两种形态（服务端均接受）：
#   抓包原生:  agent/{uuid}
#   仓内 vendor 构造: agent/antigravity/{session 16hex}/{seq}
_REQUEST_ID_PREFIX = "agent/"

# role 与会话 key 前缀取自客户端请求，入日志前只留安全字符
_SAFE_LOG_TOKEN_RE = re.compile(r"[^A-Za-z0-9_.-]")


@dataclass(frozen=True)
class RequestEnvelope:
    """v1internal 请求信封的记账视图.

    ``user_texts`` 携带 prompt 文本，只供会话标题推导；本包的日志只记原因码、
    role / requestType 取值与长度，不记正文。
    """

    model: str = ""
    session_key: str = ""
    request_id: str = ""
    matched: bool = False
    # 首个 user Content 的文本 part（会话标题候选，见 :mod:`.title`）
    user_texts: tuple[str, ...] = ()
    # 信封 requestType（DEBUG 取证：无壳形态与 requestType 取值的关联，#329）
    request_type: str = ""
    # 无 user 文本时 contents 里出现过的 role（DEBUG 取证用）
    content_roles: tuple[str, ...] = ()

    @property
    def log_key(self) -> str:
        """会话 key 前 12 位的日志安全形态.

        ②③级回退 key 取自客户端 requestId，可能含换行等控制字符。
        """
        return _SAFE_LOG_TOKEN_RE.sub("?", self.session_key[:12])


def _extract_session_identity(body: dict[str, Any], request_id: str) -> str:
    """会话身份三级回退：Conversation ID 标签 → agent/antigravity/{sid}/{seq} → agent/{uuid}.

    ①级取 systemInstruction 里无 ``Title`` 后缀的 ``Conversation ID`` 行（带
    ``Title`` 的是被引用会话的描述，不是本会话）；②③级从 requestId 派生。
    """
    # ① systemInstruction 里的 Conversation ID 标签（跨端点稳定）
    request = body.get("request")
    if isinstance(request, dict):
        si = request.get("systemInstruction")
        if isinstance(si, dict):
            parts = si.get("parts")
            if isinstance(parts, list):
                for part in parts:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        m = _CONVERSATION_ID_RE.search(part["text"])
                        if m:
                            return m.group(1)
    # ②③ requestId 派生
    if request_id.startswith(_REQUEST_ID_PREFIX):
        remainder = request_id[len(_REQUEST_ID_PREFIX) :]
        segments = remainder.split("/")
        if segments and segments[0]:
            if segments[0] == "antigravity" and len(segments) >= 2 and segments[1]:
                return segments[1]  # agent/antigravity/{sid}/{seq}
            return segments[0]  # agent/{uuid}
    return ""


def _content_role(content: dict[str, Any]) -> str:
    """Content 的 role（小写；缺省按 user 语义记空串）."""
    role = content.get("role")
    return role.strip().lower() if isinstance(role, str) else ""


def _collect_user_texts(request: Any) -> tuple[str, ...]:
    """收集首个 user Content 的文本 part（会话标题候选）.

    只看 ``contents`` 里第一个 ``role`` 为 user 的 Content：会话开篇意图每请求
    稳定，也不会把长会话的全部 user 文本钉在内存里。无 ``text`` 键的 part
    （functionResponse / inlineData）与纯空白文本天然跳过；model 回合（含
    thought part）因 role 不为 user 不在收集范围。
    """
    contents = request.get("contents") if isinstance(request, dict) else None
    if not isinstance(contents, list):
        return ()
    for content in contents:
        if not isinstance(content, dict) or _content_role(content) not in ("", "user"):
            continue
        parts = content.get("parts")
        if not isinstance(parts, list):
            return ()
        return tuple(
            part["text"]
            for part in parts
            if isinstance(part, dict)
            and isinstance(part.get("text"), str)
            and part["text"].strip()
        )
    return ()


def _content_roles(request: Any) -> tuple[str, ...]:
    """``contents`` 里按序出现过的 role（缺省记 ``<unset>``），仅 DEBUG 取证用."""
    contents = request.get("contents") if isinstance(request, dict) else None
    roles: list[str] = []
    for content in contents if isinstance(contents, list) else []:
        role = _content_role(content) if isinstance(content, dict) else ""
        label = _SAFE_LOG_TOKEN_RE.sub("?", role)[:32] if role else "<unset>"
        if label not in roles:
            roles.append(label)
        if len(roles) >= 8:
            break
    return tuple(roles)


def parse_request_envelope(body_bytes: bytes | None) -> RequestEnvelope:
    """从请求体提取 ``model`` / ``session_key`` / ``requestId`` 与会话标题候选.

    body 非 JSON / 非 dict → 空信封。缺 ``model`` 或 ``request`` 键的非信封形态
    （如 countTokens 的精简体）→ ``matched=False``；``model`` / ``session_key`` /
    ``requestId`` 与标题候选仍按 body 实际内容带出（缺失即为空），是否成题由
    调用方按 ``session_key`` 决定。
    """
    if not body_bytes:
        return RequestEnvelope()
    try:
        body = json.loads(body_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return RequestEnvelope()
    if not isinstance(body, dict):
        return RequestEnvelope()

    request_id = body.get("requestId")
    request_id = request_id if isinstance(request_id, str) else ""
    request_type = body.get("requestType")
    request = body.get("request")
    session_key = _extract_session_identity(body, request_id)
    user_texts = _collect_user_texts(request)

    model = body.get("model")
    matched = isinstance(model, str) and bool(model) and "request" in body
    return RequestEnvelope(
        model=model if isinstance(model, str) else "",
        session_key=session_key,
        request_id=request_id,
        matched=matched,
        user_texts=user_texts,
        request_type=(
            _SAFE_LOG_TOKEN_RE.sub("?", request_type)[:32]
            if isinstance(request_type, str)
            else ""
        ),
        # 带 session_key 却没有 user 文本时才取 role 分布（定位 wire 形态异常）
        content_roles=(
            _content_roles(request) if session_key and not user_texts else ()
        ),
    )


_EXTRA_KEY_MAP: dict[str, str] = {
    "thoughtsTokenCount": "thoughts_tokens",
    "toolUsePromptTokenCount": "tool_use_prompt_tokens",
}


def _set_if_nonzero(d: dict[str, Any], key: str, value: Any) -> None:
    """与 routing.usage_parser._set_if_nonzero 同语义：零值/None 不覆盖."""
    if isinstance(value, (int, float)) and value:
        d[key] = int(value)


def _unwrap_response(body: dict[str, Any]) -> dict[str, Any]:
    """兼容 ``{response: {...}}`` 信封与裸 Gemini 响应两种形态."""
    resp = body.get("response")
    return resp if isinstance(resp, dict) else body


def extract_v1internal_usage(body: dict[str, Any]) -> ExtractionResult:
    """非流式响应 usage 抽取 — 兼容信封 / 裸两种形态，含 countTokens."""
    payload = _unwrap_response(body)
    request_id = _as_str(payload.get("responseId")) or _as_str(body.get("traceId"))
    model_served = _as_str(payload.get("modelVersion"))

    um = payload.get("usageMetadata")
    if not isinstance(um, dict):
        # countTokens 形态：{"totalTokens": N}（与 native gemini extractor 口径一致）
        total = _as_int(payload.get("totalTokens"))
        if total:
            return ExtractionResult(
                input_tokens=total,
                request_id=request_id,
                model_served=model_served,
                raw_usage={"totalTokens": total},
                evidence_kind="v1internal_count_tokens",
            )
        return ExtractionResult(request_id=request_id, model_served=model_served)

    result = ExtractionResult(
        input_tokens=uncached_input_tokens(
            _as_int(um.get("promptTokenCount")),
            _as_int(um.get("cachedContentTokenCount")),
        ),
        output_tokens=_as_int(um.get("candidatesTokenCount")),
        cache_read_tokens=_as_int(um.get("cachedContentTokenCount")),
        request_id=request_id,
        model_served=model_served,
        raw_usage=dict(um),
        evidence_kind="v1internal_usage_metadata",
    )
    result.source_field_map = {
        "input_tokens": "promptTokenCount",
        "output_tokens": "candidatesTokenCount",
        "cache_read_tokens": "cachedContentTokenCount",
    }
    # 与流式累加器/仓内 gemini 抽取器同口径：规范 snake_case 键
    for src_key in ("thoughtsTokenCount", "toolUsePromptTokenCount", "totalTokenCount"):
        v = _as_int(um.get(src_key))
        if v:
            key = _EXTRA_KEY_MAP.get(src_key, "total_token_count")
            result.extra_usage[key] = v
    return result


# 事件分隔 = 空行（允许行间空白符）；对字节流切分，完整事件才解码（多字节安全）
_EVENT_SEPARATOR_RE = re.compile(rb"\r?\n[ \t]*\r?\n")


def _event_payload(event_text: str) -> str:
    """单事件内的 data payload — 多条 ``data:`` 行按 SSE 规范以 ``\\n`` 拼接."""
    data_lines: list[str] = []
    for raw_line in event_text.split("\n"):
        line = raw_line.rstrip("\r")
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
        # 其他行（event:/comment/字段）忽略
    return "\n".join(data_lines)


class V1InternalStreamAccumulator:
    """v1internal SSE 流式 usage 累加器.

    帧形态 ``data: {"response": {"usageMetadata": ..., "modelVersion": ...,
    "responseId": ...}, "traceId": ...}``；兼容裸 Gemini 帧（顶层
    ``usageMetadata``）。按 SSE 事件语义解析：跨 chunk 缓冲不完整事件
    （网络读取边界可能切断帧）、聚合多行 ``data:``（pretty JSON）、
    兼容 CRLF 行尾；累加键与 ``StreamingUsageAccumulator`` 一致，终结时
    经 ``build_usage_evidence_records`` 生成 evidence。
    """

    def __init__(self) -> None:
        self._usage: dict[str, Any] = {}
        self._carry = b""  # 跨 chunk 的不完整事件字节（避免多字节字符被截断解码）

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        try:
            buf = self._carry + chunk
            # 仅处理以空行收尾的完整事件（字节级切分，多字节字符不被截断解码）；
            # 尾部残缺留待下一 chunk
            parts = _EVENT_SEPARATOR_RE.split(buf)
            self._carry = parts.pop()
            for event_bytes in parts:
                self._feed_event_text(event_bytes.decode("utf-8", errors="ignore"))
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("v1internal stream usage parse failed: %s", exc)

    def _feed_event_text(self, event_text: str) -> None:
        payload = _event_payload(event_text).strip()
        if not payload or payload == "[DONE]":
            return
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            return
        if isinstance(data, dict):
            self._feed_event(data)

    def _feed_event(self, data: dict[str, Any]) -> None:
        payload_frame = _unwrap_response(data)
        u = self._usage
        # 元数据（responseId / modelVersion）在任意帧提取，不依赖 usage 帧
        if not u.get("request_id"):
            rid = _as_str(payload_frame.get("responseId")) or _as_str(
                data.get("traceId")
            )
            if rid:
                u["request_id"] = rid
        model = _as_str(payload_frame.get("modelVersion"))
        if model:
            u["model_served"] = model
        um = payload_frame.get("usageMetadata")
        if not isinstance(um, dict):
            return
        _set_if_nonzero(u, "output_tokens", um.get("candidatesTokenCount"))
        _set_if_nonzero(u, "cache_read_tokens", um.get("cachedContentTokenCount"))
        set_uncached_input(u, _as_int(um.get("promptTokenCount")))
        extra = u.setdefault("extra_usage", {})
        if isinstance(extra, dict):
            for k, extra_key in _EXTRA_KEY_MAP.items():
                v = _as_int(um.get(k))
                if v:
                    extra[extra_key] = v
        # 与 native 通道同口径：每个 usage 帧追加 evidence 条目（finalize 消费）
        append_usage_evidence(
            u,
            evidence_kind="v1internal_usage_metadata",
            raw_usage=dict(um),
            request_id=_as_str(payload_frame.get("responseId"))
            or _as_str(data.get("traceId")),
            model_served=_as_str(payload_frame.get("modelVersion")),
        )

    def finalize(
        self, *, vendor: str, model_served: str, request_id: str = ""
    ) -> tuple[ExtractionResult, list[dict[str, Any]]]:
        """终结并生成 ExtractionResult + evidence 记录列表（冲刷残余缓冲）."""
        if self._carry.strip():
            try:
                self._feed_event_text(self._carry.decode("utf-8", errors="ignore"))
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("v1internal carry flush failed: %s", exc)
            self._carry = b""
        u = self._usage
        extra = u.get("extra_usage", {})
        if not isinstance(extra, dict):
            extra = {}
        result = ExtractionResult(
            input_tokens=_as_int(u.get("input_tokens")),
            output_tokens=_as_int(u.get("output_tokens")),
            cache_read_tokens=_as_int(u.get("cache_read_tokens")),
            request_id=_as_str(u.get("request_id")) or request_id,
            model_served=_as_str(u.get("model_served")) or model_served,
            extra_usage=dict(extra),
            evidence_kind="v1internal_stream_usage",
        )
        evidence = build_usage_evidence_records(
            u,
            vendor=vendor,
            model_served=result.model_served or model_served,
            request_id=result.request_id or request_id,
        )
        return result, evidence


def _as_int(v: Any) -> int:
    if isinstance(v, bool):
        return 0
    if isinstance(v, (int, float)) and v > 0:
        return int(v)
    return 0


def _as_str(v: Any) -> str:
    return v if isinstance(v, str) else ""


__all__ = [
    "RequestEnvelope",
    "V1InternalStreamAccumulator",
    "extract_v1internal_usage",
    "parse_request_envelope",
]
