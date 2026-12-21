"""回填脚本 loader 单元测试.

覆盖 :mod:`scripts.backfill_session_titles` 的转录抽取契约：
- isMeta / sidechain 行过滤
- CC 本地 slash 命令记录（caveat 行之外的 command-name / stdout 行）丢弃
- 有效候选计数上限（包装行不占额度）
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SCRIPT = (
    Path(__file__).resolve().parent.parent / "scripts" / "backfill_session_titles.py"
)
_spec = importlib.util.spec_from_file_location("backfill_session_titles", _SCRIPT)
backfill = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(backfill)


def _write_transcript(tmp_path: Path, entries: list[dict]) -> Path:
    path = tmp_path / "session.jsonl"
    path.write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in entries), encoding="utf-8"
    )
    return path


def _user(content, **flags) -> dict:
    entry = {"type": "user", "message": {"content": content}}
    entry.update(flags)
    return entry


class TestLoadUserTexts:
    def test_filters_is_meta_and_sidechain(self, tmp_path):
        path = _write_transcript(
            tmp_path,
            [
                _user("meta 行", isMeta=True),
                _user("sidechain 行", isSidechain=True),
                _user("真实输入"),
            ],
        )
        assert backfill.load_user_texts(path) == ["真实输入"]

    def test_drops_local_command_records(self, tmp_path):
        """前驱为 isMeta caveat 的本地 command-name 行与 stdout 回显被丢弃."""
        path = _write_transcript(
            tmp_path,
            [
                _user(
                    "<local-command-caveat>not sent to you as a request</local-command-caveat>",
                    isMeta=True,
                ),
                _user(
                    "<command-name>/model</command-name>\n<command-args>opus</command-args>"
                ),
                _user("<local-command-stdout>ok</local-command-stdout>"),
                _user("真实任务输入"),
            ],
        )
        assert backfill.load_user_texts(path) == ["真实任务输入"]

    def test_keeps_api_sent_slash_command_expansion(self, tmp_path):
        """无 caveat 前驱的 command-name 记录是 API-sent 命令展开,必须保留,
        交由 _sanitize_user_text 合成与请求路径一致的「命令 + 参数」标题."""
        path = _write_transcript(
            tmp_path,
            [
                _user(
                    "<command-message>commit</command-message>"
                    "<command-name>/commit</command-name>"
                    "<command-args>fix: 修复标题</command-args>"
                    "（展开的命令正文内容）"
                ),
                _user("后续普通消息"),
            ],
        )
        texts = backfill.load_user_texts(path)
        assert len(texts) == 2
        from coding.proxy.routing.session_title import derive_title_from_user_texts

        assert derive_title_from_user_texts(texts) == "/commit fix: 修复标题"

    def test_collects_text_blocks_from_list_content(self, tmp_path):
        path = _write_transcript(
            tmp_path,
            [
                _user(
                    [
                        {"type": "text", "text": "第一段"},
                        {
                            "type": "tool_result",
                            "tool_use_id": "t1",
                            "content": "ignored",
                        },
                        {"type": "text", "text": "第二段"},
                    ]
                ),
            ],
        )
        assert backfill.load_user_texts(path) == ["第一段", "第二段"]

    def test_effective_candidate_cap_excludes_wrappers(self, tmp_path):
        """上限计有效候选：30 条包装行不挤占真实输入额度."""
        entries = [
            _user("<local-command-stdout>x</local-command-stdout>") for _ in range(40)
        ]
        entries.append(_user("真实任务输入"))
        assert backfill.load_user_texts(_write_transcript(tmp_path, entries)) == [
            "真实任务输入"
        ]

    def test_empty_and_unreadable_paths(self, tmp_path):
        empty = tmp_path / "empty.jsonl"
        empty.write_text("", encoding="utf-8")
        assert backfill.load_user_texts(empty) == []
        assert backfill.load_user_texts(tmp_path / "missing.jsonl") == []


class TestIsLocalCommandRecord:
    @pytest.mark.parametrize(
        ("text", "prev_caveat", "expected"),
        [
            ("<command-name>/model</command-name>", True, True),
            ("<command-message>model</command-message>", True, True),
            ("<command-name>/commit</command-name>", False, False),
            ("  <local-command-stdout>ok</local-command-stdout>", False, True),
            ("<local-command-caveat>x</local-command-caveat>", False, True),
            ("<command-args>opus</command-args>", True, False),
            ("普通用户消息", True, False),
            ("", True, False),
        ],
    )
    def test_patterns(self, text, prev_caveat, expected):
        assert (
            backfill._is_local_command_record(text, prev_is_meta_caveat=prev_caveat)
            is expected
        )


class TestParseSessionId:
    """session_key 形态鲁棒性：dict / JSON 标量 / 非 JSON 裸 UUID（F2）."""

    def test_dict_form(self):
        key = '{"device_id":"d","account_uuid":"a","session_id":"abc-123"}'
        assert backfill.parse_session_id(key) == "abc-123"

    def test_dict_without_session_id(self):
        assert backfill.parse_session_id('{"other":"x"}') == ""

    @pytest.mark.parametrize(
        "key",
        ['"10086"', "10086", "true", "null"],
    )
    def test_json_scalar_form_returns_original(self, key):
        assert backfill.parse_session_id(key) == key

    def test_bare_uuid_form_returns_original(self):
        key = "ec4253e6-257a-4a4f-98db-0ffe1e6481ef"
        assert backfill.parse_session_id(key) == key


class TestRederiveStoredTitle:
    """--only-dirty 的存量标题重推：干净标题不变，脏标题按现行规则重推."""

    @pytest.mark.parametrize(
        "old",
        ["修一下登录", "/commit", "[分支命名] 重制 README 架构图", "[Tool output] ok"],
    )
    def test_clean_titles_are_stable(self, old):
        assert backfill.rederive_stored_title(old, []) == old

    def test_auxiliary_payload_is_unwrapped(self):
        old = (
            "[分支命名] You are working inside Orca, a multi-agent IDE. "
            "Your task ID is: task_1 === TASK === # 任务：核对流程图"
        )
        assert backfill.rederive_stored_title(old, []) == "[分支命名] 核对流程图"

    def test_truncated_template_yields_empty(self):
        old = (
            "You are working inside Orca, a multi-agent IDE. You are a dispatched "
            "worker. Your coordinator's Orca session ID is: x"
        )
        assert backfill.rederive_stored_title(old, []) == ""


def test_pi_transcript_loader(tmp_path):
    cwd_dir = tmp_path / "sessions" / "--Users-x--"
    cwd_dir.mkdir(parents=True)
    path = cwd_dir / "2026-12-20T00-00-00-000Z_01a2.jsonl"
    entries = [
        {"type": "session", "id": "01a2"},
        {
            "type": "message",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "Tidy-up: tidy your memory using your chats.",
                    }
                ],
            },
        },
    ]
    path.write_text("\n".join(json.dumps(e) for e in entries), encoding="utf-8")
    assert backfill.build_pi_index(tmp_path / "sessions") == {"01a2": path}
    assert (
        backfill.derive_from_pi_transcript(path, []) == "[记忆整理] Orca 后台记忆整理"
    )


def test_agy_transcript_prefers_full_log(tmp_path):
    logs = tmp_path / "h" / "brain" / "sid-1" / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    entry = {
        "type": "USER_INPUT",
        "content": "<USER_REQUEST>\n真实请求\n</USER_REQUEST>",
    }
    (logs / "transcript.jsonl").write_text("{}", encoding="utf-8")
    (logs / "transcript_full.jsonl").write_text(json.dumps(entry), encoding="utf-8")
    index = backfill.build_agy_index(tmp_path)
    assert index == {"sid-1": logs / "transcript_full.jsonl"}
    assert backfill.derive_from_agy_transcript(index["sid-1"], []) == "真实请求"
