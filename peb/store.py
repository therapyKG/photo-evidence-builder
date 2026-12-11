"""Project persistence: settings + ordered photo list in workspace/project.json."""
from __future__ import annotations

import copy
import datetime as dt
import json
import re
import threading
import uuid
from pathlib import Path

DEFAULT_SETTINGS = {
    "exhibit_title": "Photographic Evidence",
    "applicant_name": "",
    "a_number": "",
    "receipt_number": "",
    "per_page": 2,            # 2 or 3 photos per page
    "index_page": True,       # index of photographs at the start
    "show_file_info": True,   # print original file name + camera under each caption
    "target": "online",       # online (<= 12 MB per file) | paper (no size limit)
    "quality": "standard",    # high | standard | compact
    "map_provider": "osm",    # osm | google | none
    "google_api_key": "",
    "map_zoom": 15,
}

_TEXT_LIMITS = {"exhibit_title": 140, "applicant_name": 100, "a_number": 20, "receipt_number": 20,
                "google_api_key": 100}
_COORD_RE = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*[,;\s]\s*(-?\d{1,3}(?:\.\d+)?)\s*$")


def parse_coords(text: str):
    """Parse 'lat, lon' in decimal degrees (as copied from Google Maps). None if empty."""
    text = (text or "").strip()
    if not text:
        return None
    m = _COORD_RE.match(text)
    if not m:
        raise ValueError("Enter coordinates as decimal degrees, e.g. 47.62951, -122.36034")
    lat, lon = float(m.group(1)), float(m.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Coordinates are out of range.")
    return round(lat, 6), round(lon, 6)


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.photos_dir = self.root / "photos"
        self.thumbs_dir = self.root / "thumbs"
        self.cache_dir = self.root / "cache"
        self.output_dir = self.root / "output"
        for d in (self.photos_dir, self.thumbs_dir, self.cache_dir, self.output_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "project.json"
        self.lock = threading.RLock()
        data = {}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text("utf-8"))
            except Exception:
                backup = self.path.with_suffix(".corrupt.json")
                self.path.replace(backup)
        self.settings = {**DEFAULT_SETTINGS, **(data.get("settings") or {})}
        self.photos: list[dict] = data.get("photos") or []

    # ---------------------------------------------------------------- basics
    def save(self):
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"settings": self.settings, "photos": self.photos}, indent=1), "utf-8")
            tmp.replace(self.path)

    def snapshot(self) -> dict:
        with self.lock:
            return copy.deepcopy({"settings": self.settings, "photos": self.photos})

    def photo_path(self, p: dict) -> Path:
        return self.photos_dir / p["stored"]

    def thumb_path(self, p: dict) -> Path:
        return self.thumbs_dir / f"{p['id']}.jpg"

    def get(self, pid: str) -> dict:
        for p in self.photos:
            if p["id"] == pid:
                return p
        raise KeyError(pid)

    def find_sha(self, sha: str):
        return next((p for p in self.photos if p.get("sha1") == sha), None)

    # -------------------------------------------------------------- settings
    def update_settings(self, changes: dict) -> dict:
        with self.lock:
            s = self.settings
            for k, v in changes.items():
                if k in _TEXT_LIMITS:
                    s[k] = str(v or "").strip()[: _TEXT_LIMITS[k]]
                elif k == "per_page" and int(v) in (2, 3):
                    s[k] = int(v)
                elif k in ("index_page", "show_file_info"):
                    s[k] = bool(v)
                elif k == "target" and v in ("online", "paper"):
                    s[k] = v
                elif k == "quality" and v in ("high", "standard", "compact"):
                    s[k] = v
                elif k == "map_provider" and v in ("osm", "google", "none"):
                    s[k] = v
                elif k == "map_zoom":
                    s[k] = int(min(18, max(3, int(v))))
            self.save()
            return dict(s)

    # ---------------------------------------------------------------- photos
    def new_id(self) -> str:
        return uuid.uuid4().hex[:12]

    def add_photo(self, pid: str, filename: str, stored: str, sha: str, meta: dict) -> dict:
        ex = meta["exif"]
        taken = ex.get("datetime")
        p = {
            "id": pid,
            "filename": filename,
            "stored": stored,
            "sha1": sha,
            "width": meta["width"],
            "height": meta["height"],
            "camera": ex.get("camera") or "",
            "exif": {"datetime": taken, "offset": ex.get("offset"), "lat": ex.get("lat"), "lon": ex.get("lon")},
            "date": taken[:10] if taken else None,
            "time": taken[11:16] if taken else None,
            "date_source": "exif" if taken else None,
            "lat": ex.get("lat"),
            "lon": ex.get("lon"),
            "coord_source": "exif" if ex.get("lat") is not None else None,
            "place": "",
            "place_auto": True,
            "people": "",
            "description": "",
            "added": dt.datetime.now().isoformat(timespec="seconds"),
        }
        with self.lock:
            self.photos.append(p)
            self.save()
        return p

    @staticmethod
    def _date_source(p: dict):
        if not p.get("date"):
            return None
        ex = (p.get("exif") or {}).get("datetime")
        if ex and p["date"] == ex[:10] and (p.get("time") or "") == ex[11:16]:
            return "exif"
        return "stated"

    @staticmethod
    def _coord_source(p: dict):
        if p.get("lat") is None:
            return None
        ex = p.get("exif") or {}
        if ex.get("lat") is not None and abs(ex["lat"] - p["lat"]) < 1e-6 and abs(ex["lon"] - p["lon"]) < 1e-6:
            return "exif"
        return "stated"

    def update_photo(self, pid: str, changes: dict) -> dict:
        with self.lock:
            p = self.get(pid)
            if "description" in changes:
                p["description"] = str(changes["description"] or "")[:4000]
            if "people" in changes:
                p["people"] = str(changes["people"] or "")[:400]
            if "place" in changes:
                p["place"] = str(changes["place"] or "").strip()[:250]
                p["place_auto"] = not p["place"]  # cleared -> look it up again from the GPS
            if "date" in changes or "time" in changes:
                date = str(changes.get("date", p.get("date")) or "").strip()
                time = str(changes.get("time", p.get("time")) or "").strip()
                if date:
                    dt.date.fromisoformat(date)  # raises ValueError if malformed
                if time and not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", time[:5]):
                    raise ValueError("Time must be HH:MM")
                p["date"] = date or None
                p["time"] = time[:5] if (time and date) else None
                p["date_source"] = self._date_source(p)
            if "coords" in changes:
                c = parse_coords(changes["coords"])
                p["lat"], p["lon"] = c if c else (None, None)
                p["coord_source"] = self._coord_source(p)
                if p.get("place_auto"):
                    p["place"] = ""  # will be re-geocoded for the new position
            reset = changes.get("reset")
            if reset == "date":
                ex = (p.get("exif") or {}).get("datetime")
                p["date"], p["time"] = (ex[:10], ex[11:16]) if ex else (None, None)
                p["date_source"] = self._date_source(p)
            elif reset == "coords":
                ex = p.get("exif") or {}
                p["lat"], p["lon"] = ex.get("lat"), ex.get("lon")
                p["coord_source"] = self._coord_source(p)
                p["place"], p["place_auto"] = "", True
            self.save()
            return copy.deepcopy(p)

    def set_place(self, pid: str, place: str):
        with self.lock:
            p = self.get(pid)
            if p.get("place_auto", True) or not p.get("place"):
                p["place"], p["place_auto"] = place, True
                self.save()
            return copy.deepcopy(p)

    def remove_photo(self, pid: str) -> dict:
        with self.lock:
            p = self.get(pid)
            self.photos.remove(p)
            self.save()
        for f in [self.photo_path(p), self.thumb_path(p), *self.cache_dir.glob(f"prep/{pid}_*")]:
            try:
                f.unlink()
            except OSError:
                pass
        return p

    def reorder(self, ids: list[str]):
        with self.lock:
            by_id = {p["id"]: p for p in self.photos}
            ordered = [by_id[i] for i in ids if i in by_id]
            ordered += [p for p in self.photos if p["id"] not in set(ids)]
            self.photos = ordered
            self.save()

    def sort_by_date(self):
        with self.lock:
            self.photos.sort(key=lambda p: (p.get("date") is None, p.get("date") or "",
                                            p.get("time") or "", p.get("filename", "").lower()))
            self.save()
