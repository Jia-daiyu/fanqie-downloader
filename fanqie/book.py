"""书籍/章节数据模型与页面解析。"""
from __future__ import annotations

import html as htmllib
import re
import sys
from dataclasses import dataclass, field
from typing import Optional

from . import config
from .font import extract_initial_state, find_font_faces, reader_family
from .http import FetchError, Fetcher, normalize_url

ID_RE = re.compile(r"(\d{15,20})")


# --------------------------------------------------------------------- 数据模型
@dataclass
class Chapter:
    item_id: str
    title: str
    order: int
    volume: str = ""
    locked: bool = False


@dataclass
class Volume:
    name: str
    chapters: list[Chapter] = field(default_factory=list)


@dataclass
class Book:
    book_id: str
    title: str
    author: str = ""
    abstract: str = ""
    cover_url: str = ""
    status: int = 0
    word_count: int = 0
    volumes: list[Volume] = field(default_factory=list)
    source_url: str = ""

    @property
    def chapters(self) -> list[Chapter]:
        return [ch for v in self.volumes for ch in v.chapters]

    @property
    def chapter_count(self) -> int:
        return len(self.chapters)


@dataclass
class ChapterText:
    item_id: str
    title: str
    paragraphs: list[str]
    locked: bool = False
    preview: bool = False
    font_used: Optional[str] = None
    remaining_pua: int = 0

    @property
    def body(self) -> str:
        return "\n".join(self.paragraphs)


# --------------------------------------------------------------------- id 解析
def parse_book_id(source: str) -> str:
    """从 URL / 分享链接 / 裸 id 中取出 book_id。"""
    src = (source or "").strip()
    if not src:
        raise ValueError("请提供书籍 URL 或 book_id")
    if src.isdigit() and 15 <= len(src) <= 20:
        return src
    url = normalize_url(src)
    for key in ("book_id", "bookId", "bookid"):
        m = re.search(rf"[?&]{key}=(\d{{15,20}})", url)
        if m:
            return m.group(1)
    m = re.search(r"/(?:page|book|share/book)/(\d{15,20})", url)
    if m:
        return m.group(1)
    ids = ID_RE.findall(url)
    if ids:
        return ids[0]
    raise ValueError(f"无法从 `{source}` 解析 book_id")


def item_id_from_url(source: str) -> Optional[str]:
    m = re.search(r"/reader/(\d{15,20})", normalize_url(source))
    return m.group(1) if m else None


# --------------------------------------------------------------------- 目录
def _chapter_from_node(node: dict, order: int, volume: str) -> Chapter:
    locked = bool(node.get("isChapterLock")) or str(node.get("needPay", "0")) not in (
        "0", "False", "false", "",
    )
    return Chapter(
        item_id=str(node.get("itemId", "")),
        title=(node.get("title") or f"第{order}章").strip(),
        order=order,
        volume=volume,
        locked=locked,
    )


def _fill_chapters(book: Book, page: dict) -> None:
    """把 chapterListWithVolume / itemIds 填进 book（页面与目录 API 共用）。"""
    order = 0
    raw_volumes = page.get("chapterListWithVolume") or []
    for raw_volume in raw_volumes:
        if not isinstance(raw_volume, list) or not raw_volume:
            continue
        vol_name = (raw_volume[0].get("volume_name") or "").strip()
        volume = Volume(name=vol_name or f"第{len(book.volumes)+1}卷")
        for node in raw_volume:
            if not node.get("itemId"):
                continue
            order += 1
            volume.chapters.append(_chapter_from_node(node, order, volume.name))
        book.volumes.append(volume)

    if book.chapters:
        return
    # 兜底：只有 id 列表（通常按最新在前）
    ids = page.get("itemIds") or page.get("allItemIds") or []
    titles = page.get("chapterList") or []
    volume = Volume(name="正文")
    for idx, item_id in enumerate(reversed(ids), start=1):
        title = f"第{idx}章"
        if idx - 1 < len(titles) and titles[idx - 1].get("title"):
            title = titles[idx - 1]["title"]
        volume.chapters.append(
            Chapter(item_id=str(item_id), title=title, order=idx, volume=volume.name)
        )
    if volume.chapters:
        book.volumes.append(volume)


def parse_book_page(book_id: str, html: str) -> Book:
    state = extract_initial_state(html)
    page = state.get("page") or {}
    if not page.get("bookName") and not page.get("bookId"):
        raise ValueError("页面结构异常：未取到书籍信息")

    book = Book(
        book_id=str(page.get("bookId") or book_id),
        title=(page.get("bookName") or "未命名").strip(),
        author=(page.get("author") or page.get("authorName") or "").strip(),
        abstract=(page.get("abstract") or "").strip(),
        cover_url=page.get("thumbUrl") or page.get("thumbUri") or "",
        status=int(page.get("status") or 0),
        word_count=int(page.get("wordNumber") or 0),
        source_url=config.BOOK_PAGE.format(book_id=book_id),
    )
    _fill_chapters(book, page)
    return book


def fetch_directory_api(fetcher: Fetcher, book_id: str) -> dict:
    """目录 API：结构同页面的 page 节点，作为 HTML 解析失败时的兜底。"""
    url = config.DIRECTORY_API.format(book_id=book_id)
    payload = fetcher.get_json(
        url, referer=config.BOOK_PAGE.format(book_id=book_id)
    )
    data = payload.get("data") or payload
    if not (data.get("chapterListWithVolume") or data.get("allItemIds")):
        raise ValueError("目录 API 未返回章节")
    return data


def _fill_meta_from_chapter(fetcher: Fetcher, book: Book) -> None:
    """目录 API 不含书名/作者，从第一章页面补齐。"""
    if not book.chapters:
        return
    try:
        html = fetcher.get_text(
            config.READER_PAGE.format(item_id=book.chapters[0].item_id),
            referer="https://fanqienovel.com/",
        )
        data = ((extract_initial_state(html).get("reader") or {})
                .get("chapterData") or {})
    except Exception:  # noqa: BLE001
        return
    book.title = (data.get("bookName") or book.title or "未命名").strip()
    book.author = (data.get("author") or book.author or "").strip()
    try:
        book.status = int(data.get("status") or book.status or 0)
    except (TypeError, ValueError):
        pass


def fetch_book(fetcher: Fetcher, book_id: str, via_api: bool = False) -> Book:
    """先走页面解析；失败或强制时改用目录 API。"""
    source_url = config.BOOK_PAGE.format(book_id=book_id)
    if via_api:
        book = Book(book_id=str(book_id), title="", source_url=source_url)
        _fill_chapters(book, fetch_directory_api(fetcher, book_id))
        _fill_meta_from_chapter(fetcher, book)
        return book
    try:
        html = fetcher.get_text(source_url, referer="https://fanqienovel.com/")
        return parse_book_page(book_id, html)
    except (ValueError, FetchError) as exc:
        print(f"[warn] 页面解析失败（{exc}），改用目录 API", file=sys.stderr)
        book = Book(book_id=str(book_id), title="", source_url=source_url)
        _fill_chapters(book, fetch_directory_api(fetcher, book_id))
        _fill_meta_from_chapter(fetcher, book)
        return book


def resolve_book_id(fetcher: Fetcher, source: str) -> str:
    """支持直接贴阅读页链接：从章节页反查 bookId。"""
    item_id = item_id_from_url(source)
    if item_id:
        html = fetcher.get_text(
            config.READER_PAGE.format(item_id=item_id),
            referer="https://fanqienovel.com/",
        )
        data = ((extract_initial_state(html).get("reader") or {})
                .get("chapterData") or {})
        if data.get("bookId"):
            return str(data["bookId"])
    return parse_book_id(source)


# --------------------------------------------------------------------- 正文
IMG_RE = re.compile(r"<img[^>]*?>", re.S | re.I)
BREAK_RE = re.compile(r"</p\s*>|<br\s*/?>|</div\s*>", re.I)
TAG_RE = re.compile(r"<[^>]+>")
PARTIAL_TAG_RE = re.compile(r"<[^>]*$")
ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")


def html_to_paragraphs(content: str, image_placeholder: str = "[插图]") -> list[str]:
    if not content:
        return []
    text = IMG_RE.sub(f"\n{image_placeholder}\n" if image_placeholder else "\n",
                      content)
    text = BREAK_RE.sub("\n", text)
    text = TAG_RE.sub("", text)
    # 预览截断会留下 "<p" 这种半截标签
    text = PARTIAL_TAG_RE.sub("", text)
    text = htmllib.unescape(text)
    text = ZERO_WIDTH_RE.sub("", text)
    text = text.replace("\xa0", " ").replace("\u3000", "  ")
    out: list[str] = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        out.append(line)
    return out


def parse_chapter_page(item_id: str, html: str) -> tuple[ChapterText, dict, Optional[str]]:
    state = extract_initial_state(html)
    reader = state.get("reader") or {}
    data = reader.get("chapterData") or {}
    if not data:
        preview = (state.get("preview") or {}).get("chapterData") or {}
        data = preview
    if not data:
        raise ValueError("页面里没有章节数据")
    locked = bool(data.get("isChapterLock")) or str(data.get("needPay", "0")) not in (
        "0", "False", "false", "",
    )
    paragraphs = html_to_paragraphs(data.get("content") or "")
    word_number = int(str(data.get("chapterWordNumber") or 0) or 0)
    body_len = sum(len(p) for p in paragraphs)
    # 服务端对未登录会话只返回开头一小段（约 200 字节），按字数比判定试读
    truncated = bool(locked and word_number > 0 and body_len < word_number * 0.6)
    chapter = ChapterText(
        item_id=str(data.get("itemId") or item_id),
        title=(data.get("title") or f"章节 {item_id}").strip(),
        paragraphs=paragraphs,
        locked=locked,
        preview=truncated,
    )
    return chapter, find_font_faces(html), reader_family(html)


def fetch_chapter(fetcher: Fetcher, decoder, item_id: str) -> ChapterText:
    url = config.READER_PAGE.format(item_id=item_id)
    try:
        html = fetcher.get_text(url, referer="https://fanqienovel.com/")
    except FetchError as exc:
        raise FetchError(f"章节 {item_id} 抓取失败: {exc}") from exc
    chapter, faces, family = parse_chapter_page(item_id, html)
    if chapter.paragraphs:
        raw = "\n".join(chapter.paragraphs)
        decoded, info = decoder.decode_chapter(raw, faces, family, fetcher)
        if decoded != raw:
            chapter.paragraphs = [p for p in decoded.split("\n") if p.strip()]
            chapter.font_used = info.get("font")
            chapter.remaining_pua = int(info.get("remaining") or 0)
    return chapter
