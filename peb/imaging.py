"""Image loading, EXIF metadata extraction and JPEG preparation."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
from pathlib import Path

from PIL import Image, ImageCms, ImageOps

try:  # HEIC/HEIF (iPhone) support is optional but strongly recommended.
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_SUPPORTED = True
except Exception:  # pragma: no cover - depends on platform wheels
    HEIF_SUPPORTED = False

Image.MAX_IMAGE_PIXELS = 300_000_000  # allow very large panoramas / scans

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp", ".bmp"}

_EXIF_IFD = 0x8769
_GPS_IFD = 0x8825
_SRGB = ImageCms.createProfile("sRGB")


# --------------------------------------------------------------------------- EXIF

def _num(v):
    try:
        return float(v)
    except Exception:
        try:
            n, d = v
            return float(n) / float(d) if d else None
        except Exception:
            return None


def _dms_to_deg(vals, ref):
    try:
        d, m, s = (_num(x) for x in list(vals)[:3])
    except Exception:
        return None
    if d is None or m is None or s is None:
        return None
    deg = d + m / 60.0 + s / 3600.0
    if isinstance(ref, bytes):
        ref = ref.decode("ascii", "ignore")
    if str(ref).strip().upper() in ("S", "W"):
        deg = -deg
    return deg


def _parse_exif_datetime(value):
    if not value:
        return None
    if isinstance(value, bytes):
        value = value.decode("ascii", "ignore")
    value = str(value).replace("\x00", "").strip()
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            parsed = dt.datetime.strptime(value[:19], fmt)
            if parsed.year < 1900:
                return None
            return parsed
        except ValueError:
            continue
    return None


def _clean_str(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", "ignore")
    return str(value).replace("\x00", "").strip()


def _camera(make, model):
    make, model = _clean_str(make), _clean_str(model)
    if not model:
        return make
    if make and not model.lower().startswith(make.split()[0].lower()):
        return f"{make} {model}"
    return model


def _offset(value):
    s = _clean_str(value)
    if len(s) == 6 and s[0] in "+-" and s[3] == ":":
        return s
    return None


def read_exif(im: Image.Image) -> dict:
    """Return capture date/time, UTC offset, GPS position and camera from EXIF."""
    out = {"datetime": None, "offset": None, "lat": None, "lon": None, "camera": ""}
    try:
        exif = im.getexif()
    except Exception:
        return out
    if not exif:
        return out
    try:
        sub = exif.get_ifd(_EXIF_IFD)
    except Exception:
        sub = {}
    taken = _parse_exif_datetime(sub.get(0x9003)) or _parse_exif_datetime(sub.get(0x9004))
    if taken:
        out["datetime"] = taken.strftime("%Y-%m-%dT%H:%M:%S")
        out["offset"] = _offset(sub.get(0x9011)) or _offset(sub.get(0x9010))
    out["camera"] = _camera(exif.get(0x010F), exif.get(0x0110))
    try:
        gps = exif.get_ifd(_GPS_IFD)
    except Exception:
        gps = {}
    if gps:
        lat = _dms_to_deg(gps.get(2), gps.get(1)) if gps.get(2) else None
        lon = _dms_to_deg(gps.get(4), gps.get(3)) if gps.get(4) else None
        if (
            lat is not None and lon is not None
            and -90 <= lat <= 90 and -180 <= lon <= 180
            and not (abs(lat) < 1e-6 and abs(lon) < 1e-6)
        ):
            out["lat"], out["lon"] = round(lat, 6), round(lon, 6)
    return out


# --------------------------------------------------------------------------- pixels

def _to_srgb(im: Image.Image) -> Image.Image:
    """Normalize any mode/profile to plain 8-bit sRGB on a white background."""
    icc = im.info.get("icc_profile")
    if im.mode in ("I;16", "I;16B", "I;16L", "I"):  # rare 16-bit grayscale scans
        im = im.convert("I")
        if im.getextrema()[1] > 255:
            im = im.point(lambda v: v * (1 / 256))
        im = im.convert("L")
    elif im.mode == "F":
        im = im.convert("L")
    if im.mode == "P":
        im = im.convert("RGBA")
    if im.mode in ("RGBA", "LA", "PA"):
        bg = Image.new("RGB", im.size, (255, 255, 255))
        rgba = im.convert("RGBA")
        bg.paste(rgba, mask=rgba.getchannel("A"))
        im = bg
    if icc:
        try:
            src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            mode = "RGB" if im.mode in ("RGB", "CMYK", "L") else None
            if mode:
                im = ImageCms.profileToProfile(im, src, _SRGB, outputMode="RGB")
        except Exception:
            pass
    if im.mode != "RGB":
        im = im.convert("RGB")
    return im


def open_oriented(path: Path, max_side: int | None = None) -> Image.Image:
    """Open an image upright (EXIF orientation applied) as sRGB, optionally downscaled."""
    im = Image.open(path)
    if max_side and im.format == "JPEG":
        try:
            im.draft("RGB", (max_side, max_side))  # fast DCT downscale; stays >= max_side
        except Exception:
            pass
    im = ImageOps.exif_transpose(im)
    im = _to_srgb(im)
    if max_side and max(im.size) > max_side:
        im.thumbnail((max_side, max_side), Image.LANCZOS)
    return im


def ingest(path: Path, thumb_path: Path) -> dict:
    """Read metadata and write a JPEG thumbnail. Returns facts about the photo."""
    with Image.open(path) as raw:
        exif = read_exif(raw)
        fmt = raw.format
        width, height = raw.size
        try:
            orientation = raw.getexif().get(0x0112, 1)
        except Exception:
            orientation = 1
        if orientation in (5, 6, 7, 8):  # rotated 90/270 degrees
            width, height = height, width
    thumb = open_oriented(path, max_side=640)
    thumb.save(thumb_path, "JPEG", quality=82, optimize=True)
    return {"width": width, "height": height, "format": fmt, "exif": exif}


def fit_size(width: int, height: int, box_w: float, box_h: float) -> tuple[int, int]:
    s = min(box_w / width, box_h / height, 1.0)
    return max(1, round(width * s)), max(1, round(height * s))


def encode_jpeg(im: Image.Image, target_px: tuple[int, int], quality: int) -> bytes:
    """Resize (never upscale) and encode as a baseline JPEG for PDF embedding."""
    tw, th = target_px
    if im.size[0] > tw or im.size[1] > th:
        im = im.resize((tw, th), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(
        buf, "JPEG", quality=quality, optimize=True,
        subsampling=0 if quality >= 88 else 2,
    )
    return buf.getvalue()


def file_sha1(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
