"""配置加载。"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Dict, List


@dataclass
class Settings:
    # ---- OneBot 连接
    onebot_api: str = "http://127.0.0.1:3000"   # NapCat 的 HTTP API 服务端
    token: str = ""                              # HTTP API / 上报共用的 access token
    listen_host: str = "0.0.0.0"
    listen_port: int = 8099
    listen_path: str = "/onebot"

    # ---- 交互
    prefix: str = "/番茄"
    allowed_groups: List[int] = field(default_factory=list)   # 空 = 不限
    admin_users: List[int] = field(default_factory=list)
    cooldown: int = 60                 # 同一用户两次下载的最小间隔（秒）
    max_chapters: int = 300            # 单次请求最多章节数（0 = 不限）
    daily_downloads: int = 0           # 全局每日下载次数上限（0 = 不限）
    daily_chapters: int = 0            # 全局每日章节数上限（0 = 不限）
    per_user_daily: int = 0            # 每用户每日下载次数上限（0 = 不限）
    upload: bool = True                # 下载完成后直接上传文件
    max_file_mb: int = 60              # 超过则不传，只回路径
    progress_step: int = 10            # 进度每推进多少章回复一次
    progress_min_interval: int = 20    # 两次进度消息最小间隔（秒）

    # ---- 下载
    output_dir: str = ""               # 默认 <项目>/downloads
    jobs: int = 6                      # 章节并发
    format: str = "txt,epub"
    cookie: str = ""                   # 番茄登录 Cookie，有它才能拿到免费额度之后的正文章节
    backend: str = "direct"            # direct | node | unidbg | auto
    nodes: List[str] = field(default_factory=list)
    node_timeout: int = 8
    unidbg_api: str = "http://127.0.0.1:8099"   # fqnovel-unidbg 服务地址
    unidbg_batch: int = 30                       # 每次批量拉取章数（≤30）
    unidbg_workers: int = 4                      # 批量并发数（加速整本）
    unidbg_timeout: int = 60                     # 单批请求超时（解密较慢）
    skip_cached: bool = True                     # 已下载章节跳过（重复下载近乎瞬完）
    request_delay: float = 0.15
    retries: int = 3

    # ---- 官方机器人（开放平台 API v2，可选；配了 app_id+secret 就走官方通道）
    official_app_id: str = ""
    official_secret: str = ""
    official_max_chapters: int = 100   # 被动回复 5 分钟窗口，单次限章数
    web_url: str = ""                  # 网页控制台地址，用于回传任务链接
    web_enabled: bool = True           # 机器人进程内同时启动网页控制台
    web_host: str = "0.0.0.0"
    web_port: int = 8080
    web_password: str = ""
    progress_in_qq: bool = False       # 是否在 QQ 里推送进度（默认只在网页看）

    def use_official(self) -> bool:
        return bool(self.official_app_id and self.official_secret)

    @classmethod
    def load(cls, path: str | Path) -> "Settings":
        p = Path(path)
        raw: Dict[str, Any] = {}
        if p.exists():
            raw = json.loads(p.read_text("utf-8"))
        known = {f.name for f in fields(cls)}
        cfg = {k: v for k, v in raw.items() if k in known}
        # cookie 支持从文件读，避免直接写进配置
        cookie = str(cfg.get("cookie") or "")
        if cookie.startswith("@"):
            cookie = Path(cookie[1:]).read_text("utf-8").strip()
        cfg["cookie"] = cookie
        cfg["allowed_groups"] = [int(x) for x in cfg.get("allowed_groups") or []]
        cfg["admin_users"] = [int(x) for x in cfg.get("admin_users") or []]
        cfg["nodes"] = [str(x).rstrip("/") for x in cfg.get("nodes") or []]
        return cls(**cfg)

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.admin_users

    def group_allowed(self, group_id: int) -> bool:
        return not self.allowed_groups or group_id in self.allowed_groups
