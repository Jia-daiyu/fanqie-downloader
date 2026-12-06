"""下载执行层：直连爬虫 + 可选的「节点」批量后端。

节点后端复刻了同类项目拿「完本」的做法：
    GET {node}/api/content?tab=批量&book_id=<id>
    → {"code":200,"data":{"<item_id>":"<正文>", ...}}
拿到整本后按 item_id 与目录对齐；失败再退到 {node}/api/chapter?item_id=<id>。
节点本身是第三方自建服务，可用性不由本项目保证。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

from fanqie import config
from fanqie.book import Book, Chapter, ChapterText, fetch_book, fetch_chapter
from fanqie.font import GlyphDecoder, RefBank
from fanqie.http import FetchError, Fetcher
from fanqie.output import Store, build_epub, safe_name, write_txt

Progress = Callable[[int, int, Dict[str, int]], None]

# unidbg 多实例轮询
_rr_lock = threading.Lock()
_rr_counter = [0]


@dataclass
class Result:
    book_id: str
    title: str
    author: str
    files: List[Path] = field(default_factory=list)
    total: int = 0
    done: int = 0
    failed: int = 0
    previews: int = 0
    locked: int = 0
    backend: str = "direct"
    note: str = ""


_bank_lock = threading.Lock()
_bank: Optional[RefBank] = None
_decoder: Optional[GlyphDecoder] = None


def get_decoder() -> GlyphDecoder:
    """参考字库与解码器全局只加载一次（构建约 5 秒，缓存后 <1 秒）。"""
    global _bank, _decoder
    with _bank_lock:
        if _decoder is None:
            _bank = RefBank().load(quiet=True)
            _decoder = GlyphDecoder(_bank)
        return _decoder


class Downloader:
    def __init__(self, cfg) -> None:
        self.cfg = cfg
        self.out_root = Path(cfg.output_dir or (config.BASE_DIR / "downloads"))

    # ------------------------------------------------------------------ 直连
    def _fetch_all(
        self,
        book: Book,
        chapters: Sequence[Chapter],
        store: Store,
        progress: Optional[Progress],
        cancel: Optional[threading.Event],
    ) -> Dict[str, int]:
        fetcher = Fetcher(
            concurrency=self.cfg.jobs,
            retries=self.cfg.retries,
            delay=self.cfg.request_delay,
            cookie=self.cfg.cookie,
        )
        decoder = get_decoder()
        stats = {"done": 0, "failed": 0, "previews": 0, "locked": 0}
        lock = threading.Lock()

        def work(chapter: Chapter) -> None:
            if cancel is not None and cancel.is_set():
                return
            try:
                text = fetch_chapter(fetcher, decoder, chapter.item_id)
            except (FetchError, ValueError, RuntimeError):
                with lock:
                    stats["failed"] += 1
                    done = stats["done"]
                if progress:
                    progress(done, len(chapters), dict(stats))
                return
            if text.preview:
                text.paragraphs = list(text.paragraphs) + [
                    "",
                    "（本章仅取到试读片段：未登录会话在免费额度之后只能拿到开头一段。）",
                ]
            if text.locked and not text.paragraphs:
                text = ChapterText(
                    item_id=chapter.item_id,
                    title=text.title,
                    paragraphs=["【本章为付费/受保护章节，未获取到正文】"],
                    locked=True,
                )
            store.save(chapter, text)
            with lock:
                stats["done"] += 1
                if text.preview:
                    stats["previews"] += 1
                if text.locked:
                    stats["locked"] += 1
                done = stats["done"]
            if progress:
                progress(done, len(chapters), dict(stats))

        if self.cfg.jobs <= 1:
            for chapter in chapters:
                work(chapter)
        else:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=self.cfg.jobs) as pool:
                list(pool.map(work, chapters))
        return stats

    # ------------------------------------------------------------------ 节点
    @staticmethod
    def _http_json(url: str, timeout: int, method: str = "GET",
                   body: Optional[dict] = None) -> Optional[dict]:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/131.0.0.0 Safari/537.36",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/json",
        }
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
        except Exception:  # noqa: BLE001
            return None
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except json.JSONDecodeError:
            return None

    def _unidbg_post(self, path: str, body: dict) -> Optional[dict]:
        """支持多个 unidbg 实例（逗号分隔），按轮询分发。"""
        apis = [a.strip().rstrip("/")
                for a in str(getattr(self.cfg, "unidbg_api", "")).split(",")
                if a.strip()]
        if not apis:
            return None
        with _rr_lock:
            api = apis[_rr_counter[0] % len(apis)]
            _rr_counter[0] += 1
        timeout = int(getattr(self.cfg, "unidbg_timeout", 60) or 60)
        return self._http_json(f"{api}{path}", timeout, method="POST", body=body)

    @staticmethod
    def parse_unidbg_batch(resp: dict) -> Dict[str, tuple]:
        """把 unidbg 批量响应解析成 {item_id: (标题, 纯文本)}。"""
        out: Dict[str, tuple] = {}
        if not isinstance(resp, dict) or resp.get("code") != 0:
            return out
        data = resp.get("data") or {}
        chapters = data.get("chapters") or {}
        if not isinstance(chapters, dict):
            return out
        for item_id, info in chapters.items():
            if not isinstance(info, dict):
                continue
            text = info.get("txtContent") or info.get("content") or info.get("rawContent") or ""
            title = info.get("chapterName") or info.get("title") or ""
            if text and text.strip():
                out[str(item_id)] = (title, text)
        return out

    def _run_unidbg(
        self,
        book: Book,
        chapters: Sequence[Chapter],
        store: Store,
        progress: Optional[Progress],
    ) -> Optional[Dict[str, int]]:
        """通过 fqnovel-unidbg 服务拿正文（无 Cookie、全本）。

        批量接口按 30 章一组，多组并发拉取以缩短整本耗时；
        已缓存章节默认跳过，重复下载同一本几乎瞬间完成。
        """
        batch = max(1, min(30, int(getattr(self.cfg, "unidbg_batch", 30) or 30)))
        workers = max(1, min(6, int(getattr(self.cfg, "unidbg_workers", 4) or 4)))
        skip_cached = bool(getattr(self.cfg, "skip_cached", True))
        all_chapters = list(chapters)
        total = len(all_chapters)
        if skip_cached:
            cached = [c for c in all_chapters if store.exists(c)]
            ordered = [c for c in all_chapters if not store.exists(c)]
        else:
            cached, ordered = [], all_chapters
        stats = {"done": len(cached), "failed": 0, "previews": 0, "locked": 0}
        if progress:
            progress(len(cached), total, dict(stats))
        if not ordered:
            return stats
        chunks = [ordered[i:i + batch] for i in range(0, len(ordered), batch)]

        lock = threading.Lock()
        cancel = threading.Event()

        def work(chunk: list) -> None:
            if cancel.is_set():
                return
            resp = self._unidbg_post(
                "/api/fqnovel/chapters/batch",
                {"bookId": book.book_id, "chapterIds": [c.item_id for c in chunk]},
            )
            mapping = self.parse_unidbg_batch(resp) if resp else {}
            done_now = 0
            with lock:
                for chapter in chunk:
                    hit = mapping.get(chapter.item_id)
                    if hit:
                        title, text = hit
                        paragraphs = [p for p in text.replace("\r\n", "\n").split("\n")
                                      if p.strip()]
                        store.save(chapter, ChapterText(
                            item_id=chapter.item_id,
                            title=(title or chapter.title).strip(),
                            paragraphs=paragraphs,
                        ))
                        stats["done"] += 1
                        done_now += 1
                    else:
                        stats["failed"] += 1
                snapshot = dict(stats)
                done_total = stats["done"]
            if progress:
                progress(done_total, total, snapshot)

        if workers <= 1 or len(chunks) <= 1:
            for chunk in chunks:
                work(chunk)
        else:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = []
                for chunk in chunks:
                    futures.append(pool.submit(work, chunk))
                    time.sleep(0.25)   # 轻微错峰，避免瞬间并发触发上游限流
                for f in futures:
                    f.result()

        # 失败章节重试：串行、小批次、带退避，最多三轮
        for attempt in range(3):
            missing = [c for c in ordered if not store.exists(c)]
            if not missing:
                break
            with lock:
                stats["failed"] = len(missing)
            retry_chunks = [missing[i:i + 10] for i in range(0, len(missing), 10)]
            for chunk in retry_chunks:
                work(chunk)
                time.sleep(0.6 + 0.8 * attempt)
            time.sleep(1.0 + attempt)

        with lock:
            # 最终统计以磁盘为准，覆盖全部章节（含本次跳过的缓存）
            have = sum(1 for c in all_chapters if store.exists(c))
            stats["done"] = have
            stats["failed"] = total - have
        return stats

    def _node_bulk(self, book_id: str) -> Optional[Dict[str, str]]:
        """整本批量拉取，返回 {item_id: 正文}。"""
        for node in self.cfg.nodes:
            for tab in ("批量", "下载"):
                qs = urllib.parse.urlencode({"tab": tab, "book_id": book_id})
                data = self._http_json(f"{node}/api/content?{qs}", self.cfg.node_timeout)
                if not data or data.get("code") != 200:
                    continue
                payload = data.get("data")
                if not isinstance(payload, dict):
                    continue
                first = next(iter(payload), None)
                if first is None or not str(first).isdigit():
                    continue
                out: Dict[str, str] = {}
                for key, val in payload.items():
                    text = val if isinstance(val, str) else (
                        val.get("content") or val.get("text") or ""
                        if isinstance(val, dict) else ""
                    )
                    if isinstance(text, str) and text.strip():
                        out[str(key)] = text
                if out:
                    return out
        return None

    def _node_chapter(self, item_id: str) -> Optional[str]:
        for node in self.cfg.nodes:
            qs = urllib.parse.urlencode({"item_id": item_id})
            data = self._http_json(f"{node}/api/chapter?{qs}", self.cfg.node_timeout)
            if data and data.get("code") == 200 and isinstance(data.get("data"), dict):
                text = data["data"].get("content") or data["data"].get("text") or ""
                if text.strip():
                    return text
        return None

    @staticmethod
    def _to_paragraphs(text: str) -> List[str]:
        import re

        text = re.sub(r"<[^>]+>", "", text.replace("\r\n", "\n"))
        lines = [ln.strip() for ln in text.split("\n")]
        return [ln for ln in lines if ln]

    def _run_node(
        self,
        book: Book,
        chapters: Sequence[Chapter],
        store: Store,
        progress: Optional[Progress],
    ) -> Optional[Dict[str, int]]:
        bulk = self._node_bulk(book.book_id)
        if not bulk:
            return None
        stats = {"done": 0, "failed": 0, "previews": 0, "locked": 0}
        for chapter in chapters:
            text = bulk.get(chapter.item_id)
            if not text:
                text = self._node_chapter(chapter.item_id)
            if not text:
                stats["failed"] += 1
                continue
            store.save(
                chapter,
                ChapterText(item_id=chapter.item_id, title=chapter.title,
                            paragraphs=self._to_paragraphs(text)),
            )
            stats["done"] += 1
            if progress:
                progress(stats["done"], len(chapters), dict(stats))
        return stats

    # ------------------------------------------------------------------ 对外
    def run(
        self,
        book_id: str,
        *,
        fmts: Sequence[str] = ("txt",),
        start: Optional[int] = None,
        end: Optional[int] = None,
        limit: Optional[int] = None,
        progress: Optional[Progress] = None,
        cancel: Optional[threading.Event] = None,
    ) -> Result:
        fetcher = Fetcher(
            concurrency=max(2, min(self.cfg.jobs, 4)),
            retries=self.cfg.retries,
            delay=self.cfg.request_delay,
            cookie=self.cfg.cookie,
        )
        book = fetch_book(fetcher, book_id)
        chapters = [c for c in book.chapters]
        if start is not None:
            chapters = [c for c in chapters if c.order >= start]
        if end is not None:
            chapters = [c for c in chapters if c.order <= end]
        if limit:
            chapters = chapters[:limit]

        book_dir = self.out_root / safe_name(f"{book.title}_{book.author or book.book_id}")
        store = Store(book=book, root=book_dir)

        stats: Optional[Dict[str, int]] = None
        backend = "direct"
        mode = self.cfg.backend
        if mode == "unidbg" and self.cfg.unidbg_api:
            stats = self._run_unidbg(book, chapters, store, progress)
            if stats:
                backend = "unidbg"
        elif mode == "auto" and self.cfg.unidbg_api:
            stats = self._run_unidbg(book, chapters, store, progress)
            if stats:
                backend = "unidbg"
        if stats is None and mode in ("node", "auto") and self.cfg.nodes:
            stats = self._run_node(book, chapters, store, progress)
            if stats:
                backend = "node"
        if stats is None:
            stats = self._fetch_all(book, chapters, store, progress, cancel)

        files: List[Path] = []
        if store.iter_saved():
            for fmt in fmts:
                if fmt == "txt":
                    files.append(write_txt(store))
                elif fmt == "epub":
                    cover = None
                    if book.cover_url:
                        try:
                            cover = fetcher.get(book.cover_url,
                                                headers={"Accept": "image/*"})
                        except Exception:  # noqa: BLE001
                            cover = None
                    files.append(build_epub(store, cover_bytes=cover))

        note = ""
        if stats.get("previews"):
            note = f"{stats['previews']} 章为试读片段（需要配置登录 Cookie）"
        return Result(
            book_id=book.book_id,
            title=book.title,
            author=book.author,
            files=files,
            total=len(chapters),
            done=stats.get("done", 0),
            failed=stats.get("failed", 0),
            previews=stats.get("previews", 0),
            locked=stats.get("locked", 0),
            backend=backend,
            note=note,
        )
