"""字体反混淆核心。

番茄网页在正文里把一部分字符替换成私用区码点（U+E000..U+F8FF），
再配一个按内容哈希命名的 woff2 子集字体把码点渲染回真实字形。
码点本身不携带字符身份（只是从 0xE000 起的枚举偏移），唯一线索是字形本身。

还原流程（两级匹配）：
  1) 粗筛：把子集字体里每个私用码点渲染成 32×32 归一化向量，与参考字库
     （SourceHanSansSC-Normal 全字表）做余弦相似度，取 top-K 候选；
  2) 细比：把查询字形与候选字在 96×96 上做带 ±1px 平移搜索的归一化相关，
     重排取最高分。
     —— 单靠 32×32 无法区分「下/丅」这类只差一个短笔画、笔画粗细又不同的
        近形字，细比阶段能把它们分开。

同形歧义（「了 / 　」「一 / －」）再叠一层字符优先级裁决。
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import sys
import threading
import time
from pathlib import Path
from typing import Iterable, Optional

import numpy as np
from PIL import Image, ImageFont
from fontTools.ttLib import TTFont

from . import config
from .http import read_stream

BANK_VERSION = 4
FINE_GRID = 96
FINE_PX = 192
FINE_TOPK = 4
FINE_SHIFT = 1
FINE_TIE = 0.02

WARN = lambda msg: print(f"[warn] {msg}", file=sys.stderr, flush=True)


def char_priority(cp: int) -> int:
    """同形字符的取舍优先级：数字越小越优先。

    用于在「一 / －」「了 / 了」这类近乎同形的候选里选正字：
    正体汉字 > 扩展 A > 中文标点 > ASCII > 通用标点 > 全角 > 兼容区。
    """
    if 0x4E00 <= cp <= 0x9FFF:
        return 0
    if 0x3400 <= cp <= 0x4DBF:
        return 1
    if 0x3000 <= cp <= 0x303F:
        return 2
    if 0x20 <= cp <= 0x7E:
        return 3
    if 0x2000 <= cp <= 0x206F:
        return 4
    if 0xFF00 <= cp <= 0xFFEF:
        return 6
    if 0xF900 <= cp <= 0xFAFF:
        return 90
    return 50


# --------------------------------------------------------------------- 状态解析
def extract_initial_state(html: str) -> dict:
    """从页面 HTML 里抠出 window.__INITIAL_STATE__ 的 JSON。"""
    marker = "window.__INITIAL_STATE__="
    idx = html.find(marker)
    if idx < 0:
        marker = "window.__INITIAL_STATE__ ="
        idx = html.find(marker)
    if idx < 0:
        raise ValueError("页面里没有 __INITIAL_STATE__")
    raw = html[idx + len(marker):]
    depth = 0
    in_str = False
    escape = False
    end = None
    for pos, ch in enumerate(raw):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = pos + 1
                break
    if end is None:
        raise ValueError("__INITIAL_STATE__ JSON 不完整")
    return json.loads(raw[:end])


# --------------------------------------------------------------------- 参考字体
def ensure_ref_font(path: Optional[Path] = None, quiet: bool = False) -> Path:
    path = Path(path or config.ref_font_path())
    if path.exists() and path.stat().st_size > 8_000_000:
        return path
    config.ensure_dirs()
    path.parent.mkdir(parents=True, exist_ok=True)
    last: Optional[Exception] = None
    for url in config.REF_FONT_URLS:
        try:
            if not quiet:
                print(f"[font] 下载参考字体 {url.rsplit('/', 1)[-1]} ...", flush=True)
            with read_stream(url, timeout=180) as buf:
                data = buf.read()
            if len(data) < 8_000_000:
                raise ValueError(f"大小异常 {len(data)}")
            tmp = path.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(path)
            if not quiet:
                print(f"[font] 参考字体就绪 {len(data)/1e6:.1f} MB", flush=True)
            return path
        except Exception as exc:  # noqa: BLE001
            last = exc
            continue
    raise RuntimeError(f"参考字体下载失败: {last}")


def _allowed(cp: int) -> bool:
    for lo, hi in config.ALLOWED_RANGES:
        if lo <= cp <= hi:
            return True
    return False


_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def _font(font_source, px: int) -> ImageFont.FreeTypeFont:
    key = (str(font_source) if isinstance(font_source, (str, Path))
           else f"mem:{id(font_source)}", px)
    font = _FONT_CACHE.get(key)
    if font is None:
        font = ImageFont.truetype(font_source, px)
        _FONT_CACHE[key] = font
    return font


def _glyph_bitmap(font_source, ch: str, px: int, grid: int) -> Optional[np.ndarray]:
    """渲染单字 → grid×grid 的 0..1 灰度图（等比缩放、居中）。"""
    try:
        mask = _font(font_source, px).getmask(ch, mode="L")
    except Exception:  # noqa: BLE001
        return None
    w, h = mask.size
    if w <= 0 or h <= 0:
        return None
    img = Image.frombytes("L", (w, h), bytes(mask))
    bb = img.getbbox()
    if bb:
        img = img.crop(bb)
    w, h = img.size
    if w <= 0 or h <= 0:
        return None
    scale = grid / float(max(w, h))
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    img = img.resize((nw, nh), Image.LANCZOS)
    canvas = Image.new("L", (grid, grid), 0)
    canvas.paste(img, ((grid - nw) // 2, (grid - nh) // 2))
    return np.asarray(canvas, dtype=np.float32) / 255.0


def _vectors(
    font_source,
    chars: Iterable[str],
    px: int = config.GLYPH_RENDER_PX,
    grid: int = config.GLYPH_GRID,
) -> np.ndarray:
    """批量渲染成 L2 归一化向量。"""
    chars = list(chars)
    out = np.zeros((len(chars), grid * grid), dtype=np.float32)
    for i, ch in enumerate(chars):
        bmp = _glyph_bitmap(font_source, ch, px, grid)
        if bmp is None:
            continue
        norm = float(np.linalg.norm(bmp))
        if norm > 0:
            out[i] = (bmp / norm).ravel()
    return out


def _corr(a: Optional[np.ndarray], b: Optional[np.ndarray],
          shift: int = FINE_SHIFT) -> float:
    """两幅灰度图的归一化相关，带 ±shift 平移搜索。"""
    if a is None or b is None:
        return 0.0
    best = -1.0
    nb = float(np.linalg.norm(b))
    if nb <= 0:
        return 0.0
    b = b / nb
    na = float(np.linalg.norm(a))
    if na <= 0:
        return 0.0
    a = a / na
    for dy in range(-shift, shift + 1):
        for dx in range(-shift, shift + 1):
            if dy or dx:
                cand = np.roll(np.roll(b, dy, axis=0), dx, axis=1)
            else:
                cand = b
            score = float(np.sum(a * cand))
            if score > best:
                best = score
    return best


# --------------------------------------------------------------------- 参考字库
class RefBank:
    """参考字符 → 32×32 归一化向量矩阵，落盘缓存避免每次重算。"""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path or (config.CACHE_DIR / "refbank.npz"))
        self.vec: Optional[np.ndarray] = None
        self.chars: str = ""
        self.prio: Optional[np.ndarray] = None
        self.ref_path: Optional[Path] = None

    # ---- 构建 / 载入
    def load(self, rebuild: bool = False, quiet: bool = False) -> "RefBank":
        self.ref_path = ensure_ref_font(quiet=quiet)
        if not rebuild and self.path.exists():
            try:
                data = np.load(self.path, allow_pickle=False)
                if int(data["version"]) == BANK_VERSION:
                    self.vec = data["vec"].astype(np.float32) / 255.0
                    self.chars = data["chars"].tobytes().decode("utf-8")
                    self.prio = np.array(
                        [char_priority(ord(c)) for c in self.chars], dtype=np.int8
                    )
                    if not quiet:
                        print(f"[font] 参考字库已载入 {len(self.chars)} 字形",
                              flush=True)
                    return self
            except Exception as exc:  # noqa: BLE001
                WARN(f"参考字库缓存损坏，重建: {exc}")
        self.build(quiet=quiet)
        return self

    def build(self, quiet: bool = False) -> None:
        t0 = time.time()
        ref_path = Path(self.ref_path or ensure_ref_font(quiet=quiet))
        tt = TTFont(str(ref_path), lazy=True)
        cmap = tt.getBestCmap() or {}
        # 同一字形被多个码点引用时，按优先级挑代表字
        best: dict[str, int] = {}
        for cp in sorted(cmap):
            if not _allowed(cp):
                continue
            gname = cmap[cp]
            cur = best.get(gname)
            if cur is None or char_priority(cp) < char_priority(cur):
                best[gname] = cp
        chars = [chr(cp) for cp in best.values()]

        if not quiet:
            print(f"[font] 构建参考字库（{len(chars)} 字形）...", flush=True)
        vec = _vectors(str(ref_path), chars)
        keep = np.linalg.norm(vec, axis=1) > 0
        vec, chars = vec[keep], [c for c, k in zip(chars, keep) if k]

        # 位图完全相同（同形字）时按优先级去重
        quant = np.round(vec * 255).astype(np.uint8)
        seen: dict[bytes, int] = {}
        kept: list[int] = []
        for i in range(len(chars)):
            key = quant[i].tobytes()
            j = seen.get(key)
            if j is None:
                seen[key] = i
                kept.append(i)
            elif char_priority(ord(chars[i])) < char_priority(ord(chars[j])):
                kept[kept.index(j)] = i
                seen[key] = i
        vec = vec[kept]
        chars = [chars[i] for i in kept]

        self.vec = vec
        self.chars = "".join(chars)
        self.prio = np.array([char_priority(ord(c)) for c in chars], dtype=np.int8)
        config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            self.path,
            version=np.array(BANK_VERSION),
            vec=np.round(vec * 255).astype(np.uint8),
            chars=np.frombuffer(self.chars.encode("utf-8"), dtype=np.uint8),
        )
        if not quiet:
            print(
                f"[font] 参考字库就绪 {len(self.chars)} 字形 "
                f"({self.path.stat().st_size/1e6:.1f} MB, {time.time()-t0:.1f}s)",
                flush=True,
            )

    # ---- 粗筛
    def coarse(self, queries: np.ndarray, topk: int = FINE_TOPK):
        """返回 (candidate_indices, candidate_scores)，形状 (n, topk)。"""
        if self.vec is None or self.prio is None:
            raise RuntimeError("RefBank 尚未载入")
        scores = queries @ self.vec.T
        k = min(topk, scores.shape[1])
        idx = np.argpartition(-scores, k - 1, axis=1)[:, :k]
        rows = np.arange(scores.shape[0])[:, None]
        return idx, scores[rows, idx]


# --------------------------------------------------------------------- 章节解码器
FONT_FACE_RE = re.compile(
    r"@font-face\s*\{[^}]*?font-family:\s*([A-Za-z0-9_\-]+)\s*;"
    r"[^}]*?url\((https://[^)\"']+?\.woff2)\)",
    re.S,
)
PUA = lambda ch: 0xE000 <= ord(ch) <= 0xF8FF


def find_font_faces(html: str) -> dict[str, str]:
    """返回 {family: woff2_url}，同族取第一条。"""
    faces: dict[str, str] = {}
    for family, url in FONT_FACE_RE.findall(html):
        faces.setdefault(family, url)
    return faces


def reader_family(html: str) -> Optional[str]:
    m = re.search(r"muye-reader-box[^\"]*?font-([A-Za-z0-9_\-]+)", html)
    return m.group(1) if m else None


class GlyphDecoder:
    """按 woff2 缓存 私用码点→字符 映射表。"""

    def __init__(
        self,
        bank: RefBank,
        cache_dir: Optional[Path] = None,
        min_score: float = config.GLYPH_MIN_SCORE,
    ) -> None:
        self.bank = bank
        self.cache_dir = Path(cache_dir or (config.CACHE_DIR / "fontmap"))
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.min_score = min_score
        self.stats = {"fonts": 0, "glyphs": 0, "unmapped": 0, "cache_hits": 0}
        self._fine_cache: dict[str, np.ndarray] = {}
        # 并发抓取时同一字体会被多线程同时命中，用锁避免重复解码
        self._lock = threading.Lock()
        # 形状 → 字符 的跨字体缓存：字形在不同字体里会重复出现，命中后免去细比
        self._shape_path = self.cache_dir / "shape_map.json"
        self._shape_map: dict[str, str] = self._load_shape_map()

    def _load_shape_map(self) -> dict[str, str]:
        try:
            raw = json.loads(self._shape_path.read_text("utf-8"))
            return {k: v for k, v in raw.items() if isinstance(v, str)}
        except Exception:  # noqa: BLE001
            return {}

    def _save_shape_map(self) -> None:
        try:
            tmp = self._shape_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._shape_map, ensure_ascii=False), "utf-8")
            tmp.replace(self._shape_path)
        except OSError:
            pass

    # ---- 细比用参考位图（带缓存）
    def _ref_bitmap(self, ch: str) -> Optional[np.ndarray]:
        bmp = self._fine_cache.get(ch)
        if bmp is None:
            bmp = _glyph_bitmap(self.bank.ref_path, ch, FINE_PX, FINE_GRID)
            if bmp is None:
                return None
            if len(self._fine_cache) > 6000:
                self._fine_cache.clear()
            self._fine_cache[ch] = bmp
        return bmp

    # ---- 映射表
    def _cache_file(self, key: str) -> Path:
        return self.cache_dir / f"v{BANK_VERSION}-{key}.json"

    def mapping_for(self, woff2: bytes) -> dict[int, str]:
        key = hashlib.sha1(woff2).hexdigest()[:20]
        cache_path = self._cache_file(key)
        with self._lock:
            if cache_path.exists():
                try:
                    raw = json.loads(cache_path.read_text("utf-8"))
                    self.stats["cache_hits"] += 1
                    return {int(k): v for k, v in raw.items()}
                except Exception:  # noqa: BLE001
                    pass
            return self._build_mapping(key, woff2, cache_path)

    def _build_mapping(self, key: str, woff2: bytes, cache_path: Path) -> dict[int, str]:
        self.stats["fonts"] += 1
        otf_bytes = self._woff2_to_otf(woff2)
        tt = TTFont(io.BytesIO(otf_bytes), lazy=True)
        cmap = tt.getBestCmap() or {}
        codes = sorted(cp for cp in cmap if 0xE000 <= cp <= 0xF8FF)
        if not codes:
            return {}
        # Pillow 反复从 BytesIO 建字体时游标位置会错乱，落成临时文件最稳
        tmp_otf = self.cache_dir / f".tmp-{key}.otf"
        tmp_otf.write_bytes(otf_bytes)
        try:
            mapping = self._decode_font(tmp_otf, codes)
        finally:
            try:
                tmp_otf.unlink()
            except OSError:
                pass

        self.stats["glyphs"] += len(mapping)
        self._save_shape_map()
        try:
            cache_path.write_text(
                json.dumps({str(k): v for k, v in mapping.items()},
                           ensure_ascii=False),
                "utf-8",
            )
        except OSError:
            pass
        return mapping

    def _decode_font(self, otf_path: Path, codes: list[int]) -> dict[int, str]:
        chars = [chr(c) for c in codes]
        # 1) 粗筛
        vec = _vectors(str(otf_path), chars)
        ok = np.linalg.norm(vec, axis=1) > 0
        codes = [c for c, k in zip(codes, ok) if k]
        chars = [c for c, k in zip(chars, ok) if k]
        vec = vec[ok]
        if not chars:
            return {}

        # 形状缓存：同一字形的粗筛向量在不同字体里完全一致，命中就免去细比
        quant = np.round(vec * 255).astype(np.uint8)
        keys = [hashlib.sha1(row.tobytes()).hexdigest()[:16] for row in quant]
        mapping: dict[int, str] = {}
        todo: list[int] = []
        for i, k in enumerate(keys):
            cached = self._shape_map.get(k)
            if cached is not None:
                mapping[codes[i]] = cached
            else:
                todo.append(i)
        if not todo:
            return mapping

        sub_vec = vec[todo]
        cand_idx, _cand_scores = self.bank.coarse(sub_vec, FINE_TOPK)

        # 2) 细比 + 同形裁决
        for row, i in enumerate(todo):
            q = _glyph_bitmap(str(otf_path), chars[i], FINE_PX, FINE_GRID)
            if q is None:
                continue
            pool: list[tuple[float, int, str]] = []
            for j in cand_idx[row]:
                ref_char = self.bank.chars[int(j)]
                rbmp = self._ref_bitmap(ref_char)
                if rbmp is None:
                    continue
                pool.append((_corr(q, rbmp),
                             char_priority(ord(ref_char)), ref_char))
            if not pool:
                continue
            top = max(p[0] for p in pool)
            near = [p for p in pool if p[0] >= top - FINE_TIE]
            fine, _prio, best_char = min(near, key=lambda p: (p[1], -p[0]))
            if fine < self.min_score:
                self.stats["unmapped"] += 1
                continue
            mapping[codes[i]] = best_char
            self._shape_map[keys[i]] = best_char
        return mapping

    @staticmethod
    def _woff2_to_otf(woff2: bytes) -> bytes:
        try:
            tt = TTFont(io.BytesIO(woff2))
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"woff2 解析失败: {exc}") from exc
        tt.flavor = None
        buf = io.BytesIO()
        tt.save(buf)
        return buf.getvalue()

    # ---- 对外
    def decode(self, text: str, mapping: dict[int, str]) -> str:
        if not mapping:
            return text
        return "".join(mapping.get(ord(ch), ch) if PUA(ch) else ch for ch in text)

    def decode_chapter(
        self, text: str, faces: dict[str, str], preferred: Optional[str],
        fetcher,
    ) -> tuple[str, dict]:
        """按页面里的 @font-face 解码整章文本。"""
        if not any(PUA(ch) for ch in text):
            return text, {"font": None, "remaining": 0}
        order = []
        if preferred and preferred in faces:
            order.append(preferred)
        order += [f for f in faces if f not in order]
        best_text, best_left, used = text, sum(PUA(ch) for ch in text), None
        for family in order:
            url = faces.get(family)
            if not url:
                continue
            try:
                woff2 = fetcher.get(url, headers={"Accept": "*/*"})
            except Exception:  # noqa: BLE001
                continue
            try:
                mapping = self.mapping_for(woff2)
            except Exception as exc:  # noqa: BLE001
                WARN(f"字体解码失败 {family}: {exc}")
                continue
            if not mapping:
                continue
            cand = self.decode(text, mapping)
            left = sum(1 for ch in cand if PUA(ch))
            if left < best_left:
                best_text, best_left, used = cand, left, family
            if left == 0:
                break
        return best_text, {"font": used, "remaining": best_left}
