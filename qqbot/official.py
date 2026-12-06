"""QQ 官方机器人（开放平台 API v2）适配层。

与 OneBot 协议机器人相比：
  + 合规接口，不会封号
  + 不需要域名/公网回调：走 WebSocket 长连接（服务器主动连出）
  - 群里必须 @机器人 才会收到事件（GROUP_AT_MESSAGE_CREATE）
  - 被动回复受 5 分钟窗口限制，所以单次下载要控量

实现要点：
  * access_token：POST https://bots.qq.com/app/getAppAccessToken（AppID+AppSecret 换）
  * 网关：GET https://api.sgroup.qq.com/gateway → wss 地址
  * 鉴权 op=2，intents 用 GROUP_AND_C2C_EVENT(1<<25)
  * 发消息：POST /v2/groups/{group_openid}/messages（需带 msg_id + 递增 msg_seq）
  * 发文件：先 POST /v2/groups/{group_openid}/files 拿 file_info，再发 msg_type=7
"""
from __future__ import annotations

import base64
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
API_BASE = "https://api.sgroup.qq.com"
INTENT_GROUP_AND_C2C = 1 << 25


class OfficialAPIError(RuntimeError):
    pass


class OfficialClient:
    """token 管理 + REST 调用 + 文件上传。"""

    def __init__(self, app_id: str, secret: str, timeout: int = 20) -> None:
        self.app_id = str(app_id)
        self.secret = secret
        self.timeout = timeout
        self._token = ""
        self._expire_at = 0.0
        self._lock = threading.Lock()

    # ------------------------------------------------------------ token
    def token(self) -> str:
        with self._lock:
            if self._token and time.time() < self._expire_at - 60:
                return self._token
            body = json.dumps({"appId": self.app_id,
                               "clientSecret": self.secret}).encode()
            req = urllib.request.Request(TOKEN_URL, data=body, method="POST")
            req.add_header("Content-Type", "application/json")
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode())
            token = data.get("access_token")
            if not token:
                raise OfficialAPIError(f"取 token 失败: {data}")
            self._token = token
            self._expire_at = time.time() + int(data.get("expires_in") or 7200)
            return self._token

    def _request(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        headers = {
            "Authorization": f"QQBot {self.token()}",
            "Content-Type": "application/json",
            "X-Union-Appid": self.app_id,
        }
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode()
        req = urllib.request.Request(f"{API_BASE}{path}", data=data,
                                     method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:300].decode("utf-8", "replace")
            raise OfficialAPIError(f"{method} {path} HTTP {exc.code}: {detail}") from exc
        if not raw:
            return {}
        try:
            return json.loads(raw.decode())
        except json.JSONDecodeError:
            return {}

    def gateway_url(self) -> str:
        return self._request("GET", "/gateway").get("url", "")

    # ------------------------------------------------------------ 发消息
    def send_text(self, scope: str, openid: str, content: str,
                  msg_id: Optional[str] = None, msg_seq: int = 1) -> dict:
        path = (f"/v2/groups/{openid}/messages" if scope == "group"
                else f"/v2/users/{openid}/messages")
        body = {"content": content, "msg_type": 0}
        if msg_id:
            body["msg_id"] = msg_id
            body["msg_seq"] = msg_seq
        return self._request("POST", path, body)

    # ------------------------------------------------------------ 发文件
    def upload_file(self, scope: str, openid: str, path_: Path) -> Optional[str]:
        """上传富媒体，返回 file_info。≤10MB 走 base64 直传。"""
        size = path_.stat().st_size
        api = (f"/v2/groups/{openid}/files" if scope == "group"
               else f"/v2/users/{openid}/files")
        if size <= 10 * 1024 * 1024:
            payload = {
                "file_type": 4,
                "file_data": base64.b64encode(path_.read_bytes()).decode(),
                "srv_send_msg": False,
                "file_name": path_.name,
            }
            data = self._request("POST", api, payload)
            return data.get("file_info")
        return None  # 超过 10MB 需分片上传，本项目不处理

    def send_file(self, scope: str, openid: str, path_: Path,
                  msg_id: Optional[str] = None, msg_seq: int = 2) -> bool:
        info = self.upload_file(scope, openid, path_)
        if not info:
            return False
        api = (f"/v2/groups/{openid}/messages" if scope == "group"
               else f"/v2/users/{openid}/messages")
        body = {"msg_type": 7, "media": {"file_info": info}, "content": ""}
        if msg_id:
            body["msg_id"] = msg_id
            body["msg_seq"] = msg_seq
        self._request("POST", api, body)
        return True


class OfficialGateway:
    """WebSocket 网关：收事件 → 回调 on_event(dict)。"""

    def __init__(self, client: OfficialClient, on_event, on_log=print) -> None:
        self.client = client
        self.on_event = on_event
        self.log = on_log
        self._seq = None
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run_forever(self) -> None:
        import websocket  # websocket-client，仅官方模式需要

        backoff = 1
        while not self._stop.is_set():
            try:
                url = self.client.gateway_url()
                ws = websocket.create_connection(url, timeout=30)
                self.log(f"[qqofficial] 已连接网关 {url[:60]}...")
                backoff = 1
                hb_interval = 41.25
                hb_at = 0.0
                while not self._stop.is_set():
                    try:
                        raw = ws.recv()
                    except Exception:
                        break
                    if not raw:
                        continue
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    op = msg.get("op")
                    if msg.get("s"):
                        self._seq = msg["s"]
                    if op == 10:  # hello
                        hb_interval = (msg.get("d") or {}).get(
                            "heartbeat_interval", 41250) / 1000.0
                        ws.send(json.dumps({
                            "op": 2,
                            "d": {
                                "token": f"QQBot {self.client.token()}",
                                "intents": INTENT_GROUP_AND_C2C,
                                "properties": {},
                                "shard": [0, 1],
                            },
                        }))
                        hb_at = time.time() + hb_interval
                        self.log("[qqofficial] 已鉴权，等待事件")
                    elif op == 0:
                        etype = msg.get("t")
                        if etype not in ("GROUP_AT_MESSAGE_CREATE",
                                         "C2C_MESSAGE_CREATE"):
                            self.log(f"[qqofficial] 事件 {etype}")
                        if etype in ("GROUP_AT_MESSAGE_CREATE",
                                     "C2C_MESSAGE_CREATE"):
                            try:
                                self.on_event(msg)
                            except Exception as exc:  # noqa: BLE001
                                self.log(f"[qqofficial] 处理事件出错: {exc}")
                    if time.time() >= hb_at:
                        ws.send(json.dumps({"op": 1, "d": self._seq}))
                        hb_at = time.time() + hb_interval
                ws.close()
            except Exception as exc:  # noqa: BLE001
                self.log(f"[qqofficial] 网关异常: {exc}，{backoff}s 后重连")
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
