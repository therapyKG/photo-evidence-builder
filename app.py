#!/usr/bin/env python3
"""Photo Evidence Builder - local app that turns photos + descriptions into a
USCIS-ready photographic evidence PDF (e.g. for Form I-485 / I-130).

Run:  python app.py            (opens http://127.0.0.1:8485 in your browser)
      python app.py --no-browser --port 9000 --data /path/to/workspace

Everything stays on this computer. Only GPS coordinates / typed place names are
sent to the map provider you choose (OpenStreetMap or Google), or nothing at all
when maps are turned off.
"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

from peb import imaging
from peb.geo import Geo, GeoError
from peb.pdf import Generator, check_fit
from peb.store import Store

APP_DIR = Path(__file__).resolve().parent
app = Flask(__name__, static_folder=str(APP_DIR / "static"), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 250 * 1024 * 1024  # per upload request (one photo)

store: Store
geo: Geo
generator: Generator
_gen_lock = threading.Lock()


# ------------------------------------------------------------------ security
@app.before_request
def _local_only():
    # Only answer requests addressed to this machine (blocks DNS-rebinding), and
    # require a custom header on writes so other websites cannot post to the app.
    host = (request.host or "").rsplit(":", 1)[0].strip("[]")
    if host not in ("127.0.0.1", "localhost", "::1"):
        abort(403)
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("X-PEB") != "1":
        abort(403)


@app.after_request
def _headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    if request.path.startswith("/api/") and resp.mimetype == "application/json":
        resp.headers["Cache-Control"] = "no-store"
    return resp


def _err(msg: str, code: int = 400):
    return jsonify({"error": msg}), code


def _maps_on() -> bool:
    s = store.settings
    return s["map_provider"] != "none" and not (s["map_provider"] == "google" and not s["google_api_key"])


# -------------------------------------------------------------------- pages
@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/project")
def project():
    snap = store.snapshot()
    snap["heif_supported"] = imaging.HEIF_SUPPORTED
    snap["output_dir"] = str(store.output_dir)
    return jsonify(snap)


@app.put("/api/settings")
def settings():
    try:
        return jsonify(store.update_settings(request.get_json(force=True) or {}))
    except (TypeError, ValueError) as e:
        return _err(str(e))


# ------------------------------------------------------------------- photos
@app.post("/api/photos")
def upload():
    f = request.files.get("file")
    if not f or not f.filename:
        return _err("No file received.")
    name = Path(f.filename).name
    ext = Path(name).suffix.lower()
    if ext not in imaging.ALLOWED_EXTENSIONS:
        return _err(f"{name}: unsupported file type. Use JPG, HEIC, PNG, TIFF or WebP.")
    if ext in (".heic", ".heif") and not imaging.HEIF_SUPPORTED:
        return _err(f"{name}: HEIC support is not installed (pip install pillow-heif).")
    pid = store.new_id()
    dest = store.photos_dir / f"{pid}{ext}"
    f.save(dest)
    sha = imaging.file_sha1(dest)
    dup = store.find_sha(sha)
    if dup:
        dest.unlink(missing_ok=True)
        return _err(f"{name} is already in the list (as {dup['filename']}).", 409)
    try:
        meta = imaging.ingest(dest, store.thumbs_dir / f"{pid}.jpg")
    except Exception as e:
        dest.unlink(missing_ok=True)
        return _err(f"{name}: could not read this image ({e}).")
    return jsonify(store.add_photo(pid, name, dest.name, sha, meta))


@app.patch("/api/photos/<pid>")
def update_photo(pid):
    try:
        return jsonify(store.update_photo(pid, request.get_json(force=True) or {}))
    except KeyError:
        return _err("Photo not found.", 404)
    except ValueError as e:
        return _err(str(e))


@app.delete("/api/photos/<pid>")
def delete_photo(pid):
    try:
        store.remove_photo(pid)
    except KeyError:
        return _err("Photo not found.", 404)
    return jsonify({"ok": True})


@app.post("/api/order")
def order():
    store.reorder(list((request.get_json(force=True) or {}).get("order") or []))
    return jsonify({"ok": True})


@app.post("/api/sort")
def sort():
    store.sort_by_date()
    return jsonify({"order": [p["id"] for p in store.photos]})


@app.get("/api/thumb/<pid>")
def thumb(pid):
    try:
        p = store.get(pid)
    except KeyError:
        abort(404)
    return send_file(store.thumb_path(p), mimetype="image/jpeg", max_age=86400)


# ----------------------------------------------------------- places & maps
@app.post("/api/photos/<pid>/geocode")
def geocode_photo(pid):
    try:
        p = store.get(pid)
    except KeyError:
        return _err("Photo not found.", 404)
    s = store.settings
    if p.get("lat") is None or p.get("place") or not _maps_on():
        return jsonify(p)
    try:
        place = geo.reverse(p["lat"], p["lon"], s["map_provider"], s["google_api_key"])
    except GeoError as e:
        return _err(str(e), 502)
    return jsonify(store.set_place(pid, place))


@app.get("/api/geocode/search")
def geocode_search():
    s = store.settings
    if not _maps_on():
        return _err("Place lookup is off. Choose a map provider in Settings, or type coordinates.")
    try:
        return jsonify(geo.search(request.args.get("q", "")[:200], s["map_provider"], s["google_api_key"]))
    except GeoError as e:
        return _err(str(e), 502)


@app.get("/api/map")
def map_image():
    s = store.settings
    try:
        lat, lon = float(request.args["lat"]), float(request.args["lon"])
    except (KeyError, ValueError):
        return _err("lat/lon required")
    if not _maps_on():
        return _err("Maps are off.", 404)
    try:
        path = geo.map_image(lat, lon, s["map_provider"], s["map_zoom"], s["google_api_key"])
    except GeoError as e:
        return _err(str(e), 502)
    return send_file(path, mimetype="image/png", max_age=86400)


# ---------------------------------------------------------------- the PDF
@app.get("/api/fit")
def fit():
    snap = store.snapshot()
    return jsonify(check_fit(snap["settings"], snap["photos"], _maps_on()))


@app.post("/api/generate")
def generate():
    if not _gen_lock.acquire(blocking=False):
        return _err("A PDF is already being generated.", 409)
    try:
        snap = store.snapshot()
        s = dict(snap["settings"])
        if not _maps_on():
            s["map_provider"] = "none"
        result = generator.generate(s, snap["photos"], store.output_dir)
        for f in result["files"]:
            f["url"] = f"/output/{f['name']}"
        return jsonify(result)
    except ValueError as e:
        return _err(str(e))
    except Exception as e:  # surface unexpected errors to the UI instead of a blank 500
        logging.exception("PDF generation failed")
        return _err(f"PDF generation failed: {e}", 500)
    finally:
        _gen_lock.release()


@app.get("/output/<path:name>")
def output(name):
    return send_from_directory(store.output_dir, name, mimetype="application/pdf", max_age=0)


@app.post("/api/reveal")
def reveal():
    path = str(store.output_dir)
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", path])
        elif os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception as e:
        return _err(f"Could not open the folder: {e}")
    return jsonify({"ok": True, "path": path})


# -------------------------------------------------------------------- main
def _free_port(preferred: int) -> int:
    for port in [preferred] + list(range(preferred + 1, preferred + 50)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit("No free port found.")


def main():
    global store, geo, generator
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8485)
    ap.add_argument("--data", default=os.environ.get("PEB_DATA_DIR", str(APP_DIR / "workspace")),
                    help="folder for your photos, project file and PDFs (default: ./workspace)")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    store = Store(Path(args.data).expanduser().resolve())
    geo = Geo(store.cache_dir)
    generator = Generator(store, geo)
    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}/"
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    print("\n  Photo Evidence Builder is running.")
    print(f"  Open {url} in your browser (this window must stay open).")
    print(f"  Your files are kept in: {store.root}")
    print("  Press Ctrl+C to quit.\n")
    if not imaging.HEIF_SUPPORTED:
        print("  Note: HEIC/HEIF (iPhone) photos are not supported until pillow-heif is installed.\n")
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)


if __name__ == "__main__":
    main()
