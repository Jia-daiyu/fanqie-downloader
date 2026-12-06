"""官方机器人运行器：复用下载/队列/限流，只换事件与消息通道。"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Dict, Optional

from fanqie.book import parse_book_id

from .commands import HELP, parse, parse_range
from .jobs import Job, JobManager
from .official import OfficialClient, OfficialGateway
from .quota import Quota
from .settings import Settings

VERSION = "1.0.0"
REPLY_WINDOW = 300.0   # 官方被动回复 5 分钟窗口


class OfficialRunner:
    def __init__(self, cfg: Settings, jobs: Optional[JobManager] = None) -> None:
        self.cfg = cfg
        self.client = OfficialClient(cfg.official_app_id, cfg.official_secret)
        self.quota = Quota(cfg)
        self.jobs = jobs or JobManager(cfg, on_progress=self._on_progress,
                                       on_finish=self._on_finish)
        if jobs is not None:
            jobs.on_progress = self._on_progress
            jobs.on_finish = self._on_finish
        self._cool: Dict[str, float] = {}
        self._lock = threading.Lock()
        # msg_id -> (已用 msg_seq, 首次回复时间)
        self._reply_state: Dict[str, list] = {}
        self.gateway = OfficialGateway(self.client, self.on_event)

    # ------------------------------------------------------------------ 回复
    def _next_seq(self, msg_id: Optional[str]) -> Optional[int]:
        """取该消息的下一个 msg_seq；超出 5 分钟窗口返回 None。"""
        if not msg_id:
            return None
        now = time.time()
        with self._lock:
            state = self._reply_state.setdefault(msg_id, [0, now])
            if now - state[1] > REPLY_WINDOW:
                return None
            state[0] += 1
            return state[0]

    def _send(self, scope: str, target: str, msg_id: Optional[str], text: str) -> None:
        if not msg_id:
            return  # 无被动上下文（例如网页提交的任务），不推 QQ
        seq = self._next_seq(msg_id)
        if seq is None:
            # 被动回复窗口已过（或本来就是主动场景）→ 尝试主动消息
            try:
                self.client.send_text(scope, target, text, None, 1)
            except Exception as exc:  # noqa: BLE001
                print(f"[qqofficial] 主动消息失败（可能未开通该权限）: {exc}",
                      flush=True)
            return
        try:
            self.client.send_text(scope, target, text, msg_id, seq)
        except Exception as exc:  # noqa: BLE001
            print(f"[qqofficial] 回复失败: {exc}", flush=True)

    # ------------------------------------------------------------------ 事件
    def on_event(self, wsmsg: dict) -> None:
        t = wsmsg.get("t")
        d = wsmsg.get("d") or {}
        content = (d.get("content") or "").strip()
        print(f"[qqofficial] 收到 {t}: {content[:60]!r}", flush=True)
        if not content:
            return
        if t == "GROUP_AT_MESSAGE_CREATE":
            scope, target = "group", d.get("group_openid")
            uid = str((d.get("author") or {}).get("member_openid") or target or "0")
        elif t == "C2C_MESSAGE_CREATE":
            scope, target = "private", (d.get("author") or {}).get("user_openid")
            uid = str(target or "0")
        else:
            return
        msg_id = d.get("id")

        cmd = parse(content, self.cfg.prefix)
        if cmd is None:
            # 非指令消息保持静默，不主动发使用说明
            return
        handler = getattr(self, f"_cmd_{cmd.name}", None)
        if handler is None:
            self._send(scope, target, msg_id, HELP.format(prefix=self.cfg.prefix))
            return
        try:
            handler(scope, target, msg_id, uid, cmd)
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            self._send(scope, target, msg_id, "指令执行出错，请查看服务端日志")

    # ------------------------------------------------------------------ 指令
    def _cmd_help(self, scope, target, msg_id, uid, cmd) -> None:
        self._send(scope, target, msg_id, HELP.format(prefix=self.cfg.prefix))

    def _cmd_version(self, scope, target, msg_id, uid, cmd) -> None:
        active = len(self.jobs.active())
        self._send(scope, target, msg_id,
                    f"番茄下载器 v{VERSION}\n后端: {self.cfg.backend}\n"
                    f"进行中任务: {active}\n{self.quota.summary()}")

    def _cmd_status(self, scope, target, msg_id, uid, cmd) -> None:
        if cmd.args and cmd.args[0].isdigit():
            job = self.jobs.get(int(cmd.args[0]))
            self._send(scope, target, msg_id,
                        job.describe() if job else "没有这个任务编号")
            return
        jobs = [j for j in self.jobs.snapshot() if j.status in ("queued", "running")]
        if not jobs:
            self._send(scope, target, msg_id, "当前没有进行中的任务")
            return
        self._send(scope, target, msg_id,
                    "当前任务：\n" + "\n".join(j.describe() for j in jobs[:10]))

    def _cmd_cancel(self, scope, target, msg_id, uid, cmd) -> None:
        is_admin = self.cfg.is_admin(int(uid) if uid.isdigit() else 0)
        job_id = None
        if cmd.args and cmd.args[0].isdigit():
            job_id = int(cmd.args[0])
        elif not is_admin:
            mine = [j for j in self.jobs.active() if j.requester == uid]
            if not mine:
                self._send(scope, target, msg_id, "你没有进行中的任务")
                return
            job_id = mine[-1].id
        self._send(scope, target, msg_id, self.jobs.cancel(job_id, uid, is_admin))

    def _cmd_download(self, scope, target, msg_id, uid, cmd) -> None:
        if not cmd.args:
            self._send(scope, target, msg_id,
                        f"用法：{self.cfg.prefix} 下载 <链接或ID> [范围]")
            return
        now = time.time()
        last = self._cool.get(uid, 0)
        if not self.cfg.is_admin(int(uid) if uid.isdigit() else 0) \
                and now - last < self.cfg.cooldown:
            wait = int(self.cfg.cooldown - (now - last))
            self._send(scope, target, msg_id, f"操作太频繁，{wait} 秒后再试")
            return
        ok_quota, quota_msg = self.quota.can_start(
            int(uid) if uid.isdigit() else 0,
            self.cfg.is_admin(int(uid) if uid.isdigit() else 0))
        if not ok_quota:
            self._send(scope, target, msg_id, quota_msg)
            return
        try:
            book_id = parse_book_id(cmd.args[0])
        except ValueError:
            self._send(scope, target, msg_id,
                        "没认出书籍 ID，请发番茄链接，例如\n"
                        "https://fanqienovel.com/page/7276384138653862966")
            return
        start, end, limit = parse_range(cmd.range_spec)
        cap = int(getattr(self.cfg, "official_max_chapters", 0) or 0)
        note = ""
        if cap > 0:
            if limit and limit > cap:
                limit, note = cap, f"（单次最多 {cap} 章，已截断）"
            if start is None and end is None and limit is None:
                limit, note = cap, f"（单次最多 {cap} 章，其余请用范围分批下载）"
        fmts = tuple(f.strip().lower() for f in self.cfg.format.split(",") if f.strip())
        job = self.jobs.submit(
            book_id=book_id, label=book_id, requester=uid, scope=scope,
            target=target, fmts=fmts, start=start, end=end, limit=limit)
        job.reply_msg_id = msg_id
        job.token = str(uuid.uuid4())
        self.quota.note_start(uid)
        with self._lock:
            self._cool[uid] = now
            self._reply_state.setdefault(msg_id, [0, time.time()])
        web = (getattr(self.cfg, "web_url", "") or "").rstrip("/")
        link = f"\n{web}/?task={job.token}\n查询状态/下载" if web else f"\n任务ID：{job.token}"
        self._send(scope, target, msg_id,
                   f"任务已提交\n任务ID：{job.token}{link}{note}")

    # ------------------------------------------------------------------ 任务回调
    def _on_progress(self, job: Job) -> None:
        # 进度默认只在网页看，避免群里刷屏
        if not getattr(self.cfg, "progress_in_qq", False):
            return
        self._job_reply(job, f"#{job.id} 进度 {job.done}/{job.total} "
                             f"({job.percent()}%) 失败 {job.failed}")

    def _on_finish(self, job: Job) -> None:
        if job.scope == "web":
            return  # 网页任务只在页面看结果，不推 QQ
        if job.status == "failed":
            self._job_reply(job, f"#{job.id} 失败：{job.error}")
            return
        result = job.result
        if result is None:
            self._job_reply(job, f"#{job.id} 未产出文件")
            return
        self.quota.note_chapters(result.total)
        head = f"#{job.id} 《{result.title}》" + (f" - {result.author}" if result.author else "")
        summary = (f"{'完成' if job.status == 'done' else '已取消'}："
                   f"{result.done}/{result.total} 章，失败 {result.failed}，"
                   f"后端 {result.backend}")
        if result.note:
            summary += f"\n注意：{result.note}"
        self._job_reply(job, f"{head}\n{summary}")
        for path in result.files:
            size_mb = path.stat().st_size / 1024 / 1024
            if size_mb > 10:
                self._job_reply(job, f"{path.name} 有 {size_mb:.1f}MB，官方接口超限，"
                                     f"文件在服务器：{path}")
                continue
            try:
                seq = self._next_seq(job.reply_msg_id)
                if seq is None:
                    # 窗口已过：按主动消息发文件
                    ok = self.client.send_file(job.scope, job.target, path, None, 1)
                else:
                    ok = self.client.send_file(job.scope, job.target, path,
                                               job.reply_msg_id, seq)
                if not ok:
                    self._job_reply(job, f"文件 {path.name} 上传失败，路径：{path}")
            except Exception as exc:  # noqa: BLE001
                self._job_reply(job, f"文件 {path.name} 发送失败（{exc}），路径：{path}")

    def _job_reply(self, job: Job, text: str) -> None:
        self._send(job.scope, job.target, job.reply_msg_id, text)

    # ------------------------------------------------------------------ 入口
    def start(self) -> None:
        print(f"[qqofficial] 启动官方机器人 AppID={self.cfg.official_app_id} "
              f"前缀={self.cfg.prefix} 后端={self.cfg.backend}", flush=True)
        self.gateway.run_forever()
