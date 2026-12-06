"""最小 OneBot v11 HTTP 客户端（标准库实现）。"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional


class OneBotError(RuntimeError):
    pass


class OneBot:
    def __init__(self, base_url: str, token: str = "", timeout: int = 20) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    # ------------------------------------------------------------------ 底层
    def call(self, action: str, **params: Any) -> Dict[str, Any]:
        url = f"{self.base_url}/{action}"
        body = json.dumps(params, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/json; charset=utf-8")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:200].decode("utf-8", "replace")
            raise OneBotError(f"{action} HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise OneBotError(f"{action} 连接失败: {exc}") from exc
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except json.JSONDecodeError as exc:
            raise OneBotError(f"{action} 返回非 JSON: {raw[:120]!r}") from exc
        if isinstance(data, dict) and data.get("status") == "failed":
            raise OneBotError(f"{action} 失败: {data.get('wording') or data.get('retcode')}")
        return data if isinstance(data, dict) else {"data": data}

    # ------------------------------------------------------------------ 消息
    @staticmethod
    def at(user_id: int) -> dict:
        return {"type": "at", "data": {"qq": str(user_id)}}

    @staticmethod
    def text(content: str) -> dict:
        return {"type": "text", "data": {"text": content}}

    def send_group(self, group_id: int, message) -> Dict[str, Any]:
        return self.call("send_group_msg", group_id=int(group_id),
                         message=self._norm(message))

    def send_private(self, user_id: int, message) -> Dict[str, Any]:
        return self.call("send_private_msg", user_id=int(user_id),
                         message=self._norm(message))

    @staticmethod
    def _norm(message) -> Any:
        if isinstance(message, str):
            return message
        if isinstance(message, list):
            return message
        return str(message)

    # ------------------------------------------------------------------ 文件
    def upload_group_file(self, group_id: int, file: str, name: str,
                          folder: Optional[str] = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {"group_id": int(group_id), "file": file, "name": name}
        if folder:
            params["folder"] = folder
        return self.call("upload_group_file", **params)

    def upload_private_file(self, user_id: int, file: str, name: str) -> Dict[str, Any]:
        return self.call("upload_private_file", user_id=int(user_id), file=file, name=name)

    # ------------------------------------------------------------------ 其它
    def login_info(self) -> Dict[str, Any]:
        return self.call("get_login_info")

    def ping(self) -> bool:
        try:
            self.login_info()
            return True
        except OneBotError:
            return False
