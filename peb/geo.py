"""Reverse/forward geocoding and small map thumbnails.

Providers:
  * "google" - Google Static Maps + Geocoding APIs (needs the user's own API key)
  * "osm"    - OpenStreetMap tiles + Nominatim (no key; light personal use only)
  * "none"   - offline: nothing is sent anywhere

Only coordinates / typed place names are sent to the provider - never photos.
Everything is cached on disk so each location is fetched once.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw

USER_AGENT = "PhotoEvidenceBuilder/1.0 (local desktop app; personal use)"
MAP_PX = 320  # logical map size in pixels (Google returns 2x for sharpness)
OSM_ATTRIBUTION = "\u00a9 OpenStreetMap contributors"
GOOGLE_ATTRIBUTION = "Map \u00a9 Google"


class GeoError(Exception):
    pass


class Geo:
    def __init__(self, cache_dir: Path):
        self.cache_dir = Path(cache_dir)
        (self.cache_dir / "maps").mkdir(parents=True, exist_ok=True)
        (self.cache_dir / "tiles").mkdir(parents=True, exist_ok=True)
        self._geo_cache_path = self.cache_dir / "geocode.json"
        try:
            self._geo_cache = json.loads(self._geo_cache_path.read_text("utf-8"))
        except Exception:
            self._geo_cache = {}
        self._lock = threading.Lock()
        self._nominatim_lock = threading.Lock()
        self._last_nominatim = 0.0

    # ------------------------------------------------------------------ http
    def _get(self, url: str, timeout: float = 15) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode("utf-8", "ignore")
            raise GeoError(f"HTTP {e.code} from {urllib.parse.urlsplit(url).netloc}: {body.strip()}") from None
        except Exception as e:
            raise GeoError(f"Network error: {e}") from None

    def _nominatim(self, path: str, params: dict):
        # Nominatim usage policy: max 1 request/second, identify the application.
        with self._nominatim_lock:
            wait = 1.1 - (time.time() - self._last_nominatim)
            if wait > 0:
                time.sleep(wait)
            try:
                data = self._get(f"https://nominatim.openstreetmap.org/{path}?" + urllib.parse.urlencode(params))
            finally:
                self._last_nominatim = time.time()
        return json.loads(data)

    def _cache_get(self, key):
        with self._lock:
            return self._geo_cache.get(key)

    def _cache_put(self, key, value):
        with self._lock:
            self._geo_cache[key] = value
            tmp = self._geo_cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._geo_cache), "utf-8")
            tmp.replace(self._geo_cache_path)

    # ------------------------------------------------------------- geocoding
    def reverse(self, lat: float, lon: float, provider: str, api_key: str = "") -> str:
        if provider == "none":
            return ""
        key = f"rev:{provider}:{lat:.5f},{lon:.5f}"
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        if provider == "google":
            if not api_key:
                raise GeoError("Google Maps API key is not set.")
            data = json.loads(self._get(
                "https://maps.googleapis.com/maps/api/geocode/json?"
                + urllib.parse.urlencode({"latlng": f"{lat},{lon}", "key": api_key, "language": "en"})
            ))
            if data.get("status") not in ("OK", "ZERO_RESULTS"):
                raise GeoError(f"Google Geocoding: {data.get('status')} {data.get('error_message', '')}".strip())
            results = data.get("results") or []
            place = results[0]["formatted_address"] if results else ""
        else:
            data = self._nominatim("reverse", {
                "format": "jsonv2", "lat": f"{lat:.6f}", "lon": f"{lon:.6f}",
                "zoom": 18, "addressdetails": 1, "accept-language": "en",
            })
            place = _format_nominatim(data)
        self._cache_put(key, place)
        return place

    def search(self, query: str, provider: str, api_key: str = "") -> list[dict]:
        query = query.strip()
        if not query or provider == "none":
            return []
        key = f"fwd:{provider}:{query.lower()}"
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        if provider == "google":
            if not api_key:
                raise GeoError("Google Maps API key is not set.")
            data = json.loads(self._get(
                "https://maps.googleapis.com/maps/api/geocode/json?"
                + urllib.parse.urlencode({"address": query, "key": api_key, "language": "en"})
            ))
            if data.get("status") not in ("OK", "ZERO_RESULTS"):
                raise GeoError(f"Google Geocoding: {data.get('status')} {data.get('error_message', '')}".strip())
            out = [
                {"label": r["formatted_address"],
                 "lat": round(r["geometry"]["location"]["lat"], 6),
                 "lon": round(r["geometry"]["location"]["lng"], 6)}
                for r in (data.get("results") or [])[:5]
            ]
        else:
            data = self._nominatim("search", {
                "format": "jsonv2", "q": query, "limit": 5, "addressdetails": 1, "accept-language": "en",
            })
            out = [
                {"label": _format_nominatim(r) or r.get("display_name", ""),
                 "lat": round(float(r["lat"]), 6), "lon": round(float(r["lon"]), 6)}
                for r in data
            ]
        self._cache_put(key, out)
        return out

    # ------------------------------------------------------------------ maps
    def map_image(self, lat: float, lon: float, provider: str, zoom: int = 15, api_key: str = "") -> Path:
        """Return the path of a cached square map thumbnail centred on (lat, lon)."""
        if provider == "none":
            raise GeoError("Maps are turned off.")
        zoom = int(min(18, max(3, zoom)))
        key_part = hashlib.sha1(api_key.encode()).hexdigest()[:6] if provider == "google" else ""
        path = self.cache_dir / "maps" / f"{provider}{key_part}_{zoom}_{lat:.5f}_{lon:.5f}.png"
        if path.exists():
            return path
        if provider == "google":
            if not api_key:
                raise GeoError("Google Maps API key is not set.")
            url = "https://maps.googleapis.com/maps/api/staticmap?" + urllib.parse.urlencode({
                "center": f"{lat:.6f},{lon:.6f}", "zoom": zoom, "size": f"{MAP_PX}x{MAP_PX}",
                "scale": 2, "maptype": "roadmap", "format": "png",
                "markers": f"color:red|{lat:.6f},{lon:.6f}", "key": api_key,
            })
            data = self._get(url)
            try:
                img = Image.open(io.BytesIO(data))
                img.load()
            except Exception:
                raise GeoError("Google Static Maps did not return an image (check the API key).")
            img.convert("RGB").save(path, "PNG", optimize=True)
        else:
            self._osm_map(lat, lon, zoom).save(path, "PNG", optimize=True)
        return path

    def _tile(self, z: int, x: int, y: int) -> Image.Image:
        p = self.cache_dir / "tiles" / str(z) / str(x) / f"{y}.png"
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(self._get(f"https://tile.openstreetmap.org/{z}/{x}/{y}.png"))
        return Image.open(p).convert("RGB")

    def _osm_map(self, lat: float, lon: float, z: int) -> Image.Image:
        n = 2 ** z
        lat_r = math.radians(max(-85.0511, min(85.0511, lat)))
        cx = (lon + 180.0) / 360.0 * n * 256
        cy = (1 - math.log(math.tan(lat_r) + 1 / math.cos(lat_r)) / math.pi) / 2 * n * 256
        left, top = cx - MAP_PX / 2, cy - MAP_PX / 2
        tx0, ty0 = math.floor(left / 256), math.floor(top / 256)
        tx1, ty1 = math.floor((left + MAP_PX) / 256), math.floor((top + MAP_PX) / 256)
        mosaic = Image.new("RGB", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256), (238, 238, 238))
        for tx in range(tx0, tx1 + 1):
            for ty in range(ty0, ty1 + 1):
                if 0 <= ty < n:
                    mosaic.paste(self._tile(z, tx % n, ty), ((tx - tx0) * 256, (ty - ty0) * 256))
        ox, oy = round(left - tx0 * 256), round(top - ty0 * 256)
        img = mosaic.crop((ox, oy, ox + MAP_PX, oy + MAP_PX))
        return draw_pin(img)


def draw_pin(img: Image.Image) -> Image.Image:
    """Draw a map pin whose tip sits at the image centre (legible in grayscale)."""
    s = 4  # supersampling for smooth edges
    w, h = img.size
    layer = Image.new("RGBA", (w * s, h * s), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = w * s / 2, h * s / 2
    r = 9 * s
    hy = cy - 17 * s  # head centre

    def pin(radius, color):
        d.ellipse([cx - radius, hy - radius, cx + radius, hy + radius], fill=color)
        d.polygon([(cx - radius * 0.72, hy + radius * 0.62), (cx + radius * 0.72, hy + radius * 0.62),
                   (cx, cy + (radius - r) * 1.6)], fill=color)

    d.ellipse([cx - 7 * s, cy - 2.5 * s, cx + 7 * s, cy + 2.5 * s], fill=(0, 0, 0, 80))  # shadow
    pin(r + 2.2 * s, (255, 255, 255, 255))  # white halo keeps it visible on any background
    pin(r, (200, 30, 30, 255))
    d.ellipse([cx - 3.3 * s, hy - 3.3 * s, cx + 3.3 * s, hy + 3.3 * s], fill=(255, 255, 255, 255))
    layer = layer.resize((w, h), Image.LANCZOS)
    out = img.convert("RGBA")
    out.alpha_composite(layer)
    return out.convert("RGB")


_US_COUNTRY = {"us": "USA"}


def _format_nominatim(data: dict) -> str:
    """Build a concise, readable place string from a Nominatim result."""
    if not isinstance(data, dict) or data.get("error"):
        return ""
    a = data.get("address") or {}
    parts: list[str] = []
    name = (data.get("name") or "").strip()
    street = " ".join(x for x in (a.get("house_number"), a.get("road")) if x) if a.get("road") else ""
    if name and name not in (a.get("road"), a.get("house_number")):
        parts.append(name)
    if street:
        parts.append(street)
    locality = next((a[k] for k in ("city", "town", "village", "hamlet", "municipality", "suburb", "county") if a.get(k)), "")
    if locality and locality not in parts:
        parts.append(locality)
    cc = (a.get("country_code") or "").lower()
    if cc == "us":
        iso = a.get("ISO3166-2-lvl4", "")
        state = iso.split("-", 1)[1] if iso.startswith("US-") else a.get("state", "")
        region = " ".join(x for x in (state, a.get("postcode")) if x)
    else:
        region = a.get("state") or a.get("region") or ""
    if region and region not in parts:
        parts.append(region)
    country = _US_COUNTRY.get(cc) or a.get("country") or ""
    if country:
        parts.append(country)
    return ", ".join(parts) or (data.get("display_name") or "")
