"""全局配置：请求头、并发、资源地址。"""
from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "fanqie-dl"
VERSION = "1.0.0"

BASE_DIR = Path(__file__).resolve().parent.parent
ASSET_DIR = BASE_DIR / "assets"
CACHE_DIR = BASE_DIR / "cache"

# 源字体：番茄网页用的混淆字体是 SourceHanSansSC-Normal 的子集，
# 字形轮廓与 chars 一一对应，因此需要同族参考字体来反查字符。
REF_FONT_NAME = "SourceHanSansSC-Normal.otf"
REF_FONT_URLS = [
    "https://raw.githubusercontent.com/adobe-fonts/source-han-sans/release/"
    "OTF/SimplifiedChinese/SourceHanSansSC-Normal.otf",
    "https://cdn.jsdelivr.net/gh/adobe-fonts/source-han-sans@release/"
    "OTF/SimplifiedChinese/SourceHanSansSC-Normal.otf",
]
REF_FONT_SHA1 = ""  # 空表示不校验；填上则强制匹配

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
]

DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
              "image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Upgrade-Insecure-Requests": "1",
}

BOOK_PAGE = "https://fanqienovel.com/page/{book_id}"
READER_PAGE = "https://fanqienovel.com/reader/{item_id}"
DIRECTORY_API = "https://fanqienovel.com/api/reader/directory/detail?bookId={book_id}"

DEFAULT_CONCURRENCY = 6
DEFAULT_TIMEOUT = 25
DEFAULT_RETRIES = 4
DEFAULT_DELAY = 0.15          # 每个请求前的基础间隔（秒）
DEFAULT_JITTER = 0.25         # 额外随机抖动上限

# 字形比对：粗筛渲染字号 / 归一化网格 / 判定阈值
GLYPH_RENDER_PX = 72
GLYPH_GRID = 32
GLYPH_MIN_SCORE = 0.92   # 实测正字细比分 ≥0.96，留足裕度

# 只保留可能出现在中文正文里的字符区间，缩小参考字库、加快比对
ALLOWED_RANGES = (
    (0x0020, 0x007E),   # ASCII 可见字符
    (0x00A0, 0x00FF),   # Latin-1
    (0x2000, 0x206F),   # 通用标点
    (0x3000, 0x303F),   # 中日韩标点
    (0x3400, 0x4DBF),   # 扩展 A
    (0x4E00, 0x9FFF),   # 基本区
    (0xF900, 0xFAFF),   # 兼容汉字
    (0xFE10, 0xFE1F),
    (0xFE30, 0xFE4F),
    (0xFF00, 0xFFEF),   # 全角
)


def ensure_dirs() -> None:
    for d in (ASSET_DIR, CACHE_DIR):
        d.mkdir(parents=True, exist_ok=True)


def ref_font_path() -> Path:
    return Path(os.environ.get("FANQIE_REF_FONT") or (ASSET_DIR / REF_FONT_NAME))
