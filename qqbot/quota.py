"""下载额度控制：全局/每日/每用户计数，落到本地 json 状态文件。

用于多人共享同一 Cookie 时控制请求量，降低账号被风控/封号的风险。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Optional, Tuple


class Quota:
    def __init__(self, cfg, state_path: Optional[Path] = None) -> None:
        self.cfg = cfg
        base = Path(cfg.output_dir) if cfg.output_dir else None
        self.path = state_path or ((base / ".qqbot_quota.json") if base
                                   else (Path(".qqbot_quota.json")))
        self._lock = threading.Lock()
        self.state = {"date": "", "downloads": 0, "chapters": 0, "users": {}}
        self._load()

    @staticmethod
    def _today() -> str:
        return time.strftime("%Y-%m-%d")

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text("utf-8"))
            if isinstance(data, dict):
                self.state = {"date": self._today(), "downloads": 0,
                              "chapters": 0, "users": {}}
                if data.get("date") == self._today():
                    self.state.update(data)
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, ensure_ascii=False), "utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    def _rollover(self) -> None:
        if self.state.get("date") != self._today():
            self.state = {"date": self._today(), "downloads": 0,
                          "chapters": 0, "users": {}}

    # ------------------------------------------------------------------ 检查
    def can_start(self, user_id: int, admin: bool) -> Tuple[bool, str]:
        """是否允许发起一次下载。"""
        with self._lock:
            self._rollover()
            if admin:
                return True, ""
            cap = self.cfg.daily_downloads
            if cap and self.state["downloads"] >= cap:
                return False, f"今日全局下载次数已用完（{cap} 次/天）"
            user_cap = self.cfg.per_user_daily
            used = self.state["users"].get(str(user_id), 0)
            if user_cap and used >= user_cap:
                return False, f"你今天已下 {used} 次，达到上限 {user_cap} 次"
            return True, ""

    def chapters_available(self) -> int:
        """剩余全局章节额度（0 = 不限）。"""
        cap = self.cfg.daily_chapters
        if not cap:
            return 0
        with self._lock:
            self._rollover()
            return max(0, cap - self.state["chapters"])

    # ------------------------------------------------------------------ 记账
    def note_start(self, user_id: int) -> None:
        with self._lock:
            self._rollover()
            self.state["downloads"] += 1
            u = self.state["users"].setdefault(str(user_id), 0)
            self.state["users"][str(user_id)] = u + 1
            self._save()

    def note_chapters(self, n: int) -> None:
        if not n:
            return
        with self._lock:
            self._rollover()
            self.state["chapters"] += n
            self._save()

    def summary(self) -> str:
        with self._lock:
            self._rollover()
            s = self.state
            return (f"今日已下载 {s['downloads']} 次 / {s['chapters']} 章"
                    + (f"（限 {self.cfg.daily_downloads} 次 / "
                       f"{self.cfg.daily_chapters} 章）"
                       if self.cfg.daily_downloads or self.cfg.daily_chapters else ""))
