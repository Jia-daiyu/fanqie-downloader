"""指令解析：把 QQ 消息文本变成结构化指令。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

ALIASES = {
    "help": "help", "帮助": "help", "说明": "help", "h": "help", "?": "help", "？": "help",
    "下载": "download", "下": "download", "dl": "download", "download": "download",
    "状态": "status", "查询": "status", "任务": "status", "st": "status", "status": "status",
    "取消": "cancel", "停止": "cancel", "c": "cancel", "cancel": "cancel",
    "版本": "version", "ver": "version", "version": "version",
}

HELP = """番茄小说下载器 · 指令

{prefix} 下载 <链接或ID> [范围]
    例：{prefix} 下载 https://fanqienovel.com/page/7276384138653862966
    例：{prefix} 下载 7276384138653862966 1-50
    范围写法：全部 / 1-50 / 50- / 前20

{prefix} 状态     查看任务进度
{prefix} 取消 [编号]   取消任务（不给编号=取消自己的全部）
{prefix} 版本     版本信息

说明：链接可直接从番茄 App/网页复制；未配置登录 Cookie 时，
免费额度之外的章节只能拿到试读片段。"""


@dataclass
class Command:
    name: str
    args: List[str] = field(default_factory=list)
    range_spec: str = ""
    raw: str = ""


def _strip_prefix(text: str, prefix: str) -> Optional[str]:
    t = text.strip()
    for p in (prefix, prefix.lstrip("/"), "番茄"):
        if not p:
            continue
        if t.startswith(p):
            return t[len(p):].strip()
    return None


def parse(text: str, prefix: str = "/番茄") -> Optional[Command]:
    body = _strip_prefix(text, prefix)
    if body is None:
        return None
    if not body:
        return Command("help", raw=text)
    parts = body.split()
    head = parts[0].lower()
    name = ALIASES.get(head) or ALIASES.get(head.strip("：:"))
    if not name:
        # 允许「番茄下载xxx」这种不带空格的写法
        for alias, target in ALIASES.items():
            if alias and body.startswith(alias):
                rest = body[len(alias):].strip()
                return Command(target, [rest] if rest else [], raw=text)
        return Command("help", raw=text)
    args = parts[1:]
    cmd = Command(name, args, raw=text)
    if name == "download" and args:
        # 范围可能写在最后：ID 或链接之后
        if len(args) >= 2:
            cmd.range_spec = args[-1]
            cmd.args = args[:-1]
        else:
            cmd.args = args
    return cmd


def parse_range(spec: str) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    """返回 (start, end, limit)。"""
    s = (spec or "").strip()
    if not s or s in ("全部", "all", "ALL"):
        return None, None, None
    m = re.fullmatch(r"前\s*(\d+)", s)
    if m:
        return None, None, int(m.group(1))
    m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", s)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        return min(lo, hi), max(lo, hi), None
    m = re.fullmatch(r"(\d+)\s*-", s)
    if m:
        return int(m.group(1)), None, None
    m = re.fullmatch(r"-\s*(\d+)", s)
    if m:
        return None, int(m.group(1)), None
    m = re.fullmatch(r"(\d+)", s)
    if m:
        return None, None, int(m.group(1))
    return None, None, None
