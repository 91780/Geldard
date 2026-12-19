#!/usr/bin/env python3
"""Download the complete Geldard RWS set and build original/JPEG95 archives."""
from __future__ import annotations

import json
import os
import time
import zipfile
from pathlib import Path
from urllib.parse import unquote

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
    "User-Agent": "91780-tt-Geldard-Archive/1.0 (GitHub Actions; Wikimedia Commons category downloader)"
})


def get_category_files():
    params = {
        "action": "query",
        "generator": "categorymembers",
        "gcmtitle": CATEGORY,
        "gcmtype": "file",
        "gcmlimit": "max",
        "prop": "imageinfo",
        "iiprop": "url|mime|extmetadata",
        "iiurlwidth": "0",
        "format": "json",
    }
    files = []
    while True:
        response = session.get(API, params=params, timeout=60)
        response.raise_for_status()
        payload = response.json()
        for page in payload.get("query", {}).get("pages", {}).values():
            infos = page.get("imageinfo") or []
            if not infos:
                continue
            info = infos[0]
            if not info.get("mime", "").startswith("image/"):
                continue
            files.append({
                "title": page["title"],
                "url": info["url"],
                "mime": info.get("mime", ""),
                "metadata": info.get("extmetadata", {}),
            })
        continuation = payload.get("continue")
        if not continuation:
            break
        params.update(continuation)

    files.sort(key=lambda item: item["title"].casefold())
    if len(files) != EXPECTED_COUNT:
        raise RuntimeError(
            f"Expected exactly {EXPECTED_COUNT} image files in {CATEGORY}, found {len(files)}. "
            "Refusing to publish an incomplete or unexpectedly changed set."
        )
    return files


def meta_value(metadata, key):
    value = metadata.get(key, {})
    return value.get("value", "") if isinstance(value, dict) else ""


def safe_filename(title):
    name = title.split(":", 1)[-1]
    name = unquote(name).replace("/", "_").replace("\\", "_")
    if not name:
        raise RuntimeError(f"Invalid Commons filename: {title}")
    return name


def main():
    for folder in (ORIGINALS, JPEGS, DIST):
        folder.mkdir(parents=True, exist_ok=True)

    files = get_category_files()
    records = []
    seen = set()

    for index, item in enumerate(files, 1):
        filename = safe_filename(item["title"])
        if filename.casefold() in seen:
            raise RuntimeError(f"Filename collision: {filename}")
        seen.add(filename.casefold())

        original_path = ORIGINALS / filename
        response = session.get(item["url"], timeout=120)
        response.raise_for_status()
        original_path.write_bytes(response.content)

        # Decode the downloaded original before accepting it into either archive.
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

            jpg_name = Path(filename).stem + ".jpg"
            jpg_path = JPEGS / jpg_name
            image.save(
                jpg_path,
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
            "jpeg_filename": jpg_name,
        })
        print(f"[{index}/{len(files)}] downloaded and converted: {filename}")
        time.sleep(0.15)

    manifest = {
        "source_category": "https://commons.wikimedia.org/wiki/" + CATEGORY.replace(" ", "_"),
        "image_count": len(records),
        "jpeg_settings": {
            "format": "JPEG",
            "quality": 95,
            "subsampling": 0,
            "optimize": True,
            "progressive": True,
        },
        "images": records,
    }
    manifest_path = DIST / "Geldard-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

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

    make_zip(ORIGINALS, DIST / "Geldard-original.zip")
    make_zip(JPEGS, DIST / "Geldard-jpg95.zip")

    original_count = sum(1 for p in ORIGINALS.iterdir() if p.is_file())
    jpeg_count = sum(1 for p in JPEGS.iterdir() if p.is_file())
    if original_count != EXPECTED_COUNT or jpeg_count != EXPECTED_COUNT:
        raise RuntimeError(f"Archive count check failed: original={original_count}, jpg95={jpeg_count}")

    print(f"Completed: {original_count} original files and {jpeg_count} JPEG95 files.")


if __name__ == "__main__":
    main()
