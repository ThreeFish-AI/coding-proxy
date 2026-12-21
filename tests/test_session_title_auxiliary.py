"""辅助会话标题判定：标签族与标题提取共用同一份家族表."""

from __future__ import annotations

import pytest

from coding.proxy.routing.session_title import (
    _INJECTED_PROMPT_FAMILIES,
    AUXILIARY_TITLE_TAGS,
    derive_title_from_user_texts,
    is_auxiliary_title,
)


def test_tags_derived_from_prompt_families():
    assert AUXILIARY_TITLE_TAGS == (
        *(tag for _, tag, _, _, _ in _INJECTED_PROMPT_FAMILIES),
        "[记忆整理]",
    )


@pytest.mark.parametrize(
    "title, expected",
    [
        ("[分支命名] File: README.md", True),
        ("[会话命名] 修一下登录", True),
        ("[记忆压缩] ", True),
        ("File: README.md", False),
        ("", False),
        ("[分支命名]无空格", False),
        ("xx [分支命名] ", False),
    ],
)
def test_is_auxiliary_title(title: str, expected: bool):
    assert is_auxiliary_title(title) is expected


def test_extracted_injected_title_is_auxiliary():
    title = derive_title_from_user_texts(
        [
            "Generate a short git branch name that summarizes the task.\nUser request: 重制 README 架构图"
        ]
    )
    assert title and is_auxiliary_title(title)
