#!/usr/bin/env python3
"""Download the Geldard RWS set and build original and Arcana-named JPEG95 archives."""
from __future__ import annotations

import json
import re
import shutil
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from html.parser import HTMLParser
import time
import zipfile
from pathlib import Path
from urllib.parse import unquote, quote, urlsplit, urlunsplit, parse_qsl, urlencode

import requests
from PIL import Image, ImageOps

API = "https://commons.wikimedia.org/w/api.php"
CATEGORY = "Category:Rider-Waite-Smith tarot deck (Geldard)"
EXPECTED_COUNT = 78
ROOT = Path("work")
ORIGINALS = ROOT / "original"
JPEGS = ROOT / "jpg95"
DIST = Path("dist")

session = requests.Session()
session.headers.update({
    "User-Agent": "91780-tt-Geldard-Archive/1.2 (https://github.com/91780/tt; contact: https://github.com/91780/tt/issues) requests"
})

MAJOR_NAMES = {
    "fool": "major_00_fool",
    "magician": "major_01_magician",
    "high priestess": "major_02_high_priestess",
    "priestess": "major_02_high_priestess",
    "empress": "major_03_empress",
    "emperor": "major_04_emperor",
    "hierophant": "major_05_hierophant",
    "pope": "major_05_hierophant",
    "lovers": "major_06_lovers",
    "lover": "major_06_lovers",
    "chariot": "major_07_chariot",
    "strength": "major_08_strength",
    "hermit": "major_09_hermit",
    "wheel of fortune": "major_10_wheel",
    "wheel": "major_10_wheel",
    "justice": "major_11_justice",
    "hanged man": "major_12_hanged_man",
    "death": "major_13_death",
    "temperance": "major_14_temperance",
    "devil": "major_15_devil",
    "tower": "major_16_tower",
    "star": "major_17_star",
    "moon": "major_18_moon",
    "sun": "major_19_sun",
    "judgement": "major_20_judgement",
    "judgment": "major_20_judgement",
    "world": "major_21_world",
}

SUITS = {"cups": "cups", "wands": "wands", "swords": "swords", "pentacles": "pentacles"}
RANKS = {
    # Commons labels the Pentacles and Swords aces as "One"; Arcana names both as ace.
    "ace": ("01_ace", "ace"), "one": ("01_ace", "ace"),
    "two": ("02", "02"), "three": ("03", "03"), "four": ("04", "04"),
    "five": ("05", "05"), "six": ("06", "06"), "seven": ("07", "07"),
    "eight": ("08", "08"), "nine": ("09", "09"), "ten": ("10", "10"),
    "page": ("page", "page"), "knave": ("page", "page"),
    "knight": ("knight", "knight"), "queen": ("queen", "queen"), "king": ("king", "king"),
}


def log(message):
    print(message, flush=True)


def request_with_retry(url, *, params=None, timeout=(15, 90), attempts=5):
    """Bounded retries for transient HTTP/network failures; never silently wait forever."""
    last_error = None
    for attempt in range(attempts):
        try:
            response = session.get(url, params=params, timeout=timeout)
            if response.status_code == 429 or response.status_code in (500, 502, 503, 504):
                retry_after = response.headers.get("Retry-After")
                try:
                    if retry_after:
                        try:
                            delay = float(retry_after)
                        except ValueError:
                            retry_at = parsedate_to_datetime(retry_after)
                            if retry_at.tzinfo is None:
                                retry_at = retry_at.replace(tzinfo=timezone.utc)
                            delay = max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
                    else:
                        delay = min(60, 5 * (2 ** attempt))
                except (TypeError, ValueError, OverflowError):
                    delay = min(60, 5 * (2 ** attempt))
                response.close()
                if attempt == attempts - 1:
                    raise RuntimeError(f"HTTP {response.status_code} after {attempts} attempts; server requested Retry-After={delay:.0f}s: {url}")
                log(f"  transient HTTP {response.status_code}; honoring Retry-After/backoff and retrying {attempt + 1}/{attempts} in {delay:.1f}s")
                time.sleep(max(delay, 5.0))
                continue
            response.raise_for_status()
            return response
        except (requests.ConnectionError, requests.Timeout) as error:
            last_error = error
            if attempt == attempts - 1:
                raise
            delay = min(30, 2 ** attempt)
            log(f"  network error ({type(error).__name__}); retry {attempt + 1}/{attempts} in {delay}s")
            time.sleep(delay)
    if last_error:
        raise last_error
    raise RuntimeError(f"Request failed after {attempts} attempts: {url}")


def clean_download_url(url):
    parts = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parts.query) if not key.lower().startswith("utm_")]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


class CategoryHTMLParser(HTMLParser):
    """Independent HTML fallback for discovering File: links on the Commons category page."""
    def __init__(self):
        super().__init__()
        self.titles = set()

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = dict(attrs).get("href", "")
        match = re.match(r"^/wiki/(File:.+)$", href)
        if match:
            self.titles.add(unquote(match.group(1).replace("_", " ")))


def get_category_files_from_html():
    page_url = "https://commons.wikimedia.org/wiki/" + quote(CATEGORY.replace(" ", "_"), safe=":")
    log("  fallback source: Commons category HTML page")
    response = request_with_retry(page_url, timeout=(15, 60), attempts=3)
    parser = CategoryHTMLParser()
    parser.feed(response.text)
    response.close()
    titles = sorted(parser.titles, key=str.casefold)
    if len(titles) != EXPECTED_COUNT:
        raise RuntimeError(f"HTML fallback found {len(titles)} File: links; expected {EXPECTED_COUNT}")
    return [{
        "title": title,
        "url": "https://commons.wikimedia.org/wiki/Special:Redirect/file/" + quote(title.split(":", 1)[1].replace(" ", "_")),
        "mime": "image/unknown",
        "metadata": {},
    } for title in titles]


def get_category_files():
    params = {
        "action": "query", "generator": "categorymembers",
        "gcmtitle": CATEGORY, "gcmtype": "file", "gcmlimit": "max",
        "prop": "imageinfo", "iiprop": "url|mime|extmetadata", "format": "json",
    }
    files = []
    try:
        log("[1/6] Discovering category files via MediaWiki API...")
        while True:
            response = request_with_retry(API, params=params, timeout=(15, 60), attempts=5)
            payload = response.json()
            response.close()
            for page in payload.get("query", {}).get("pages", {}).values():
                infos = page.get("imageinfo") or []
                if not infos:
                    continue
                info = infos[0]
                if not info.get("mime", "").startswith("image/"):
                    continue
                files.append({
                    "title": page["title"], "url": clean_download_url(info["url"]),
                    "mime": info.get("mime", ""), "metadata": info.get("extmetadata", {}),
                })
            continuation = payload.get("continue")
            if not continuation:
                break
            params.update(continuation)
        files.sort(key=lambda item: item["title"].casefold())
        if len(files) != EXPECTED_COUNT:
            raise RuntimeError(f"API returned {len(files)} image files; expected {EXPECTED_COUNT}")
        log(f"  API discovery succeeded: {len(files)} image files")
        return files
    except Exception as api_error:
        log(f"  API discovery failed: {type(api_error).__name__}: {api_error}")
        log("  Switching to independent HTML category-page discovery...")
        files = get_category_files_from_html()
        log(f"  HTML discovery succeeded: {len(files)} image files (license metadata unavailable in fallback mode)")
        return files


def meta_value(metadata, key):
    value = metadata.get(key, {})
    return value.get("value", "") if isinstance(value, dict) else ""


def source_filename(title):
    name = title.split(":", 1)[-1]
    name = unquote(name).replace("/", "_").replace("\\", "_")
    if not name:
        raise RuntimeError(f"Invalid Commons filename: {title}")
    return name


def arcana_stem(filename):
    """Translate Commons card titles to Arcana's CardFileNames/imageRef convention."""
    title = Path(filename).stem
    # Commons appends this deck attribution to the original card title.
    title = title.split(" (", 1)[0].strip()
    title = title.removeprefix("The ").strip()
    normalized = " ".join(title.lower().replace("_", " ").replace("-", " ").split())

    if normalized in MAJOR_NAMES:
        return MAJOR_NAMES[normalized]

    words = normalized.split()
    if len(words) >= 3 and words[0] in RANKS and words[-1] in SUITS and words[-2] == "of":
        rank_key = words[0]
        suit = SUITS[words[-1]]
        suffix = RANKS[rank_key][0]
        return f"{suit}_{suffix}"

    raise RuntimeError(f"Cannot map Commons filename to an Arcana card: {filename}")


def download_image(url, destination):
    temp_path = destination.with_suffix(destination.suffix + ".part")
    try:
        candidates = [url]
        if "/Special:Redirect/file/" not in url:
            title = destination.name
            candidates.append("https://commons.wikimedia.org/wiki/Special:Redirect/file/" + quote(title))
        last_error = None
        for method_index, candidate in enumerate(candidates, 1):
            try:
                log(f"    download method {method_index}/{len(candidates)}: {urlsplit(candidate).netloc}{urlsplit(candidate).path[-70:]}")
                response = request_with_retry(candidate, timeout=(15, 90), attempts=2)
                with temp_path.open("wb") as output:
                    for chunk in response.iter_content(chunk_size=256 * 1024):
                        if chunk:
                            output.write(chunk)
                response.close()
                if not temp_path.is_file() or temp_path.stat().st_size == 0:
                    raise RuntimeError(f"Empty download: {candidate}")
                with Image.open(temp_path) as check:
                    check.verify()
                temp_path.replace(destination)
                return
            except Exception as error:
                last_error = error
                temp_path.unlink(missing_ok=True)
                log(f"    method {method_index} failed: {type(error).__name__}: {error}")
                # A 429 is an egress/client rate limit, not a bad URL. Trying another
                # Commons redirect immediately would hit the same limit again.
                if "HTTP 429" in str(error) or "Retry-After=" in str(error):
                    raise RuntimeError(f"Commons rate limit reached; stopping without hammering alternate URLs: {error}") from error
        raise RuntimeError(f"All download methods failed for {destination.name}: {last_error}")
    finally:
        temp_path.unlink(missing_ok=True)


def main():
    started = time.monotonic()
    log("=== Geldard archive build started ===")
    log("[0/6] Cleaning old work/dist directories...")
    # A clean build prevents stale files from a previous/retried run entering the ZIPs.
    for folder in (ROOT, DIST):
        shutil.rmtree(folder, ignore_errors=True)
    for folder in (ORIGINALS, JPEGS, DIST):
        folder.mkdir(parents=True, exist_ok=True)

    log("[1/6] Preparing output directories complete.")
    files = get_category_files()
    log("[2/6] Preflighting all 78 filenames and Arcana mappings before downloading...")
    records = []
    original_names = set()
    arcana_names = set()

    planned = []
    for item in files:
        filename = source_filename(item["title"])
        stem = arcana_stem(filename)
        planned.append((item, filename, stem))
    stems = [stem.casefold() for _, _, stem in planned]
    if len(set(stems)) != EXPECTED_COUNT:
        raise RuntimeError("Preflight failed: duplicate Arcana filename mapping")
    log(f"  preflight passed: {len(planned)} unique card filenames")
    log("[3/6] Downloading originals and converting JPEG95...")
    for index, (item, filename, stem) in enumerate(planned, 1):
        log(f"  [{index:02d}/{len(files)}] START {item['title']}")
        original_key = filename.casefold()
        if original_key in original_names:
            raise RuntimeError(f"Duplicate original filename: {filename}")
        original_names.add(original_key)

        jpg_name = stem + ".jpg"
        if stem.casefold() in arcana_names:
            raise RuntimeError(f"Two Commons files map to the same Arcana card filename: {jpg_name}")
        arcana_names.add(stem.casefold())

        original_path = ORIGINALS / filename
        file_started = time.monotonic()
        download_image(item["url"], original_path)
        log(f"    verified original: {original_path.stat().st_size:,} bytes ({time.monotonic() - file_started:.1f}s)")
        log("    converting to JPEG quality=95, subsampling=0...")
        # Convert from the downloaded original exactly once; keep original bytes untouched.
        with Image.open(original_path) as source:
            source.load()
            image = ImageOps.exif_transpose(source)
            if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                rgba = image.convert("RGBA")
                background = Image.new("RGB", rgba.size, "white")
                background.paste(rgba, mask=rgba.getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")
            image.save(
                JPEGS / jpg_name,
                format="JPEG",
                quality=95,
                subsampling=0,
                optimize=True,
                progressive=True,
            )

        metadata = item["metadata"]
        records.append({
            "commons_title": item["title"],
            "source_file_url": item["url"],
            "file_page": "https://commons.wikimedia.org/wiki/" + item["title"].replace(" ", "_"),
            "mime": item["mime"],
            "license_short_name": meta_value(metadata, "LicenseShortName"),
            "license_url": meta_value(metadata, "LicenseUrl"),
            "artist": meta_value(metadata, "Artist"),
            "credit": meta_value(metadata, "Credit"),
            "attribution_required": meta_value(metadata, "AttributionRequired"),
            "original_filename": filename,
            "arcana_filename": jpg_name,
        })
        jpg_path = JPEGS / jpg_name
        log(f"    DONE {filename} -> {jpg_name} | {jpg_path.stat().st_size:,} bytes | {time.monotonic() - file_started:.1f}s")
        if index < len(files):
            log("    polite sequential-download pause: 10 seconds")
            time.sleep(10.0)

    if len(arcana_names) != EXPECTED_COUNT:
        raise RuntimeError(f"Arcana filename mapping produced {len(arcana_names)} unique cards, expected {EXPECTED_COUNT}")

    log("[4/6] Writing manifest and attribution metadata...")
    manifest = {
        "source_category": "https://commons.wikimedia.org/wiki/" + CATEGORY.replace(" ", "_"),
        "image_count": len(records),
        "jpeg_settings": {
            "format": "JPEG", "quality": 95, "subsampling": 0,
            "optimize": True, "progressive": True,
        },
        "arcana_naming": "Arcana CardFileNames/imageRef stems; JPEG extension",
        "images": records,
    }
    (DIST / "Geldard-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    attribution_lines = [
        "Geldard Rider-Waite-Smith tarot image archive",
        f"Source category: https://commons.wikimedia.org/wiki/{CATEGORY.replace(' ', '_')}",
        f"Images: {len(records)}",
        "",
        "Per-file source and license metadata (as exposed by Wikimedia Commons at build time):",
        "",
    ]
    for record in records:
        attribution_lines.extend([
            record["commons_title"],
            f"  File page: {record['file_page']}",
            f"  Artist: {record['artist'] or 'Not stated in API metadata'}",
            f"  License: {record['license_short_name'] or 'Check file page'}",
            f"  License URL: {record['license_url'] or 'Check file page'}",
            "",
        ])
    attribution = "\n".join(attribution_lines).encode("utf-8")

    def make_zip(folder: Path, archive: Path):
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for path in sorted(folder.iterdir()):
                if path.is_file():
                    zf.write(path, arcname=path.name)
            zf.writestr("ATTRIBUTION.txt", attribution)

    log("[5/6] Building ZIP archives...")
    make_zip(ORIGINALS, DIST / "Geldard-original.zip")
    log(f"  original ZIP: {(DIST / 'Geldard-original.zip').stat().st_size:,} bytes")
    make_zip(JPEGS, DIST / "Geldard-jpg95.zip")
    log(f"  JPEG95 ZIP: {(DIST / 'Geldard-jpg95.zip').stat().st_size:,} bytes")

    original_count = sum(1 for path in ORIGINALS.iterdir() if path.is_file())
    jpeg_count = sum(1 for path in JPEGS.iterdir() if path.is_file())
    if original_count != EXPECTED_COUNT or jpeg_count != EXPECTED_COUNT:
        raise RuntimeError(f"Archive count check failed: original={original_count}, jpg95={jpeg_count}")

    log("[6/6] Final validation passed.")
    log(f"Completed: {original_count} original files and {jpeg_count} Arcana-named JPEG95 files in {time.monotonic() - started:.1f}s.")


if __name__ == "__main__":
    main()
