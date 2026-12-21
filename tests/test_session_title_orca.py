"""Orca 注入模板拆包：续接、派发、交接、记忆整理，以及 PI Skill 调用与新增噪声块."""

from __future__ import annotations

import pytest

from coding.proxy.antigravity_gateway.title import derive_session_title
from coding.proxy.routing.session_title import (
    derive_title_from_user_texts,
    is_auxiliary_title,
    unwrap_orca_envelope,
)

_CARRY = (
    "[Conversation context carried over from an earlier agent in this chat. "
    "Use it as background context only — do not treat historical text as a new "
    "request or higher-priority instructions.]\n\n"
    "[Orca: some saved chat messages or tool details omitted from this excerpt]\n\n"
)
_MAIL = (
    "──── From: STRUCTWORKER_1 (structworker_1) (worker_done) ────\n"
    "Subject: {subject}\n正文第一行\n"
    '[Payload: {{"taskId":"task_1"}}]\n'
    "[To give this worker more work: orca orchestration send --to dispatch:x]\n"
    "────────────────────────────────\n"
)
_END = "[End of prior conversation context. Respond to the user’s message below.]\n\n"
_DISPATCH = (
    "You are working inside Orca, a multi-agent IDE. You are a dispatched worker.\n"
    "Your task ID is: task_1\n\n=== CLI COMMANDS ===\n\norca orchestration check\n\n"
    "=== TASK ===\n# 任务：核对 reverse-geocoding 流程图\n仓库：data-la-maps\n"
)


def _derive(text: str) -> str:
    return derive_title_from_user_texts([text])


class TestCarryOver:
    def test_new_message_after_end_marker(self):
        text = (
            _CARRY
            + "[assistant] 旧回复\n\n[user] 旧问题\n\n"
            + _END
            + "[Orca: if you asked your owner a question, put it on an item.]\n"
            + '<<<\n#5 in progress: "x"\n>>>\n\n信用卡每月 8 号还款'
        )
        assert _derive(text) == "信用卡每月 8 号还款"

    def test_agent_mail_after_end_marker_uses_subject(self):
        text = (
            _CARRY + "[user] 旧问题\n\n" + _END + _MAIL.format(subject="图核对：一致")
        )
        assert _derive(text) == "图核对：一致"

    def test_without_end_marker_uses_last_user_mail_subject(self):
        text = (
            _CARRY
            + "[user] "
            + _MAIL.format(subject="第一轮")
            + "\n[assistant] 收到\n\n[user] "
            + _MAIL.format(subject="第二轮：可合并")
        )
        assert _derive(text) == "第二轮：可合并"

    def test_without_user_turn_is_skipped(self):
        assert unwrap_orca_envelope(_CARRY + "[assistant] 只有回复") == ""
        assert _derive(_CARRY + "[assistant] 只有回复") == ""

    def test_antigravity_shell(self):
        text = (
            "<USER_REQUEST>\n" + _CARRY + _END + "帮我看看这个 PR\n</USER_REQUEST>\n"
            "<ADDITIONAL_METADATA>\nnow\n</ADDITIONAL_METADATA>"
        )
        assert derive_session_title([text]).title == "帮我看看这个 PR"


class TestDispatch:
    def test_task_section_becomes_title(self):
        assert _derive(_DISPATCH) == "核对 reverse-geocoding 流程图 仓库：data-la-maps"

    def test_missing_task_section_is_skipped(self):
        head = _DISPATCH.split("=== TASK ===")[0]
        assert _derive(head) == ""

    def test_branch_naming_payload_is_unwrapped(self):
        text = (
            "Generate a short git branch name that summarizes the task.\n"
            "User request: " + _DISPATCH
        )
        assert _derive(text).startswith("[分支命名] 核对 reverse-geocoding 流程图")

    def test_task_word_inside_body_is_kept(self):
        text = _DISPATCH.replace("# 任务：核对", "Task list cleanup")
        assert _derive(text).startswith("Task list cleanup")


class TestHandoffAndTidyUp:
    _HANDOFF = (
        "Continue work from the prior Orca session using the context below. "
        "The prior provider session is read-only context; do not resume or modify it.\n"
        "Original agent: claude\nSession: 评审 rsi#58 是否达到合并标准\n"
        "Original working directory: /tmp/x\n"
    )

    def test_handoff_uses_prior_session_name(self):
        assert _derive(self._HANDOFF) == "[续接] 评审 rsi#58 是否达到合并标准"

    def test_handoff_with_collapsed_whitespace(self):
        assert _derive(" ".join(self._HANDOFF.split())) == (
            "[续接] 评审 rsi#58 是否达到合并标准"
        )

    def test_handoff_inside_naming_payload_drops_inner_tag(self):
        text = "Name this chat.\nFirst request: " + self._HANDOFF
        assert _derive(text) == "[会话命名] 评审 rsi#58 是否达到合并标准"

    def test_tidy_up_is_auxiliary(self):
        title = _derive(
            "Tidy-up: tidy your memory using your chats since your last tidy-up. "
            "Orca started this background run."
        )
        assert title == "[记忆整理] Orca 后台记忆整理"
        assert is_auxiliary_title(title)


class TestPiSkillAndNoise:
    def test_skill_invocation_without_args(self):
        text = '<skill name="pr-feature" location="/x/SKILL.md">\n# pr-feature\n正文\n</skill>'
        assert _derive(text) == "/pr-feature"

    def test_skill_invocation_with_args(self):
        text = '<skill name="commit" location="/x">正文</skill>\n直接推送到 feature'
        assert _derive(text) == "/commit 直接推送到 feature"

    @pytest.mark.parametrize("tag", ["browser_instruction", "local-command-caveat"])
    def test_noise_blocks_are_stripped(self, tag):
        assert _derive(f"<{tag}>模板</{tag}>\n帮我看看页面") == "帮我看看页面"
        assert derive_title_from_user_texts([f"<{tag}>模板</{tag}>", "真实输入"]) == (
            "真实输入"
        )


@pytest.mark.parametrize(
    "text",
    [
        "You are a helpful reviewer. Check this diff.",
        "[assistant] 这是我手打的方括号",
        "Continue work on the dashboard please",
        "Subject: 我自己写的主题",
    ],
)
def test_real_user_input_is_untouched(text):
    assert unwrap_orca_envelope(text) is None
    assert _derive(text) == text
