"""Nextcloud paths are relative to Versions; resolve templates once per run."""
from __future__ import annotations

import re
from datetime import datetime
from string import Formatter
from zoneinfo import ZoneInfo

PUBLIC_ROOT = "/public/Versions/"
VARIABLES = frozenset({"date", "version", "branch", "run_id"})


def relative_path(value: object) -> str:
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > 1024:
        raise ValueError("上传目录必须是 Versions 内的相对路径（最长 1024 字节）")
    if value.startswith("/") or "\\" in value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("上传目录不能包含绝对路径、反斜杠或控制字符")
    if any(p in {"", ".", ".."} or len(p.encode("utf-8")) > 255 for p in value.split("/")):
        raise ValueError("上传目录不能包含空目录、.、..，单层目录最长 255 字节")
    return value


def path_template(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("目录规则必须是文本")
    value = value.strip()
    try:
        fields = list(Formatter().parse(value))
    except ValueError as exc:
        raise ValueError("目录变量格式错误") from exc
    for _, name, spec, conversion in fields:
        if name is not None and (name not in VARIABLES or spec or conversion):
            raise ValueError("目录仅支持 {date}、{version}、{branch}、{run_id} 四个变量")
    # Literal braces are intentionally unsupported, keeping UI and CI unambiguous.
    probe = value.format(**dict.fromkeys(VARIABLES, "preview"))
    if "{" in probe or "}" in probe:
        raise ValueError("目录包含未知变量或多余的大括号")
    relative_path(probe)
    return value


def resolve_path(template: str, *, version: str, branch: str, run_id: str, now: datetime) -> str:
    template = path_template(template)
    branch = re.sub(r"[^\w.-]+", "-", branch, flags=re.UNICODE).strip(".-") or "branch"
    values = {"date": now.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d"),
              "version": version, "branch": branch, "run_id": run_id}
    if any(not values[name] for _, name, _, _ in Formatter().parse(template) if name):
        raise ValueError("目录变量尚未确定，请先选择分支并计算版本")
    return relative_path(template.format(**values))
