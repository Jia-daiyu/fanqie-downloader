"""命令行入口。"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from . import config
from .book import (Book, Chapter, ChapterText, fetch_book, fetch_chapter,
                   resolve_book_id)
from .font import GlyphDecoder, RefBank
from .http import FetchError, Fetcher
from .output import Store, build_epub, safe_name, write_txt


def _fmt_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m{seconds % 60:02d}s"
    return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"


class Progress:
    """单行刷新的进度条。"""

    def __init__(self, total: int, quiet: bool = False) -> None:
        self.total = max(1, total)
        self.done = 0
        self.failed = 0
        self.locked = 0
        self.previews = 0
        self.bytes = 0
        self.t0 = time.time()
        self.quiet = quiet
        self._lock = threading.Lock()

    def update(self, ok: bool, nbytes: int = 0, locked: bool = False,
               preview: bool = False) -> None:
        with self._lock:
            self.done += 1
            if not ok:
                self.failed += 1
            if locked:
                self.locked += 1
            if preview:
                self.previews += 1
            self.bytes += nbytes
            if self.quiet:
                return
            elapsed = max(1e-6, time.time() - self.t0)
            rate = self.done / elapsed
            left = (self.total - self.done) / rate if rate > 0 else 0
            pct = self.done / self.total * 100
            bar_len = 24
            filled = int(bar_len * self.done / self.total)
            bar = "█" * filled + "·" * (bar_len - filled)
            sys.stdout.write(
                f"\r  [{bar}] {self.done}/{self.total} {pct:5.1f}% "
                f"{rate:5.2f}章/s 剩余{_fmt_duration(left)} "
                f"失败{self.failed} 试读{self.previews}   "
            )
            sys.stdout.flush()

    def close(self) -> None:
        if not self.quiet:
            sys.stdout.write("\n")
            sys.stdout.flush()


def parse_chapter_spec(spec: str) -> set[int]:
    """解析 "1-50,60,70-" 这类章节区间写法。"""
    picked: set[int] = set()
    for part in spec.replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo_s, _, hi_s = part.partition("-")
            lo = int(lo_s) if lo_s.strip() else 1
            hi = int(hi_s) if hi_s.strip() else 10 ** 6
            picked.update(range(min(lo, hi), max(lo, hi) + 1))
        else:
            picked.add(int(part))
    return picked


def select_chapters(
    book: Book,
    *,
    start: Optional[int] = None,
    end: Optional[int] = None,
    limit: Optional[int] = None,
    volumes: Optional[set[str]] = None,
    include_locked: bool = True,
) -> list[Chapter]:
    chapters = book.chapters
    if volumes:
        chapters = [c for c in chapters if c.volume in volumes]
    if not include_locked:
        chapters = [c for c in chapters if not c.locked]
    if start is not None:
        chapters = [c for c in chapters if c.order >= start]
    if end is not None:
        chapters = [c for c in chapters if c.order <= end]
    if limit is not None:
        chapters = chapters[:limit]
    return chapters


def selftest() -> int:
    """快速自检：抓一章已知正文，验证字体解码链路是否正常。"""
    config.ensure_dirs()
    book_id = "7143038691944959011"
    fetcher = Fetcher(concurrency=1)
    print("[selftest] 读取样本书目录 ...", flush=True)
    book = fetch_book(fetcher, book_id)
    chapter = book.chapters[0]
    print(f"[selftest] 《{book.title}》共 {book.chapter_count} 章，"
          f"取第 1 章《{chapter.title}》", flush=True)
    bank = RefBank().load(quiet=True)
    decoder = GlyphDecoder(bank)
    text = fetch_chapter(fetcher, decoder, chapter.item_id)
    body = text.body
    pua = sum(1 for c in body if 0xE000 <= ord(c) <= 0xF8FF)
    head = text.paragraphs[0] if text.paragraphs else ""
    second = text.paragraphs[1] if len(text.paragraphs) > 1 else ""
    print(f"[selftest] 正文 {len(body)} 字，残留私用区字符 {pua}", flush=True)
    print(f"[selftest] 首段: {head[:40]}", flush=True)
    print(f"[selftest] 次段: {second[:40]}", flush=True)
    print(f"[selftest] 字体: {text.font_used}，解码字形 "
          f"{decoder.stats['glyphs']}（缓存命中 {decoder.stats['cache_hits']}），"
          f"低置信度 {decoder.stats['unmapped']}", flush=True)
    ok = pua == 0 and len(body) > 500 and decoder.stats["unmapped"] == 0
    print("[selftest] " + ("通过" if ok else "异常，请检查网络/字体资源"), flush=True)
    return 0 if ok else 1


def run(args: argparse.Namespace) -> int:
    config.ensure_dirs()
    quiet = args.quiet

    # 1) 定位书籍
    cookie = args.cookie or ""
    if cookie.startswith("@"):
        cookie = Path(cookie[1:]).read_text("utf-8").strip()
    fetcher = Fetcher(
        concurrency=args.jobs,
        retries=args.retries,
        delay=args.delay,
        cookie=cookie,
        proxy=args.proxy,
        insecure=not args.verify_ssl,
    )
    if not quiet:
        print(f"[1/4] 解析目标 {args.source}", flush=True)
    book_id = resolve_book_id(fetcher, args.source)
    if not quiet:
        print(f"[1/4] 读取书籍目录 book_id={book_id}", flush=True)
    book = fetch_book(fetcher, book_id, via_api=args.via_api)
    if not quiet:
        state = "完结" if book.status == 1 else "连载中"
        print(f"      《{book.title}》 作者:{book.author or '-'} "
              f"{state} {book.word_count}字 {book.chapter_count}章 "
              f"({len(book.volumes)}卷)", flush=True)

    chapters = select_chapters(
        book,
        start=args.start,
        end=args.end,
        limit=args.limit,
        volumes=set(args.volume) if args.volume else None,
        include_locked=not args.skip_locked,
    )
    if args.chapters:
        wanted = parse_chapter_spec(args.chapters)
        chapters = [c for c in chapters if c.order in wanted]
    if not chapters:
        print("[!] 筛选后没有章节", file=sys.stderr)
        return 2
    if args.dry_run:
        for c in chapters:
            flag = " [付费]" if c.locked else ""
            print(f"{c.order:5d}  {c.title}{flag}")
        return 0

    # 2) 输出目录 / 缓存
    out_root = Path(args.output) if args.output else config.BASE_DIR / "downloads"
    book_dir = out_root / safe_name(f"{book.title}_{book.author or book.book_id}")
    book_dir.mkdir(parents=True, exist_ok=True)
    store = Store(book=book, root=book_dir)

    todo = chapters if args.force else [c for c in chapters if not store.exists(c)]
    cached = len(chapters) - len(todo)
    if not quiet:
        print(f"[2/4] 待抓取 {len(todo)} 章（已缓存 {cached} 章）→ {book_dir}",
              flush=True)

    # 3) 字体解码器
    bank = RefBank().load(rebuild=args.rebuild_bank, quiet=quiet)
    decoder = GlyphDecoder(bank, min_score=args.min_score)

    failed: list[Chapter] = []
    progress = Progress(len(todo), quiet=quiet)

    def work(chapter: Chapter) -> None:
        try:
            text = fetch_chapter(fetcher, decoder, chapter.item_id)
            if text.preview:
                text.paragraphs = list(text.paragraphs) + [
                    "",
                    "（本章仅取到试读片段：番茄对未登录会话在第 10 章之后只返回开头一段。"
                    "带上登录 Cookie 重跑可获取完整正文。）",
                ]
            if text.locked and not text.paragraphs:
                store.save(chapter, ChapterText(
                    item_id=chapter.item_id,
                    title=text.title,
                    paragraphs=["【本章为付费/受保护章节，未获取到正文】"],
                    locked=True,
                ))
                progress.update(True, locked=True)
                return
            store.save(chapter, text)
            progress.update(True, nbytes=sum(len(p) for p in text.paragraphs),
                            locked=text.locked, preview=text.preview)
        except Exception as exc:  # noqa: BLE001
            failed.append(chapter)
            progress.update(False)
            if args.verbose:
                print(f"\n  [!] {chapter.order} {chapter.title}: {exc}",
                      file=sys.stderr, flush=True)

    if todo:
        if not quiet:
            print(f"[3/4] 抓取正文（并发 {args.jobs}）", flush=True)
        if args.jobs <= 1:
            for chapter in todo:
                work(chapter)
        else:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=args.jobs) as pool:
                list(pool.map(work, todo))
        progress.close()

        # 失败重试一轮（降并发）
        if failed:
            retry_list = list(failed)
            failed.clear()
            if not quiet:
                print(f"      重试 {len(retry_list)} 个失败章节 ...", flush=True)
            for chapter in retry_list:
                time.sleep(0.3)
                work(chapter)
            if failed:
                print(f"[!] 仍有 {len(failed)} 章失败: "
                      f"{[c.order for c in failed][:20]}", file=sys.stderr)
    elif not quiet:
        print("[3/4] 全部命中缓存，跳过抓取", flush=True)

    # 4) 导出
    if not quiet:
        print("[4/4] 生成文件", flush=True)
    outputs: list[Path] = []
    fmts = {f.strip().lower() for f in args.format.split(",") if f.strip()}
    if "txt" in fmts:
        outputs.append(write_txt(store, volumes=set(args.volume) if args.volume else None))
    if "epub" in fmts:
        cover = None
        if book.cover_url:
            try:
                cover = fetcher.get(book.cover_url, headers={"Accept": "image/*"})
            except Exception:  # noqa: BLE001
                cover = None
        outputs.append(
            build_epub(store, cover_bytes=cover,
                       volumes=set(args.volume) if args.volume else None)
        )
    for path in outputs:
        size = path.stat().st_size / 1024
        print(f"      {path}  ({size:.1f} KB)", flush=True)

    stats = decoder.stats
    if not quiet:
        print(
            f"\n完成。成功 {len(todo) - len(failed)} / 目标 {len(todo)}，"
            f"失败 {len(failed)}，缓存命中 {cached}。",
            flush=True,
        )
        print(
            f"字体解码：{stats['fonts']} 个字体、{stats['glyphs']} 个字形，"
            f"低置信度 {stats['unmapped']}。",
            flush=True,
        )
        if progress.previews:
            print(
                f"注意：{progress.previews} 章只取到试读片段。番茄对未登录会话"
                f"在免费额度（约前 10 章）之后只返回开头一段；"
                f"用 --cookie 传入登录后的 Cookie 再跑即可补齐（缓存会自动跳过已抓章节，"
                f"加 --force 可覆盖）。",
                flush=True,
            )
    return 0 if not failed else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="fanqie-dl",
        description="番茄小说下载器：目录抓取 + 字体反混淆 + TXT/EPUB 导出",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例:
  python run.py https://fanqienovel.com/page/7143038691944959011
  python run.py 7143038691944959011 -o D:\\novels -j 8
  python run.py 7143038691944959011 --chapters 1-50 --format txt
  python run.py 7143038691944959011 --volume "第一卷：我听到了你们"
  python run.py 7143038691944959011 --dry-run
""",
    )
    p.add_argument("source", nargs="?", help="书籍 URL 或 book_id")
    p.add_argument("--selftest", action="store_true",
                   help="自检：抓一章已知正文并校验字体解码")
    p.add_argument("-o", "--output", help="输出根目录（默认 ./downloads）")
    p.add_argument("-j", "--jobs", type=int, default=config.DEFAULT_CONCURRENCY,
                   help=f"并发线程数（默认 {config.DEFAULT_CONCURRENCY}）")
    p.add_argument("--format", default="txt,epub", help="导出格式，逗号分隔: txt,epub")
    p.add_argument("--start", type=int, help="起始章节序号")
    p.add_argument("--end", type=int, help="结束章节序号")
    p.add_argument("--chapters", help='章节区间，如 "1-50,60,70-"')
    p.add_argument("--limit", type=int, help="只抓前 N 章")
    p.add_argument("--volume", action="append", metavar="卷名",
                   help="只处理指定卷（可重复）")
    p.add_argument("--skip-locked", action="store_true", help="跳过付费/锁定章节")
    p.add_argument("--force", action="store_true", help="忽略缓存，全量重抓")
    p.add_argument("--dry-run", action="store_true", help="只列目录，不抓正文")
    p.add_argument("--via-api", action="store_true",
                   help="强制用目录 API（页面结构变动时的备用路径）")
    p.add_argument("--cookie", help="自定义 Cookie（登录后可抓取付费内容）")
    p.add_argument("--proxy", help="HTTP(S) 代理，如 http://127.0.0.1:7890")
    p.add_argument("--delay", type=float, default=config.DEFAULT_DELAY,
                   help=f"请求间隔秒数（默认 {config.DEFAULT_DELAY}）")
    p.add_argument("--retries", type=int, default=config.DEFAULT_RETRIES,
                   help=f"单请求重试次数（默认 {config.DEFAULT_RETRIES}）")
    p.add_argument("--min-score", type=float, default=config.GLYPH_MIN_SCORE,
                   help=f"字形比对阈值（默认 {config.GLYPH_MIN_SCORE}）")
    p.add_argument("--rebuild-bank", action="store_true",
                   help="重建参考字库缓存")
    p.add_argument("--verify-ssl", action="store_true", help="开启 TLS 证书校验")
    p.add_argument("-v", "--verbose", action="store_true", help="打印失败细节")
    p.add_argument("-q", "--quiet", action="store_true", help="安静模式")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.selftest:
        try:
            return selftest()
        except (ValueError, FetchError, RuntimeError) as exc:
            print(f"[错误] {exc}", file=sys.stderr)
            return 1
    if not args.source:
        parser.error("需要提供书籍 URL 或 book_id（或用 --selftest）")
    try:
        return run(args)
    except KeyboardInterrupt:
        print("\n[中断] 已保存的章节仍在缓存目录，下次可续传", file=sys.stderr)
        return 130
    except (ValueError, FetchError, RuntimeError) as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 1
