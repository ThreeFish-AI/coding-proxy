"""对外接口快照：HTTP 路由、CLI 命令与参数、配置键与默认值.

清理内部代码时，这三样一个字都不该变；有意改接口时重录快照并在 diff 里逐行确认::

    UPDATE_INTERFACE_SNAPSHOT=1 uv run pytest tests/test_interface_snapshot.py
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from typer.main import get_command

from coding.proxy.cli import app as cli_app
from coding.proxy.config.schema import ProxyConfig
from coding.proxy.server.app import create_app

SNAPSHOT = Path(__file__).parent / "fixtures" / "interface_snapshot.txt"
# 凭据类字段只记有没有默认值，不把值抄进快照
_CREDENTIAL = re.compile(r"secret|client_id|api_key|(^|_)token$")


def _http() -> list[str]:
    # copilot / antigravity 启用时才注册 /api/reauth/*
    config = ProxyConfig.model_validate(
        {"vendors": [{"vendor": "copilot"}, {"vendor": "antigravity"}]}
    )
    return sorted(
        f"http {'/'.join(sorted(getattr(route, 'methods', None) or {'MOUNT'}))} "
        f"{getattr(route, 'path', '')}"
        for route in create_app(config).routes
    )


def _cli(command: Any, path: str) -> list[str]:
    lines = [
        f"cli {path} {param.param_type_name} {'|'.join(param.opts)}"
        f"{' required' if param.required else ''}"
        for param in command.params
        if not param.name.endswith("_completion")  # typer 自带
    ]
    for name, sub in sorted(getattr(command, "commands", {}).items()):
        lines += [f"cli {path} {name}", *_cli(sub, f"{path} {name}")]
    return lines


def _config(schema: dict[str, Any], defs: dict[str, Any], path: str = "") -> list[str]:
    lines: list[str] = []
    for key, prop in sorted(schema.get("properties", {}).items()):
        default = json.dumps(prop.get("default"), ensure_ascii=False, sort_keys=True)
        if isinstance(prop.get("default"), dict):
            default = "{...}"  # 子键在下面逐条列出
        elif prop.get("default") and _CREDENTIAL.search(key):
            default = "<有默认值>"
        lines.append(f"config {path}{key} = {default}")
        for node in (prop, prop.get("items", {}), *prop.get("anyOf", [])):
            if ref := node.get("$ref", "").rpartition("/")[2]:
                lines += _config(defs[ref], defs, f"{path}{key}.")
    return lines


def test_interface_matches_snapshot():
    schema = ProxyConfig.model_json_schema()
    current = [
        *_http(),
        *_cli(get_command(cli_app), "coding-proxy"),
        *_config(schema, schema["$defs"]),
    ]
    if os.environ.get("UPDATE_INTERFACE_SNAPSHOT"):
        SNAPSHOT.write_text("\n".join(current) + "\n", encoding="utf-8")
    assert current == SNAPSHOT.read_text(encoding="utf-8").splitlines()
