"""任务队列：串行执行（对上游和 QQ 都更安全），支持取消与进度回调。"""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from .downloader import Downloader, Result


@dataclass
class Job:
    id: int
    book_id: str
    label: str
    requester: int
    scope: str = "private"          # private | group
    target: int = 0                 # 私聊 user_id / 群 group_id
    fmts: tuple = ("txt",)
    start: Optional[int] = None
    end: Optional[int] = None
    limit: Optional[int] = None
    status: str = "queued"          # queued | running | done | failed | cancelled
    done: int = 0
    total: int = 0
    failed: int = 0
    previews: int = 0
    created: float = field(default_factory=time.time)
    started: float = 0.0
    finished: float = 0.0
    error: str = ""
    result: Optional[Result] = None
    cancel: threading.Event = field(default_factory=threading.Event)
    last_notify: float = 0.0
    last_done: int = 0
    reply_msg_id: Optional[str] = None   # 官方机器人被动回复的 msg_id
    token: str = ""                      # 网页用的任务ID（uuid）

    def percent(self) -> int:
        return int(self.done * 100 / self.total) if self.total else 0

    def elapsed(self) -> float:
        if not self.started:
            return 0.0
        return (self.finished or time.time()) - self.started

    def describe(self) -> str:
        head = f"#{self.id} 《{self.label}》"
        if self.status == "queued":
            return f"{head} 排队中"
        if self.status == "running":
            return (f"{head} 下载中 {self.done}/{self.total} ({self.percent()}%)"
                    f" 失败{self.failed}")
        if self.status == "done":
            return f"{head} 完成 {self.done} 章，用时 {int(self.elapsed())}s"
        if self.status == "cancelled":
            return f"{head} 已取消（已完成 {self.done} 章）"
        return f"{head} 失败：{self.error}"


class JobManager:
    def __init__(self, cfg,
                 on_progress: Optional[Callable[[Job], None]] = None,
                 on_finish: Optional[Callable[[Job], None]] = None) -> None:
        self.cfg = cfg
        self.on_progress = on_progress
        self.on_finish = on_finish
        self._q: "queue.Queue[Job]" = queue.Queue()
        self._jobs: Dict[int, Job] = {}
        self._next_id = 0
        self._lock = threading.Lock()
        self._worker = threading.Thread(target=self._loop, daemon=True)
        self._worker.start()

    # ------------------------------------------------------------------ 提交
    def submit(self, **kwargs) -> Job:
        with self._lock:
            self._next_id += 1
            job = Job(id=self._next_id, **kwargs)
            self._jobs[job.id] = job
        self._q.put(job)
        return job

    def get(self, job_id: int) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def snapshot(self) -> List[Job]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda j: j.id)

    def active(self) -> List[Job]:
        return [j for j in self.snapshot() if j.status in ("queued", "running")]

    def cancel(self, job_id: Optional[int], requester: int, is_admin: bool) -> str:
        with self._lock:
            if job_id is None:
                targets = [j for j in self._jobs.values()
                           if j.status in ("queued", "running")
                           and (is_admin or j.requester == requester)]
            else:
                job = self._jobs.get(job_id)
                targets = [job] if job and (is_admin or job.requester == requester) else []
        if not targets:
            return "没有可取消的任务（或无权取消）"
        lines = []
        for job in targets:
            job.cancel.set()
            if job.status == "queued":
                job.status = "cancelled"
                job.finished = time.time()
            lines.append(f"已请求取消 #{job.id}")
        return "；".join(lines)

    # ------------------------------------------------------------------ 工作线程
    def _check_interval(self) -> int:
        return max(1, int(getattr(self.cfg, "progress_step", 10)))

    def _loop(self) -> None:
        while True:
            job = self._q.get()
            if job.status == "cancelled":
                continue
            job.status = "running"
            job.started = time.time()
            job.last_notify = 0.0

            def progress(done: int, total: int, stats: dict, _job=job) -> None:
                _job.total = total
                _job.done = done
                _job.failed = stats.get("failed", 0)
                _job.previews = stats.get("previews", 0)
                now = time.time()
                step = self._check_interval()
                if self.on_progress and (
                    done - _job.last_done >= step
                    and now - _job.last_notify >= getattr(self.cfg, "progress_min_interval", 20)
                ):
                    _job.last_notify = now
                    _job.last_done = done
                    try:
                        self.on_progress(_job)
                    except Exception:  # noqa: BLE001
                        pass

            try:
                downloader = Downloader(self.cfg)
                result = downloader.run(
                    job.book_id,
                    fmts=job.fmts,
                    start=job.start,
                    end=job.end,
                    limit=job.limit,
                    progress=progress,
                    cancel=job.cancel,
                )
                job.result = result
                job.total = result.total
                job.done = result.done
                job.failed = result.failed
                job.previews = result.previews
                job.status = "cancelled" if job.cancel.is_set() else "done"
            except Exception as exc:  # noqa: BLE001
                job.status = "failed"
                job.error = f"{type(exc).__name__}: {exc}"
            finally:
                job.finished = time.time()
                if self.on_finish:
                    try:
                        self.on_finish(job)
                    except Exception:  # noqa: BLE001
                        pass
