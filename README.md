# Photo Evidence Builder

A small app that runs on your own computer and turns your photos into a clean,
USCIS-ready **photographic evidence PDF**, for example to support a marriage-based
Form I-485 / I-130.

For every photo the PDF shows:

* the photo (correctly rotated, color-corrected, compressed for a small file size)
* **date and time taken**, read from the photo's own metadata (EXIF)
* **location**: a place name/address (with "From photo GPS data" when it comes
  from the photo itself) and a **small map thumbnail** (clickable in the PDF)
* **who is pictured** and **your description**
* the original file name and camera, so an officer can trace the original

Works on **macOS, Windows and Linux**. Your photos never leave your computer.

See [`docs/sample-output.pdf`](docs/sample-output.pdf) for an example made from synthetic test images.

---

## Quick start

You need **Python 3.9 or newer** ([python.org/downloads](https://www.python.org/downloads/);
on Windows tick *"Add python.exe to PATH"* during setup).

| System  | Start the app |
|---------|---------------|
| macOS   | Double-click **`start.command`**. If macOS blocks it, right-click → *Open*, or run `bash start.command` in Terminal. |
| Windows | Double-click **`start.bat`** |
| Linux   | Run `./start.sh` in a terminal |

The first start takes about a minute (it installs its components into a private
`.venv` folder). Your browser then opens **http://127.0.0.1:8485**. Keep the
terminal window open while you work; close it (or press Ctrl+C) to quit.

Manual alternative: `pip install -r requirements.txt` then `python app.py`.

---

## How to use it

1. **Case details** (left panel): your full name, A-Number, optional receipt
   number, and an exhibit title such as
   *"Exhibit F – Photographs of Petitioner and Beneficiary Together"*.
2. **Add photos**: drag them onto the window or click **+ Add photos**.
   JPG, HEIC (iPhone), PNG, TIFF and WebP are supported. Geotagged photos get
   a place name and map automatically.
3. For each photo:
   * Check the **date**. If the file has no date (screenshots, photos sent over
     WhatsApp and similar), enter it yourself.
   * Check the **location**. With no GPS, type a place and click **Find on map**,
     or paste coordinates (`47.62951, -122.36034`, as copied from Google Maps).
   * Fill in **People pictured** and a **Description**. A note under each
     description tells you whether it fits on the page.
4. Click **Sort by date** for chronological order, or use ↑ ↓ to reorder.
5. Choose **Online** or **Paper** filing, then **Generate PDF**.

Everything autosaves. Close the app and come back later, and your work is still there.

### Layout options

* **2 per page**: larger photos (default). **3 per page**: more compact.
* **Index page**: a first page listing every photo with its date, place,
  description and page number.
* **Image quality**: *Standard (220 dpi)* is recommended. It looks the same as
  *High* when printed or on screen and makes much smaller files.

---

## How the PDF follows USCIS requirements

| USCIS guidance | What the app does |
|---|---|
| Supporting documents must be **single-sided, 8½ × 11 in letter-size pages** | Every page is US Letter, portrait, single-sided content, 0.5 in margins |
| *"Provide your name at the top of the page"* for photos | Your name (and A-Number / receipt no.) is printed at the top of **every** page |
| You may number pages, e.g. *"page 1 of 11"* | Every page shows **"Page X of Y"** |
| Paper filings may be **scanned in black-and-white or grayscale**, so copies must be legible | Black text, high-contrast rules, a map pin with a white halo; nothing depends on color |
| Documents must be **in English** or come with a certified translation | You write the descriptions; the app warns about characters it cannot print, e.g. non-Latin script |
| Don't send photo albums, small photos or originals | Photos are printed on standard pages; your original files stay with you |
| Online filing: **PDF/JPG, each file ≤ 12 MB, not encrypted or password-protected** | Standard unencrypted PDF. In *Online* mode quality is lowered automatically **only if needed** to stay under 12 MB. If even the smallest setting is too big, the PDF is split into "Part 1 of N" files |

Sources: USCIS [Tips for Filing Forms by Mail](https://www.uscis.gov/forms/filing-guidance/tips-for-filing-forms-by-mail),
[Tips for Filing Forms Online](https://www.uscis.gov/file-online/tips-for-filing-forms-online),
USCIS [paper filing recommendations bulletin](https://content.govdelivery.com/accounts/USDHSCIS/bulletins/33846e6).
Requirements change, so check the current form instructions before you file.

**Printing for a paper filing:** print at *Actual size / 100%*, single-sided, on
plain white letter paper. Don't staple, bind, or hole-punch.

---

## Maps and privacy

Choose a map provider in **Maps & places**:

* **OpenStreetMap** (default): free, no account needed. Map data
  © OpenStreetMap contributors. Meant for light personal use.
* **Google Maps**: uses your own Google Maps Platform API key. Enable
  *Maps Static API* and *Geocoding API* for the key. The key is stored only in
  `workspace/project.json` on your computer.
* **Off**: nothing is sent anywhere. Type place names yourself.

Only **coordinates** and place names you look up are sent to the provider,
**never your photos**. Results are cached, so each place is looked up once.
The app only accepts connections from your own computer (127.0.0.1).

---

## Where your files are

Everything lives in the `workspace` folder next to the app:

```
workspace/
  project.json   your settings, descriptions and photo order
  photos/        copies of the photos you added
  output/        the generated PDFs  (button "Show in folder")
  thumbs/, cache/  previews and map tiles (safe to delete)
```

To start a new, separate project, run `python app.py --data /path/to/another/folder`.
Delete the `workspace` folder when your case is done if you no longer need it.

## Troubleshooting

* **HEIC photos are rejected**: `pillow-heif` didn't install. Run
  `.venv/bin/python -m pip install pillow-heif` (Windows: `.venv\Scripts\python -m pip install pillow-heif`),
  or export the photos as JPG.
* **"Map unavailable"**: no internet, or a Google key without the right APIs
  enabled. The PDF is still made, just without that map.
* **Port already in use**: the app picks the next free port automatically and
  prints the address in the terminal.
* **Description "cut off" warning**: shorten it, or switch to 2 photos per page.
