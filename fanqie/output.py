"""落盘与导出：章节缓存（支持断点续传）、TXT、EPUB3。"""
from __future__ import annotations

import html as htmllib
import os
import re
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from .book import Book, Chapter, ChapterText, Volume

SAFE_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')
TITLE_PREFIX_RE = re.compile(r"^\s*第\s*[0-9一二三四五六七八九十百千零两]+\s*章")


def _is_title_line(line: str, title: str) -> bool:
    """判断正文首行是否就是章节标题（用于去掉重复）。"""
    s = line.strip()
    t = (title or "").strip()
    if not s:
        return False
    if t and s == t:
        return True
    # 「第3章」这种只有序号、没有标题正文的短行
    if TITLE_PREFIX_RE.match(s) and len(s) <= len(t) + 8:
        return True
    return False


def safe_name(name: str, fallback: str = "book") -> str:
    clean = SAFE_RE.sub("_", (name or "").strip()).strip(" .")
    return (clean or fallback)[:120]


@dataclass
class Store:
    """按书籍维护章节文本缓存，便于断点续传与重排版。"""

    book: Book
    root: Path

    @property
    def chapter_dir(self) -> Path:
        d = self.root / "chapters"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def chapter_path(self, chapter: Chapter) -> Path:
        return self.chapter_dir / f"{chapter.order:05d}_{chapter.item_id}.txt"

    def exists(self, chapter: Chapter) -> bool:
        p = self.chapter_path(chapter)
        return p.exists() and p.stat().st_size > 0

    def save(self, chapter: Chapter, text: ChapterText) -> None:
        p = self.chapter_path(chapter)
        tmp = p.with_suffix(".tmp")
        body = "\n".join(text.paragraphs)
        tmp.write_text(f"{text.title}\n\n{body}\n", encoding="utf-8")
        tmp.replace(p)

    def read(self, chapter: Chapter) -> Optional[ChapterText]:
        p = self.chapter_path(chapter)
        if not p.exists():
            return None
        raw = p.read_text("utf-8")
        head, _, body = raw.partition("\n\n")
        title = head.strip() or chapter.title
        lines = [ln for ln in body.split("\n") if ln.strip()]
        # 有些来源（如 unidbg 的 txtContent）正文首行自带章节标题，去掉避免重复
        if lines and _is_title_line(lines[0], title):
            lines = lines[1:]
        return ChapterText(item_id=chapter.item_id, title=title, paragraphs=lines)

    def iter_saved(self) -> Iterable[tuple[Chapter, ChapterText]]:
        for chapter in self.book.chapters:
            text = self.read(chapter)
            if text is not None:
                yield chapter, text


# --------------------------------------------------------------------- TXT
def write_txt(
    store: Store,
    *,
    filename: Optional[str] = None,
    volumes: Optional[set[str]] = None,
    with_volume_header: bool = True,
) -> Path:
    book = store.book
    lines: list[str] = [book.title, ""]
    meta = []
    if book.author:
        meta.append(f"作者：{book.author}")
    if book.status:
        meta.append("状态：" + ("完结" if book.status == 1 else "连载中"))
    if book.word_count:
        meta.append(f"字数：{book.word_count}")
    meta.append(f"来源：{book.source_url}")
    lines += meta + ["", "=" * 40, ""]

    current_volume = None
    for chapter, text in store.iter_saved():
        if volumes and chapter.volume not in volumes:
            continue
        if with_volume_header and chapter.volume and chapter.volume != current_volume:
            current_volume = chapter.volume
            lines += ["", f"【{current_volume}】", ""]
        lines += [text.title, ""]
        lines += text.paragraphs
        lines += ["", ""]

    out = store.root / (filename or f"{safe_name(book.title)}.txt")
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


# --------------------------------------------------------------------- EPUB
XHTML_HEAD = """<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="zh-CN">
<head>
<meta charset="utf-8"/>
<title>{title}</title>
<link rel="stylesheet" type="text/css" href="style.css"/>
</head>
<body>
"""

STYLE_CSS = """body{font-family:"Source Han Serif SC","Songti SC",serif;line-height:1.8;margin:1em;}
h1{font-size:1.4em;margin:1em 0 .8em;text-align:center;}
h2{font-size:1.2em;margin:1.4em 0 .6em;}
p{text-indent:2em;margin:.45em 0;}
.volume{text-align:center;margin:2em 0;}
"""


def _xhtml(title: str, body: str) -> str:
    return XHTML_HEAD.format(title=htmllib.escape(title)) + body + "</body>\n</html>\n"


def _chapter_body(title: str, paragraphs: list[str]) -> str:
    parts = [f"<h1>{htmllib.escape(title)}</h1>"]
    for p in paragraphs:
        parts.append(f"<p>{htmllib.escape(p)}</p>")
    return "\n".join(parts)


def build_epub(
    store: Store,
    *,
    filename: Optional[str] = None,
    cover_bytes: Optional[bytes] = None,
    volumes: Optional[set[str]] = None,
) -> Path:
    book = store.book
    out = store.root / (filename or f"{safe_name(book.title)}.epub")
    book_id = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, book.source_url or book.book_id)}"

    entries: list[tuple[Chapter, ChapterText]] = [
        (c, t) for c, t in store.iter_saved()
        if not volumes or c.volume in volumes
    ]
    if not entries:
        raise RuntimeError("没有已缓存的章节可打包")

    # 分卷聚合
    grouped: list[tuple[str, list[tuple[Chapter, ChapterText]]]] = []
    for chapter, text in entries:
        vol = chapter.volume or ""
        if not grouped or grouped[-1][0] != vol:
            grouped.append((vol, []))
        grouped[-1][1].append((chapter, text))

    manifest: list[str] = []
    spine: list[str] = []
    nav_items: list[tuple[str, str, list[tuple[str, str]]]] = []
    files: list[tuple[str, str]] = []  # (zip path, content)
    idx = 0
    for vol_name, chapters in grouped:
        vol_children: list[tuple[str, str]] = []
        for chapter, text in chapters:
            idx += 1
            fname = f"chap{idx:05d}.xhtml"
            files.append((fname, _xhtml(text.title,
                                        _chapter_body(text.title, text.paragraphs))))
            manifest.append(
                f'<item id="c{idx}" href="{fname}" media-type="application/xhtml+xml"/>'
            )
            spine.append(f'<itemref idref="c{idx}"/>')
            vol_children.append((fname, text.title))
        nav_items.append((vol_name or "正文", vol_children[0][0] if vol_children else "", vol_children))

    if cover_bytes:
        files.insert(0, ("cover.jpg", None))  # 占位，写盘时按二进制处理
        manifest.append(
            '<item id="cover-img" href="cover.jpg" media-type="image/jpeg" '
            'properties="cover-image"/>'
        )
        cover_page = _xhtml(
            "封面",
            '<div style="text-align:center;margin:0;padding:0;">'
            '<img src="cover.jpg" alt="封面" style="max-width:100%;"/></div>',
        )
        files.insert(1, ("cover.xhtml", cover_page))
        manifest.append(
            '<item id="cover" href="cover.xhtml" media-type="application/xhtml+xml"/>'
        )
        spine.insert(0, '<itemref idref="cover"/>')

    nav_lines = ['<nav epub:type="toc" id="toc"><h1>目录</h1><ol>']
    for vol_name, _, children in nav_items:
        nav_lines.append(f"<li><span>{htmllib.escape(vol_name)}</span><ol>")
        for href, title in children:
            nav_lines.append(
                f'<li><a href="{href}">{htmllib.escape(title)}</a></li>'
            )
        nav_lines.append("</ol></li>")
    nav_lines.append("</ol></nav>")

    nav = _xhtml("目录", "\n".join(nav_lines))
    files.append(("nav.xhtml", nav))
    manifest.append(
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" '
        'properties="nav"/>'
    )
    files.append(("style.css", STYLE_CSS))
    manifest.append('<item id="css" href="style.css" media-type="text/css"/>')

    desc = (book.abstract or "").strip().replace("\n", " ")
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bid" xml:lang="zh-CN">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="bid">{book_id}</dc:identifier>
<dc:title>{htmllib.escape(book.title)}</dc:title>
<dc:creator>{htmllib.escape(book.author or "佚名")}</dc:creator>
<dc:language>zh-CN</dc:language>
<dc:source>{htmllib.escape(book.source_url)}</dc:source>
<dc:description>{htmllib.escape(desc[:1500])}</dc:description>
<meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>
</metadata>
<manifest>
{os.linesep.join(manifest)}
</manifest>
<spine>
{os.linesep.join(spine)}
</spine>
</package>
"""
    container = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>
"""

    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container, zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", opf, zipfile.ZIP_DEFLATED)
        for name, content in files:
            path = f"OEBPS/{name}"
            if name == "cover.jpg" and cover_bytes:
                zf.writestr(path, cover_bytes, zipfile.ZIP_STORED)
            elif content is not None:
                zf.writestr(path, content, zipfile.ZIP_DEFLATED)
    return out
