"""HTTP 抓取层：UA 轮换、退避重试、礼貌限速。"""
from __future__ import annotations

import gzip
import io
import random
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Optional

from . import config


class FetchError(RuntimeError):
    """网络层最终失败。"""


class Fetcher:
    """线程安全的抓取器，供多线程复用同一个 opener。"""

    def __init__(
        self,
        concurrency: int = config.DEFAULT_CONCURRENCY,
        timeout: int = config.DEFAULT_TIMEOUT,
        retries: int = config.DEFAULT_RETRIES,
        delay: float = config.DEFAULT_DELAY,
        jitter: float = config.DEFAULT_JITTER,
        cookie: str = "",
        proxy: Optional[str] = None,
        insecure: bool = True,
    ) -> None:
        self.timeout = timeout
        self.retries = max(1, retries)
        self.delay = max(0.0, delay)
        self.jitter = max(0.0, jitter)
        self.cookie = cookie.strip()
        self._lock = threading.Lock()
        self._ua_pool = list(config.USER_AGENTS)
        self._ua_index = 0
        self._sem = threading.Semaphore(max(1, concurrency))

        handlers = []
        ctx = ssl.create_default_context()
        if insecure:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
        if proxy:
            handlers.append(
                urllib.request.ProxyHandler({"http": proxy, "https": proxy})
            )
        self._opener = urllib.request.build_opener(*handlers)

    # ------------------------------------------------------------------ 内部
    def _next_ua(self) -> str:
        with self._lock:
            ua = self._ua_pool[self._ua_index % len(self._ua_pool)]
            self._ua_index += 1
            return ua

    def _headers(self, referer: Optional[str], extra: Optional[dict]) -> dict:
        h = dict(config.DEFAULT_HEADERS)
        h["User-Agent"] = self._next_ua()
        h["Accept-Encoding"] = "gzip, deflate"
        if self.cookie:
            h["Cookie"] = self.cookie
        if referer:
            h["Referer"] = referer
        if extra:
            h.update(extra)
        return h

    @staticmethod
    def _decode_body(raw: bytes, encoding: str) -> bytes:
        enc = (encoding or "").lower()
        if "gzip" in enc:
            try:
                return gzip.decompress(raw)
            except OSError:
                return raw
        if "deflate" in enc:
            try:
                return zlib.decompress(raw)
            except zlib.error:
                try:
                    return zlib.decompress(raw, -zlib.MAX_WBITS)
                except zlib.error:
                    return raw
        return raw

    def _pace(self) -> None:
        wait = self.delay + random.uniform(0.0, self.jitter)
        if wait > 0:
            time.sleep(wait)

    # ------------------------------------------------------------------ 对外
    def get(
        self,
        url: str,
        *,
        referer: Optional[str] = None,
        headers: Optional[dict] = None,
    ) -> bytes:
        """GET 并返回解压后的原始字节；失败抛 FetchError。"""
        last_err: Optional[BaseException] = None
        for attempt in range(1, self.retries + 1):
            self._pace()
            with self._sem:
                req = urllib.request.Request(
                    url, headers=self._headers(referer, headers)
                )
                try:
                    with self._opener.open(req, timeout=self.timeout) as resp:
                        raw = resp.read()
                        return self._decode_body(
                            raw, resp.headers.get("Content-Encoding", "")
                        )
                except urllib.error.HTTPError as exc:
                    last_err = exc
                    if exc.code in (403, 404, 410):
                        raise FetchError(f"HTTP {exc.code} {url}") from exc
                    body = b""
                    try:
                        body = exc.read()
                    except Exception:
                        pass
                    if exc.code == 429:
                        retry_after = exc.headers.get("Retry-After")
                        sleep_s = float(retry_after) if retry_after else 2.0 * attempt
                        time.sleep(min(sleep_s, 15.0))
                        continue
                    if body:
                        # 某些状态码实际仍带正文，交给上层判断
                        return self._decode_body(
                            body, exc.headers.get("Content-Encoding", "")
                        )
                except (urllib.error.URLError, TimeoutError, ConnectionError,
                        OSError) as exc:
                    last_err = exc
                if attempt < self.retries:
                    time.sleep(min(0.6 * (2 ** (attempt - 1)), 8.0))
            continue
        raise FetchError(f"抓取失败({self.retries}次): {url} <- {last_err}")

    def get_text(
        self,
        url: str,
        *,
        referer: Optional[str] = None,
        headers: Optional[dict] = None,
        encoding: str = "utf-8",
    ) -> str:
        return self.get(url, referer=referer, headers=headers).decode(
            encoding, "replace"
        )

    def get_json(self, url: str, **kwargs):
        import json

        return json.loads(self.get_text(url, **kwargs))


def normalize_url(url: str) -> str:
    """补全协议、去除锚点。"""
    url = url.strip()
    if url.startswith("//"):
        url = "https:" + url
    elif not url.startswith(("http://", "https://")):
        url = "https://" + url
    return urllib.parse.urldefrag(url)[0]


def read_stream(url: str, timeout: int = 60, chunk: int = 1 << 18):
    """直连下载（用于字体、封面等大文件），返回 BytesIO。"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": config.USER_AGENTS[0],
            "Accept": "*/*",
        },
    )
    buf = io.BytesIO()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        while True:
            data = resp.read(chunk)
            if not data:
                break
            buf.write(data)
    buf.seek(0)
    return buf
