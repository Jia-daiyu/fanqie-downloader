"""事件接入 + 指令路由 + 文件回传。"""
from __future__ import annotations

import json
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import List, Optional

from fanqie.book import parse_book_id

from .commands import HELP, parse, parse_range
from .downloader import get_decoder
from .jobs import Job, JobManager
from .onebot import OneBot, OneBotError
from .quota import Quota
from .settings import Settings

VERSION = "1.0.0"


def _event_text(event: dict) -> str:
    msg = event.get("message")
    if isinstance(msg, str):
        return msg
    if isinstance(msg, list):
        out = []
        for seg in msg:
            if isinstance(seg, dict) and seg.get("type") == "text":
                out.append(str((seg.get("data") or {}).get("text") or ""))
        return "".join(out)
    return str(event.get("raw_message") or "")


class Bot:
    def __init__(self, cfg: Settings) -> None:
        self.cfg = cfg
        self.api = OneBot(cfg.onebot_api, cfg.token)
        self.jobs = JobManager(cfg, on_progress=self._on_progress,
                               on_finish=self._on_finish)
        self.quota = Quota(cfg)
        self._cool: dict[int, float] = {}
        self._cool_lock = threading.Lock()
        threading.Thread(target=self._warmup, daemon=True).start()

    # ------------------------------------------------------------------ 预热
    @staticmethod
    def _warmup() -> None:
        try:
            get_decoder()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 发消息
    def _reply(self, event: dict, text: str, at: bool = True) -> None:
        try:
            if event.get("message_type") == "group":
                msg: List[dict] = []
                if at:
                    msg.append(OneBot.at(int(event.get("user_id") or 0)))
                    msg.append(OneBot.text(" "))
                msg.append(OneBot.text(text))
                self.api.send_group(int(event["group_id"]), msg)
            else:
                self.api.send_private(int(event.get("user_id") or 0), text)
        except OneBotError as exc:
            print(f"[qqbot] 回复失败: {exc}", flush=True)

    def _notify_job(self, job: Job, text: str) -> None:
        try:
            if job.scope == "group":
                self.api.send_group(job.target, text)
            else:
                self.api.send_private(job.target, text)
        except OneBotError as exc:
            print(f"[qqbot] 任务消息发送失败: {exc}", flush=True)

    # ------------------------------------------------------------------ 事件入口
    def handle_event(self, event: dict) -> None:
        if not isinstance(event, dict):
            return
        if event.get("post_type") != "message":
            return
        if event.get("message_type") not in ("group", "private"):
            return
        if int(event.get("user_id") or 0) == int(event.get("self_id") or -1):
            return
        text = _event_text(event).strip()
        if not text:
            return
        if event.get("message_type") == "group" and not self.cfg.group_allowed(
            int(event.get("group_id") or 0)
        ):
            return
        cmd = parse(text, self.cfg.prefix)
        if cmd is None:
            return
        handler = getattr(self, f"_cmd_{cmd.name}", None)
        if handler is None:
            self._reply(event, HELP.format(prefix=self.cfg.prefix))
            return
        try:
            handler(event, cmd)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            self._reply(event, "指令执行出错，请查看服务端日志")

    # ------------------------------------------------------------------ 指令
    def _cmd_help(self, event: dict, cmd) -> None:
        self._reply(event, HELP.format(prefix=self.cfg.prefix))

    def _cmd_version(self, event: dict, cmd) -> None:
        active = len(self.jobs.active())
        backend = self.cfg.backend
        cookie = "已配置" if self.cfg.cookie else "未配置（仅免费额度）"
        self._reply(event, f"番茄下载器 v{VERSION}\n后端: {backend}\n"
                           f"登录 Cookie: {cookie}\n进行中任务: {active}\n"
                           f"{self.quota.summary()}")

    def _cmd_status(self, event: dict, cmd) -> None:
        uid = int(event.get("user_id") or 0)
        jobs = [j for j in self.jobs.snapshot() if j.status in ("queued", "running")]
        if cmd.args and cmd.args[0].isdigit():
            job = self.jobs.get(int(cmd.args[0]))
            if not job:
                self._reply(event, "没有这个任务编号")
                return
            self._reply(event, job.describe())
            return
        if not jobs:
            recent = [j for j in self.jobs.snapshot() if j.requester == uid][-3:]
            if recent:
                self._reply(event, "当前没有进行中的任务。最近：\n" +
                            "\n".join(j.describe() for j in recent))
            else:
                self._reply(event, "当前没有任务")
            return
        lines = [j.describe() for j in jobs[:10]]
        self._reply(event, "当前任务：\n" + "\n".join(lines))

    def _cmd_cancel(self, event: dict, cmd) -> None:
        uid = int(event.get("user_id") or 0)
        is_admin = self.cfg.is_admin(uid)
        job_id = None
        if cmd.args and cmd.args[0].isdigit():
            job_id = int(cmd.args[0])
        elif not is_admin:
            # 非管理员不传编号时只取消自己的
            mine = [j for j in self.jobs.active() if j.requester == uid]
            if not mine:
                self._reply(event, "你没有进行中的任务")
                return
            job_id = mine[-1].id
        self._reply(event, self.jobs.cancel(job_id, uid, is_admin))

    def _cmd_download(self, event: dict, cmd) -> None:
        uid = int(event.get("user_id") or 0)
        if not cmd.args:
            self._reply(event, f"用法：{self.cfg.prefix} 下载 <链接或ID> [范围]")
            return

        now = time.time()
        last = self._cool.get(uid, 0)
        if not self.cfg.is_admin(uid) and now - last < self.cfg.cooldown:
            wait = int(self.cfg.cooldown - (now - last))
            self._reply(event, f"操作太频繁，{wait} 秒后再试")
            return

        ok_quota, quota_msg = self.quota.can_start(uid, self.cfg.is_admin(uid))
        if not ok_quota:
            self._reply(event, quota_msg)
            return

        source = cmd.args[0]
        try:
            book_id = parse_book_id(source)
        except ValueError:
            self._reply(event, "没认出书籍 ID。请直接发番茄链接，例如\n"
                               "https://fanqienovel.com/page/7276384138653862966")
            return

        start, end, limit = parse_range(cmd.range_spec)
        note = ""
        cap = self.cfg.max_chapters
        if cap and limit and limit > cap:
            limit, note = cap, f"（单次最多 {cap} 章，已截断）"
        if cap and start is None and end is None and limit is None and cap:
            limit, note = cap, f"（单次最多 {cap} 章，其余请用范围分批下载）"

        fmts = tuple(f.strip().lower() for f in self.cfg.format.split(",") if f.strip())
        scope = "group" if event.get("message_type") == "group" else "private"
        target = int(event.get("group_id") or 0) if scope == "group" else uid
        job = self.jobs.submit(
            book_id=book_id, label=book_id, requester=uid, scope=scope,
            target=target, fmts=fmts, start=start, end=end, limit=limit,
        )
        self.quota.note_start(uid)
        with self._cool_lock:
            self._cool[uid] = now
        queue_len = len(self.jobs.active()) - 1
        extra = f"，前面还有 {queue_len} 个任务" if queue_len > 0 else ""
        self._reply(event, f"已受理 #{job.id}，书籍 {book_id}{extra}{note}")

    # ------------------------------------------------------------------ 回调
    def _on_progress(self, job: Job) -> None:
        self._notify_job(job, f"#{job.id} 进度 {job.done}/{job.total} "
                              f"({job.percent()}%) 失败 {job.failed}")

    def _on_finish(self, job: Job) -> None:
        if job.status == "failed":
            self._notify_job(job, f"#{job.id} 失败：{job.error}")
            return
        result = job.result
        if result is None:
            self._notify_job(job, f"#{job.id} 未产出文件")
            return
        self.quota.note_chapters(result.total)
        head = (f"#{job.id} 《{result.title}》"
                + (f" - {result.author}" if result.author else ""))
        summary = (f"{job.status == 'done' and '完成' or '已取消'}："
                   f"{result.done}/{result.total} 章，失败 {result.failed}"
                   f"，后端 {result.backend}")
        if result.note:
            summary += f"\n注意：{result.note}"
        self._notify_job(job, f"{head}\n{summary}")

        if not self.cfg.upload:
            for path in result.files:
                self._notify_job(job, f"文件：{path}")
            return
        for path in result.files:
            size_mb = path.stat().st_size / 1024 / 1024
            if size_mb > self.cfg.max_file_mb:
                self._notify_job(job, f"{path.name} 有 {size_mb:.1f}MB，超过上限，"
                                      f"请到服务器取：{path}")
                continue
            try:
                if job.scope == "group":
                    self.api.upload_group_file(job.target, str(path), path.name)
                else:
                    self.api.upload_private_file(job.target, str(path), path.name)
            except OneBotError as exc:
                # 群上传失败（常见原因：机器人不是群管理员）→ 转私聊发给请求者
                if job.scope == "group":
                    try:
                        self.api.upload_private_file(job.requester, str(path), path.name)
                        self._notify_job(job, f"{path.name} 群上传失败，已转私聊发送")
                        continue
                    except OneBotError:
                        pass
                self._notify_job(job, f"上传 {path.name} 失败（{exc}）。"
                                      f"文件在服务器：{path}")


# ---------------------------------------------------------------------- HTTP 服务
def make_handler(bot: Bot, cfg: Settings):
    class Handler(BaseHTTPRequestHandler):
        server_version = "fanqie-qqbot/1.0"

        def log_message(self, fmt: str, *args) -> None:  # noqa: A003
            return

        def _authorized(self) -> bool:
            if not cfg.token:
                return True
            header = self.headers.get("Authorization", "")
            return header in (f"Bearer {cfg.token}", cfg.token)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/health"):
                body = json.dumps({"ok": True, "backend": cfg.backend,
                                   "jobs": len(bot.jobs.active())}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_error(404)

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                self.send_error(403, "bad token")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                event = json.loads(raw.decode("utf-8", "replace") or "{}")
            except Exception:  # noqa: BLE001
                self.send_error(400, "bad json")
                return
            # OneBot 期望快速 204；实际工作在后台线程做
            self.send_response(204)
            self.end_headers()
            threading.Thread(target=bot.handle_event, args=(event,),
                             daemon=True).start()

    return Handler


def serve(cfg: Settings) -> None:
    bot = Bot(cfg)
    handler = make_handler(bot, cfg)
    httpd = ThreadingHTTPServer((cfg.listen_host, cfg.listen_port), handler)
    print(f"[qqbot] 监听 http://{cfg.listen_host}:{cfg.listen_port}{cfg.listen_path}", flush=True)
    print(f"[qqbot] OneBot API: {cfg.onebot_api}  前缀: {cfg.prefix}  "
          f"后端: {cfg.backend}  并发: {cfg.jobs}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[qqbot] 退出", flush=True)
    finally:
        httpd.server_close()
