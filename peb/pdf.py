"""PDF layout and generation.

Page format follows USCIS "Tips for Filing Forms by Mail" / online filing guidance:
  * single-sided US Letter (8.5 x 11 in) pages, portrait
  * applicant name (and A-Number) at the top of every page
  * "Page X of Y" numbering
  * high-contrast black text and rules, so pages stay legible when USCIS scans
    them in black-and-white or grayscale
  * online filing: each file <= 12 MB, plain (unencrypted, no password) PDF
"""
from __future__ import annotations

import datetime as dt
import io
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
from reportlab.lib.colors import Color
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas as rl_canvas

from . import imaging
from .geo import GOOGLE_ATTRIBUTION, OSM_ATTRIBUTION, GeoError

# ----------------------------------------------------------------- page geometry
PAGE_W, PAGE_H = 612.0, 792.0          # US Letter in points (72 pt = 1 in)
MARGIN = 36.0                          # 0.5 in on all sides
CONTENT_W = PAGE_W - 2 * MARGIN
HEADER_H = 30.0
FOOTER_H = 14.0
BODY_TOP = PAGE_H - MARGIN - HEADER_H - 10
BODY_BOTTOM = MARGIN + FOOTER_H + 8
BODY_H = BODY_TOP - BODY_BOTTOM
GUTTER = 14.0

INK = Color(0.08, 0.08, 0.08)
MUTED = Color(0.30, 0.30, 0.30)
RULE = Color(0.62, 0.62, 0.62)
ZEBRA = Color(0.945, 0.945, 0.945)

REG, BOLD, ITAL = "Helvetica", "Helvetica-Bold", "Helvetica-Oblique"

ONLINE_LIMIT_BYTES = 12_000_000        # USCIS: "Files must not be larger than 12MB."
SIZE_BUDGET = 0.95                     # safety margin under the limit

# (dpi, jpeg quality), best first. Generation starts at the chosen preset and only
# steps down when needed to keep the file under the online-filing size limit.
QUALITY_LADDER = [(300, 88), (250, 86), (220, 85), (200, 83), (180, 81), (160, 79), (150, 76), (130, 72)]
QUALITY_START = {"high": 0, "standard": 2, "compact": 5}

@dataclass(frozen=True)
class Layout:
    rows: int
    row_gap: float
    img_frac: float       # max share of the content width used by the photo
    map_size: float       # map thumbnail edge, points
    side_min: float       # info column width from which the map sits beside the text
    date_size: float
    text_size: float
    desc_sizes: tuple     # description font sizes to try, largest first

    @property
    def card_h(self) -> float:
        return (BODY_H - self.row_gap * (self.rows - 1)) / self.rows


LAYOUTS = {
    2: Layout(rows=2, row_gap=20, img_frac=0.62, map_size=104, side_min=236,
              date_size=10.5, text_size=9, desc_sizes=(9.5, 9, 8.5, 8, 7.5)),
    3: Layout(rows=3, row_gap=16, img_frac=0.53, map_size=86, side_min=226,
              date_size=10, text_size=8.5, desc_sizes=(9, 8.5, 8, 7.5, 7)),
}


# ------------------------------------------------------------------------- text
_REPLACE = {
    "\u2212": "-", "\u2010": "-", "\u2011": "-", "\u00a0": " ", "\u2009": " ", "\u202f": " ",
    "\u2002": " ", "\u2003": " ", "\u2192": "->", "\u2190": "<-", "\u2032": "'", "\u2033": '"',
    "\t": " ", "\r": "",
}


def safe(text) -> str:
    """Make text printable with the standard PDF fonts (Windows-1252 repertoire)."""
    if text is None:
        return ""
    out = []
    for ch in str(text):
        ch = _REPLACE.get(ch, ch)
        if ch == "\n" or len(ch) > 1:
            out.append(ch)
            continue
        if unicodedata.category(ch) == "Cc":
            continue
        try:
            ch.encode("cp1252")
            out.append(ch)
        except UnicodeEncodeError:
            ascii_ = unicodedata.normalize("NFKD", ch).encode("ascii", "ignore").decode()
            if ascii_:
                out.append(ascii_)
            elif unicodedata.category(ch) not in ("So", "Sk", "Mn", "Me", "Cf", "Cs", "Co", "Cn"):
                out.append("?")
    return "".join(out)


def unprintable(text) -> bool:
    """True when the text contains letters that cannot be printed (e.g. non-Latin script)."""
    raw = str(text or "")
    return safe(raw).count("?") > raw.count("?")


def sw(text: str, font: str, size: float) -> float:
    return stringWidth(text, font, size)


def wrap(text: str, font: str, size: float, width: float, first_indent: float = 0.0) -> list[str]:
    lines: list[str] = []
    for para in text.split("\n"):
        words = para.split()
        line = ""
        limit = width - (first_indent if not lines else 0)
        if not words:
            lines.append("")
            continue
        for word in words:
            cand = f"{line} {word}" if line else word
            if sw(cand, font, size) <= limit:
                line = cand
                continue
            if line:
                lines.append(line)
                limit = width
                line = ""
            while sw(word, font, size) > limit:  # hard-break very long words / URLs
                k = len(word)
                while k > 1 and sw(word[:k], font, size) > limit:
                    k -= 1
                lines.append(word[:k])
                limit = width
                word = word[k:]
            line = word
        lines.append(line)
    while lines and not lines[-1]:
        lines.pop()
    return lines


def ellipsize(text: str, font: str, size: float, width: float) -> str:
    if sw(text, font, size) <= width:
        return text
    while text and sw(text + "\u2026", font, size) > width:
        text = text[:-1]
    return text.rstrip(" ,;") + "\u2026"


def draw_lines(c, lines, x, y, font, size, leading, color, char_space=0.0):
    for ln in lines:
        if c is not None:
            c.setFont(font, size)
            c.setFillColor(color)
            c.drawString(x, y - size * 0.95, ln, charSpace=char_space)
        y -= leading
    return y


# ----------------------------------------------------------------- formatting
def fmt_date_long(iso: str) -> str:
    d = dt.date.fromisoformat(iso)
    return f"{d:%A}, {d:%B} {d.day}, {d.year}"


def fmt_date_short(iso: str) -> str:
    d = dt.date.fromisoformat(iso)
    return f"{d:%b} {d.day}, {d.year}"


def fmt_time(hhmm: str) -> str:
    h, m = (int(x) for x in hhmm.split(":")[:2])
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def fmt_coords(lat: float, lon: float) -> str:
    return (f"{abs(lat):.5f}\u00b0 {'N' if lat >= 0 else 'S'}, "
            f"{abs(lon):.5f}\u00b0 {'E' if lon >= 0 else 'W'}")


def maps_url(lat: float, lon: float) -> str:
    return f"https://www.google.com/maps/search/?api=1&query={lat:.6f},{lon:.6f}"


def has_coords(p: dict) -> bool:
    return p.get("lat") is not None and p.get("lon") is not None


def time_line(p: dict) -> str:
    if not p.get("date"):
        return ""
    t = fmt_time(p["time"]) if p.get("time") else ""
    off = (p.get("exif") or {}).get("offset")
    if t and off and p.get("date_source") == "exif":  # offset is only known for the camera's own time
        t += f" (UTC{off})"
    return t


# ----------------------------------------------------------------- the photo card
def image_box(p: dict, lay: Layout, w: float = CONTENT_W) -> tuple[float, float]:
    iw, ih = max(1, p.get("width") or 1), max(1, p.get("height") or 1)
    s = min(w * lay.img_frac / iw, lay.card_h / ih)
    return iw * s, ih * s


def compose_card(c, p: dict, x: float, top: float, lay: Layout, *,
                 img_jpeg: bytes | None = None, map_jpeg: bytes | None = None,
                 map_attr: str = "", want_map: bool = False, show_file: bool = True) -> dict:
    """Lay out (and draw, when c is given) one photo with its caption.

    With c=None nothing is drawn; the return value reports whether the
    description fits, so the UI can warn before the PDF is made.
    """
    w, h = CONTENT_W, lay.card_h
    bottom = top - h
    dw, dh = image_box(p, lay, w)
    if c is not None and img_jpeg:
        c.drawImage(ImageReader(io.BytesIO(img_jpeg)), x, top - dh, dw, dh)
        c.setStrokeColor(RULE)
        c.setLineWidth(0.4)
        c.rect(x, top - dh, dw, dh, stroke=1, fill=0)

    ix = x + dw + GUTTER
    iw = x + w - ix
    ts = lay.text_size
    has_map = want_map and (map_jpeg is not None or c is None)
    S = lay.map_size
    side = has_map and iw >= lay.side_min
    tw = iw - S - 10 if side else iw
    y = top

    # -- date and time
    if p.get("date"):
        y = draw_lines(c, wrap(fmt_date_long(p["date"]), BOLD, lay.date_size, tw), ix, y,
                       BOLD, lay.date_size, lay.date_size * 1.22, INK)
    else:
        y = draw_lines(c, ["Date not available"], ix, y, ITAL, ts, ts * 1.25, MUTED)
    tl = time_line(p)
    if tl:
        y = draw_lines(c, wrap(tl, REG, ts - 1, tw), ix, y, REG, ts - 1, (ts - 1) * 1.25, MUTED)

    # -- place (coordinates only stand in when there is no place name at all)
    place = safe(p.get("place", "")).strip()
    loc = place or (fmt_coords(p["lat"], p["lon"]) if has_coords(p) else "")
    if loc:
        y -= 5
        lines = wrap(loc, REG, ts, tw)
        if len(lines) > 3:
            lines = lines[:2] + [ellipsize(" ".join(lines[2:]), REG, ts, tw)]
        y0 = y
        y = draw_lines(c, lines, ix, y, REG, ts, ts * 1.22, INK)
        if c is not None and has_coords(p):
            c.linkURL(maps_url(p["lat"], p["lon"]), (ix, y, ix + tw, y0), relative=0, thickness=0)
        if p.get("coord_source") == "exif":
            size = ts - 1.5
            y = draw_lines(c, ["From photo GPS data"], ix, y, REG, size, size * 1.25, MUTED)

    # -- map thumbnail
    if has_map:
        mx, mtop = (ix + iw - S, top) if side else (ix, y - 6)
        if c is not None and map_jpeg:
            c.drawImage(ImageReader(io.BytesIO(map_jpeg)), mx, mtop - S, S, S)
            c.setStrokeColor(RULE)
            c.setLineWidth(0.4)
            c.rect(mx, mtop - S, S, S, stroke=1, fill=0)
            c.linkURL(maps_url(p["lat"], p["lon"]), (mx, mtop - S, mx + S, mtop), relative=0, thickness=0)
        mb = mtop - S
        if map_attr:
            draw_lines(c, [ellipsize(map_attr, REG, 4.8, S)], mx, mb - 1.5, REG, 4.8, 6, MUTED)
            mb -= 7
        y = min(y, mb) if side else mb
    y -= 7

    # -- people
    people = safe(p.get("people", "")).strip()
    if people:
        label = "Pictured: "
        size = ts - 0.5
        lw = sw(label, BOLD, size)
        lines = wrap(people, REG, size, iw, first_indent=lw)
        if c is not None:
            c.setFont(BOLD, size)
            c.setFillColor(INK)
            c.drawString(ix, y - size * 0.95, label)
        first = draw_lines(c, lines[:1], ix + lw, y, REG, size, size * 1.25, INK)
        y = draw_lines(c, lines[1:], ix, first, REG, size, size * 1.25, INK)
        y -= 4

    # -- description: largest size that fits, else truncated with an ellipsis
    file_h = 10 if show_file else 0
    avail = y - (bottom + file_h)
    desc = safe(p.get("description", "")).strip()
    fit = {"fits": True, "font_size": lay.desc_sizes[0], "overflow_chars": 0, "space_lines": 0}
    if desc:
        for size in lay.desc_sizes:
            lead = size * 1.3
            lines = wrap(desc, REG, size, iw)
            if len(lines) * lead <= avail:
                fit["font_size"] = size
                break
        else:
            size = lay.desc_sizes[-1]
            lead = size * 1.3
            keep = max(0, int(avail // lead))
            shown = lines[:keep]
            if shown:
                shown[-1] = ellipsize(shown[-1] + " \u2026", REG, size, iw)
            hidden = " ".join(lines[keep:])
            fit = {"fits": False, "font_size": size, "overflow_chars": len(hidden) + 1, "space_lines": keep}
            lines = shown
        y = draw_lines(c, lines, ix, y, REG, size, size * 1.3, INK)

    # -- original file name / camera (helps the officer trace the original)
    if show_file and p.get("filename"):
        text = f"Original file: {safe(p['filename'])}"
        if p.get("camera"):
            text += f" \u00b7 {safe(p['camera'])}"
        fy = max(y - 4, bottom + 8)
        draw_lines(c, [ellipsize(text, REG, 6.3, iw)], ix, fy, REG, 6.3, 8, MUTED)
    fit["img_box"] = (dw, dh)
    return fit


# --------------------------------------------------------------- header / footer
def draw_header(c, s: dict, part_label: str = ""):
    top = PAGE_H - MARGIN
    name = safe(s.get("applicant_name", "")).strip()
    anum = safe(s.get("a_number", "")).strip()
    receipt = safe(s.get("receipt_number", "")).strip()
    title = safe(s.get("exhibit_title", "")).strip() or "Photographic Evidence"
    if part_label:
        title += f" ({part_label})"
    right1 = f"A-Number: {anum}" if anum else ""
    right2 = f"Receipt No.: {receipt}" if receipt else ""
    r1w = sw(right1, BOLD, 9.5) if right1 else 0
    r2w = sw(right2, REG, 8) if right2 else 0
    left1, left2 = (name, title) if name else (title, "")
    c.setFillColor(INK)
    c.setFont(BOLD, 10.5)
    c.drawString(MARGIN, top - 10, ellipsize(left1, BOLD, 10.5, CONTENT_W - r1w - 16))
    if right1:
        c.setFont(BOLD, 9.5)
        c.drawRightString(PAGE_W - MARGIN, top - 10, right1)
    if left2:
        c.setFont(REG, 8.5)
        c.drawString(MARGIN, top - 22, ellipsize(left2, REG, 8.5, CONTENT_W - r2w - 16))
    if right2:
        c.setFillColor(MUTED)
        c.setFont(REG, 8)
        c.drawRightString(PAGE_W - MARGIN, top - 22, right2)
    c.setStrokeColor(INK)
    c.setLineWidth(0.8)
    c.line(MARGIN, top - HEADER_H + 2, PAGE_W - MARGIN, top - HEADER_H + 2)


def draw_footer(c, page: int, pages: int):
    y = MARGIN
    c.setStrokeColor(RULE)
    c.setLineWidth(0.5)
    c.line(MARGIN, y + FOOTER_H - 2, PAGE_W - MARGIN, y + FOOTER_H - 2)
    c.setFillColor(INK)
    c.setFont(BOLD, 8.5)
    c.drawRightString(PAGE_W - MARGIN, y + 2, f"Page {page} of {pages}")


# -------------------------------------------------------------------- index page
INDEX_ROW_H = 13.5
INDEX_COLS = [("No.", 26), ("Date", 74), ("Location", 158), ("Description", None), ("Page", 34)]


def _index_intro(c, s: dict, photos: list, numbers: list, total: int, pages: int, y: float) -> float:
    x = MARGIN
    title = safe(s.get("exhibit_title", "")).strip() or "Photographic Evidence"
    y = draw_lines(c, wrap(title, BOLD, 15, CONTENT_W), x, y, BOLD, 15, 18, INK)
    y = draw_lines(c, ["Index of photographs"], x, y - 1, REG, 10.5, 15, MUTED)
    y -= 8
    dates = sorted(p["date"] for p in photos if p.get("date"))
    count = str(len(photos))
    if numbers and len(photos) != total:
        count += f" (Photos {numbers[0]}\u2013{numbers[-1]} of {total})"
    if dates:
        span = fmt_date_long(dates[0]).split(", ", 1)[1]
        if dates[-1] != dates[0]:
            span += " \u2013 " + fmt_date_long(dates[-1]).split(", ", 1)[1]
        count += f", dated {span}"
    rows = [
        ("Applicant", safe(s.get("applicant_name", "")).strip()),
        ("A-Number", safe(s.get("a_number", "")).strip()),
        ("Receipt No.", safe(s.get("receipt_number", "")).strip()),
        ("Photographs", count),
        ("This document", f"{pages} page{'s' if pages != 1 else ''}, US Letter, single-sided"),
    ]
    for label, value in rows:
        if not value:
            continue
        if c is not None:
            c.setFont(BOLD, 9)
            c.setFillColor(INK)
            c.drawString(x, y - 9 * 0.95, label)
        y = draw_lines(c, wrap(value, REG, 9, CONTENT_W - 90), x + 90, y, REG, 9, 12.5, INK)
    return y - 14


def _index_table(c, rows: list, y: float, header: bool = True) -> float:
    x = MARGIN
    fixed = sum(wd for _, wd in INDEX_COLS if wd)
    widths = [wd if wd else CONTENT_W - fixed for _, wd in INDEX_COLS]
    if header:
        if c is not None:
            c.setStrokeColor(INK)
            c.setLineWidth(0.8)
            c.line(x, y - INDEX_ROW_H, x + CONTENT_W, y - INDEX_ROW_H)
            cx = x
            for (label, _), wd in zip(INDEX_COLS, widths):
                c.setFont(BOLD, 8)
                c.setFillColor(INK)
                c.drawString(cx + 3, y - 9.6, label)
                cx += wd
        y -= INDEX_ROW_H
    for i, row in enumerate(rows):
        if c is not None:
            if i % 2 == 1:
                c.setFillColor(ZEBRA)
                c.rect(x, y - INDEX_ROW_H, CONTENT_W, INDEX_ROW_H, stroke=0, fill=1)
            cx = x
            for val, wd in zip(row, widths):
                c.setFont(REG, 8)
                c.setFillColor(INK)
                c.drawString(cx + 3, y - 9.4, ellipsize(val, REG, 8, wd - 6))
                cx += wd
        y -= INDEX_ROW_H
    if c is not None:
        c.setStrokeColor(RULE)
        c.setLineWidth(0.5)
        c.line(x, y, x + CONTENT_W, y)
    return y


def index_rows_per_page(s, photos, numbers, total) -> tuple[int, int]:
    intro_bottom = _index_intro(None, s, photos, numbers, total, 99, BODY_TOP)
    first = int((intro_bottom - BODY_BOTTOM) // INDEX_ROW_H) - 1
    rest = int(BODY_H // INDEX_ROW_H) - 1
    return max(1, first), max(1, rest)


def count_index_pages(n: int, first: int, rest: int) -> int:
    return 1 if n <= first else 1 + math.ceil((n - first) / rest)


# -------------------------------------------------------------------------- PDF
def _slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")[:60]


def render_pdf(path: Path, s: dict, photos: list, numbers: list, total: int, imgs: dict, maps: dict,
               map_attr: str, part_label: str = "") -> int:
    lay = LAYOUTS[int(s.get("per_page", 2))]
    per = lay.rows
    photo_pages = math.ceil(len(photos) / per) if photos else 0
    first, rest = index_rows_per_page(s, photos, numbers, total)
    idx_pages = count_index_pages(len(photos), first, rest) if s.get("index_page", True) else 0
    pages = idx_pages + photo_pages

    c = rl_canvas.Canvas(str(path), pagesize=(PAGE_W, PAGE_H), pageCompression=1)
    title = safe(s.get("exhibit_title", "")).strip() or "Photographic Evidence"
    c.setTitle(title + (f" ({part_label})" if part_label else ""))
    c.setAuthor(safe(s.get("applicant_name", "")).strip())
    c.setSubject("Photographic evidence")
    c.setCreator("Photo Evidence Builder")
    page = 0

    if idx_pages:
        rows = []
        for i, p in enumerate(photos):
            loc = safe(p.get("place", "")).strip() or (fmt_coords(p["lat"], p["lon"]) if has_coords(p) else "")
            desc = " ".join(safe(p.get("description", "")).split())
            rows.append([str(numbers[i]), fmt_date_short(p["date"]) if p.get("date") else "", loc, desc,
                         str(idx_pages + i // per + 1)])
        start = 0
        for ip in range(idx_pages):
            page += 1
            draw_header(c, s, part_label)
            y = BODY_TOP
            cap = rest
            if ip == 0:
                y = _index_intro(c, s, photos, numbers, total, pages, y)
                cap = first
            _index_table(c, rows[start:start + cap], y)
            start += cap
            draw_footer(c, page, pages)
            c.showPage()

    for pg in range(photo_pages):
        page += 1
        draw_header(c, s, part_label)
        chunk = photos[pg * per:(pg + 1) * per]
        top = BODY_TOP
        for j, p in enumerate(chunk):
            compose_card(c, p, MARGIN, top, lay,
                         img_jpeg=imgs.get(p["id"]), map_jpeg=maps.get(p["id"]),
                         map_attr=map_attr, want_map=p["id"] in maps,
                         show_file=s.get("show_file_info", True))
            top -= lay.card_h
            if j < len(chunk) - 1:
                c.setStrokeColor(RULE)
                c.setLineWidth(0.5)
                c.line(MARGIN, top - lay.row_gap / 2, PAGE_W - MARGIN, top - lay.row_gap / 2)
            top -= lay.row_gap
        draw_footer(c, page, pages)
        c.showPage()
    c.save()
    return pages


def check_fit(s: dict, photos: list, maps_on: bool) -> dict:
    lay = LAYOUTS[int(s.get("per_page", 2))]
    out = {}
    for i, p in enumerate(photos):
        f = compose_card(None, p, MARGIN, BODY_TOP, lay,
                         want_map=maps_on and has_coords(p), show_file=s.get("show_file_info", True))
        out[p["id"]] = {k: f[k] for k in ("fits", "font_size", "overflow_chars")}
    return out


class Generator:
    """Prepares images/maps at the best quality that fits the size limit, then writes PDF(s)."""

    def __init__(self, store, geo):
        self.store = store
        self.geo = geo

    def _prep(self, p: dict, box_pt: tuple[float, float], dpi: int) -> Path:
        """Upright sRGB copy at the largest size we will ever embed (cached on disk,
        so slow HEIC decoding happens once and memory use stays small)."""
        w, h = imaging.fit_size(p["width"], p["height"], box_pt[0] / 72 * dpi, box_pt[1] / 72 * dpi)
        cache = self.store.cache_dir / "prep" / f"{p['id']}_{w}x{h}.jpg"
        if not cache.exists():
            cache.parent.mkdir(parents=True, exist_ok=True)
            im = imaging.open_oriented(self.store.photo_path(p), max_side=max(w, h))
            if im.size[0] > w or im.size[1] > h:
                im = im.resize((w, h), Image.LANCZOS)
            tmp = cache.with_suffix(".tmp")
            im.save(tmp, "JPEG", quality=95, subsampling=0)
            tmp.replace(cache)
        return cache

    def _map_jpeg(self, p: dict, s: dict, lay: Layout) -> bytes:
        path = self.geo.map_image(p["lat"], p["lon"], s["map_provider"], int(s.get("map_zoom", 15)),
                                  s.get("google_api_key", ""))
        im = Image.open(path).convert("RGB")
        px = round(lay.map_size / 72 * 300)
        if im.size[0] > px:
            im = im.resize((px, px), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=86, optimize=True)
        return buf.getvalue()

    def generate(self, s: dict, photos: list, out_dir: Path) -> dict:
        if not photos:
            raise ValueError("Add at least one photo first.")
        lay = LAYOUTS[int(s.get("per_page", 2))]
        warnings: list[str] = []
        if not safe(s.get("applicant_name", "")).strip():
            warnings.append("Applicant name is empty. USCIS asks for your name at the top of each page of photos.")

        # ---- maps
        provider = s.get("map_provider", "osm")
        maps: dict[str, bytes] = {}
        if provider != "none":
            for p in photos:
                if has_coords(p):
                    try:
                        maps[p["id"]] = self._map_jpeg(p, s, lay)
                    except (GeoError, OSError) as e:
                        warnings.append(f"Map for {p['filename']} could not be loaded ({e}); the photo is printed without a map.")
        map_attr = {"osm": OSM_ATTRIBUTION, "google": GOOGLE_ATTRIBUTION}.get(provider, "")

        # ---- addresses: GPS-tagged photos without a place name get one looked up now
        for i, p in enumerate(photos):
            if not has_coords(p) or safe(p.get("place", "")).strip():
                continue
            place, why = "", "maps are turned off" if provider == "none" else "no address found"
            if provider != "none":
                try:
                    place = self.geo.reverse(p["lat"], p["lon"], provider, s.get("google_api_key", ""))
                except GeoError as e:
                    why = str(e)
            if place:
                p["place"] = place
                self.store.set_place(p["id"], place)
            else:
                warnings.append(f"Photo {i + 1} ({p['filename']}): couldn't look up an address for its GPS "
                                f"location ({why}), so coordinates were printed. Type a place name to replace them.")

        for p in photos:
            for field in ("description", "people", "place"):
                if unprintable(p.get(field)):
                    warnings.append(f"{p['filename']}: the {field} contains characters that cannot be printed "
                                    "(they appear as ?). USCIS requires English text or a certified translation.")

        # ---- choose the best quality level that fits
        start = QUALITY_START.get(s.get("quality", "standard"), 2)
        limit = ONLINE_LIMIT_BYTES if s.get("target", "online") == "online" else None
        boxes = {p["id"]: image_box(p, lay) for p in photos}
        top_dpi = QUALITY_LADDER[start][0]
        prepared = {p["id"]: self._prep(p, boxes[p["id"]], top_dpi) for p in photos}
        encoded: dict[int, dict[str, bytes]] = {}

        def level(li: int) -> dict[str, bytes]:
            if li not in encoded:
                dpi, q = QUALITY_LADDER[li]
                out = {}
                for p in photos:
                    bw, bh = boxes[p["id"]]
                    px = imaging.fit_size(p["width"], p["height"], bw / 72 * dpi, bh / 72 * dpi)
                    with Image.open(prepared[p["id"]]) as im:
                        out[p["id"]] = imaging.encode_jpeg(im.convert("RGB"), px, q)
                encoded[li] = out
            return encoded[li]

        n_pages = math.ceil(len(photos) / lay.rows) + 1
        overhead = 25_000 + 4_000 * n_pages + sum(len(b) for b in maps.values())

        def total(li: int) -> int:
            return sum(len(b) for b in level(li).values()) + overhead

        chosen, split = start, False
        if limit:
            budget = limit * SIZE_BUDGET
            last = len(QUALITY_LADDER) - 1
            if total(start) > budget:
                if total(last) > budget:
                    chosen, split = last, True
                else:
                    lo, hi = start, last  # total(lo) > budget >= total(hi)
                    while hi - lo > 1:
                        mid = (lo + hi) // 2
                        lo, hi = (mid, hi) if total(mid) > budget else (lo, mid)
                    chosen = hi
        imgs = level(chosen)

        # ---- split into several files only if even the smallest setting is too big
        groups = [list(range(len(photos)))]
        if split:
            budget = limit * SIZE_BUDGET
            groups, cur, cur_size = [], [], 30_000
            for i, p in enumerate(photos):
                b = len(imgs[p["id"]]) + len(maps.get(p["id"], b"")) + 6_000
                if cur and cur_size + b > budget:
                    groups.append(cur)
                    cur, cur_size = [], 30_000
                cur.append(i)
                cur_size += b
            groups.append(cur)

        # ---- write
        out_dir.mkdir(parents=True, exist_ok=True)
        base = "_".join(x for x in (_slug(s.get("exhibit_title", "")) or "Photographic_Evidence",
                                    _slug(s.get("applicant_name", ""))) if x)
        files = []
        for gi, g in enumerate(groups):
            part = f"Part {gi + 1} of {len(groups)}" if len(groups) > 1 else ""
            name = base + (f"_Part{gi + 1}of{len(groups)}" if part else "") + ".pdf"
            path = out_dir / name
            try:
                if path.exists():
                    path.unlink()
            except OSError:  # e.g. the old file is open in a PDF viewer on Windows
                path = out_dir / (path.stem + dt.datetime.now().strftime("_%Y%m%d-%H%M%S") + ".pdf")
            sub = [photos[i] for i in g]
            numbers = [i + 1 for i in g]
            pages = render_pdf(path, s, sub, numbers, len(photos), imgs, maps, map_attr, part)
            size = path.stat().st_size
            if limit and size > limit:
                warnings.append(f"{path.name} is {size / 1e6:.1f} MB, above the 12 MB online-filing limit.")
            files.append({"name": path.name, "bytes": size, "pages": pages,
                          "photos": f"{numbers[0]}\u2013{numbers[-1]}" if len(numbers) > 1 else str(numbers[0])})

        fits = check_fit(s, photos, provider != "none")
        for i, p in enumerate(photos):
            if not fits[p["id"]]["fits"]:
                warnings.append(f"Photo {i + 1} ({p['filename']}): description was cut off "
                                f"(~{fits[p['id']]['overflow_chars']} characters). Shorten it"
                                + (" or use 2 photos per page." if lay.rows == 3 else "."))
        dpi, q = QUALITY_LADDER[chosen]
        return {"files": files, "dpi": dpi, "jpeg_quality": q, "reduced": chosen > start,
                "split": len(groups) > 1, "warnings": warnings}
