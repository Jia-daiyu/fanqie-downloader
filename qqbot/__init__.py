"""QQ 机器人接入层：把 fanqie 下载器挂到 OneBot v11（NapCat / Lagrange / LLOneBot）。

纯标准库实现：不引入 aiohttp / nonebot / websockets。
- 收事件：OneBot 的「HTTP 上报」POST 到本服务
- 发消息：调用 OneBot 的 HTTP API
"""
from __future__ import annotations

__all__ = ["settings", "onebot", "downloader", "jobs", "commands", "server"]
