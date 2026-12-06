"""离线自检：用假 OneBot 端跑通「指令 → 排队 → 下载 → 回传」全链路。

不连 QQ、不需要 NapCat，只验证接入层逻辑与下载器是否协同正常。

    python qqbot/selfcheck.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qqbot.commands import parse, parse_range  # noqa: E402
from qqbot.downloader import Downloader  # noqa: E402
from qqbot.onebot import OneBot  # noqa: E402
from qqbot.server import Bot  # noqa: E402
from qqbot.settings import Settings  # noqa: E402

BOOK = "7276384138653862966"   # 《我不是戏神》


class FakeAPI(OneBot):
    """记录所有外发动作，不真的联网。"""

    def __init__(self) -> None:
        self.sent: list = []
        self.uploads: list = []

    def send_group(self, group_id, message):
        self.sent.append(("group", group_id, message))
        return {}

    def send_private(self, user_id, message):
        self.sent.append(("private", user_id, message))
        return {}

    def upload_group_file(self, group_id, file, name, folder=None):
        self.uploads.append(("group", group_id, name, file))
        return {}

    def upload_private_file(self, user_id, file, name):
        self.uploads.append(("private", user_id, name, file))
        return {}


def text_of(message) -> str:
    if isinstance(message, str):
        return message
    return "".join(str((s.get("data") or {}).get("text") or "")
                   for s in message if isinstance(s, dict))


def check_commands() -> list:
    fails = []
    cases = [
        ("/番茄 帮助", "help", "", []),
        ("番茄下载 7276384138653862966", "download", "", ["7276384138653862966"]),
        ("/番茄 下载 7276384138653862966 1-50", "download", "1-50",
         ["7276384138653862966"]),
        ("/番茄 状态", "status", "", []),
        ("/番茄 取消 3", "cancel", "", ["3"]),
        ("/番茄 版本", "version", "", []),
        ("随便说点啥", None, "", []),
    ]
    for raw, name, rng, args in cases:
        cmd = parse(raw)
        got = (cmd.name, cmd.range_spec, cmd.args) if cmd else None
        want = (name, rng, args) if name else None
        if got != want:
            fails.append(f"指令解析 {raw!r} -> {got}，期望 {want}")
    ranges = [
        ("全部", (None, None, None)),
        ("1-50", (1, 50, None)),
        ("50-", (50, None, None)),
        ("-20", (None, 20, None)),
        ("前20", (None, None, 20)),
        ("30", (None, None, 30)),
    ]
    for spec, want in ranges:
        got = parse_range(spec)
        if got != want:
            fails.append(f"范围解析 {spec!r} -> {got}，期望 {want}")
    return fails


def check_unidbg_parse() -> list:
    """验证 unidbg 批量响应的解析。"""
    fake = {
        "code": 0, "message": "success",
        "data": {
            "bookId": "X",
            "chapters": {
                "item_1": {"chapterName": "第一章", "txtContent": "第一段\n第二段"},
                "item_2": {"chapterName": "第二章", "txtContent": "只有一段", "wordCount": 3},
            },
        },
    }
    got = Downloader.parse_unidbg_batch(fake)
    want = {"item_1": ("第一章", "第一段\n第二段"), "item_2": ("第二章", "只有一段")}
    fails = []
    if got != want:
        fails.append(f"unidbg 批量解析 -> {got}，期望 {want}")
    empty = Downloader.parse_unidbg_batch({"code": -1, "data": None})
    if empty:
        fails.append(f"unidbg 失败码应返回空，得到 {empty}")
    return fails


def main() -> int:
    fails = check_commands() + check_unidbg_parse()
    print(f"[selfcheck] 指令/范围/批量解析：{'通过' if not fails else '失败'}")
    for line in fails:
        print("   ", line)

    tmp = Path(tempfile.mkdtemp(prefix="qqbot-check-"))
    cfg = Settings(
        output_dir=str(tmp),
        jobs=4,
        format="txt",
        upload=True,
        max_chapters=5,
        cooldown=0,
        backend="direct",
        progress_step=1,
        progress_min_interval=0,
        admin_users=[10001],
    )
    bot = Bot(cfg)
    bot.api = FakeAPI()

    group_event = {
        "post_type": "message", "message_type": "group", "self_id": 999,
        "group_id": 55555, "user_id": 10001,
        "message": [{"type": "text", "data": {"text": f"/番茄 下载 {BOOK} 前2"}}],
    }
    print("[selfcheck] 注入群消息：/番茄 下载 <id> 前2")
    bot.handle_event(group_event)

    deadline = time.time() + 180
    job = None
    while time.time() < deadline:
        active = bot.jobs.active()
        jobs = bot.jobs.snapshot()
        if jobs:
            job = jobs[0]
            if job.status in ("done", "failed", "cancelled"):
                break
        time.sleep(1)

    if job is None:
        print("[selfcheck] 失败：任务未创建")
        return 1
    print(f"[selfcheck] 任务状态={job.status} 进度={job.done}/{job.total} "
          f"失败={job.failed}")
    if job.status == "failed":
        print("   错误：", job.error)
        return 1

    files = sorted(p.name for p in tmp.rglob("*.txt"))
    print(f"[selfcheck] 产出文件：{files}")
    sent = [text_of(m) for _, _, m in bot.api.sent]
    print(f"[selfcheck] 发送消息 {len(sent)} 条，上传 {len(bot.api.uploads)} 个")
    for line in sent[-3:]:
        print("   >", line.replace("\n", " | ")[:110])

    ok = bool(files) and all("完成" in s or "进度" in s or "受理" in s for s in [sent[-1]]) \
        if sent else False
    if not files:
        print("[selfcheck] 失败：没有生成文件")
        return 1
    if bot.api.uploads and job.status == "done":
        print(f"[selfcheck] 上传动作：{bot.api.uploads}")
    print("[selfcheck] " + ("通过" if job.status == "done" else "完成但状态异常"))
    return 0 if job.status == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
