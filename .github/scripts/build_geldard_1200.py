#!/usr/bin/env python3
"""Build an Arcana-named 1200px-short-edge JPEG95 archive from the Geldard release."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from PIL import Image, ImageOps

SOURCE_ZIP = Path("Geldard-original.zip")
MANIFEST_FILE = Path("Geldard-manifest.json")
OUTPUT_DIR = Path("dist/geldard-jpg95-1200")
OUTPUT_ZIP = Path("dist/Geldard-jpg95-1200.zip")
EXPECTED_COUNT = 78
TARGET_SHORT_EDGE = 1200


def main() -> None:
    if not SOURCE_ZIP.is_file() or not MANIFEST_FILE.is_file():
        raise SystemExit("The original ZIP and manifest must both be downloaded from the same release.")

    manifest = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
    records = manifest.get("images", [])
    if len(records) != EXPECTED_COUNT:
        raise SystemExit(f"Manifest contains {len(records)} image records; expected {EXPECTED_COUNT}.")

    mapping: dict[str, str] = {}
    for record in records:
        original = record.get("original_filename")
        target = record.get("arcana_filename")
        if not original or not target or Path(target).name != target:
            raise SystemExit(f"Invalid filename mapping in manifest: {record!r}")
        if original in mapping or target in mapping.values():
            raise SystemExit(f"Duplicate filename mapping: {original!r} -> {target!r}")
        mapping[original] = target

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_ZIP.parent.mkdir(parents=True, exist_ok=True)
    written: set[str] = set()

    with zipfile.ZipFile(SOURCE_ZIP) as source_zip:
        available = {Path(name).name: name for name in source_zip.namelist() if not name.endswith("/")}
        missing = sorted(set(mapping) - set(available))
        if missing:
            raise SystemExit(f"Original ZIP is missing {len(missing)} manifest files: {missing[:5]}")

        for original_name, target_name in sorted(mapping.items()):
            member = available[original_name]
            with source_zip.open(member) as stream:
                with Image.open(stream) as source:
                    source.load()
                    image = ImageOps.exif_transpose(source)
                    width, height = image.size
                    short_edge = min(width, height)
                    if short_edge <= 0:
                        raise SystemExit(f"Invalid image dimensions for {original_name}: {image.size}")
                    scale = TARGET_SHORT_EDGE / short_edge
                    new_size = (
                        max(1, round(width * scale)),
                        max(1, round(height * scale)),
                    )
                    if new_size != image.size:
                        image = image.resize(new_size, Image.Resampling.LANCZOS)

                    if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                        rgba = image.convert("RGBA")
                        background = Image.new("RGB", rgba.size, "white")
                        background.paste(rgba, mask=rgba.getchannel("A"))
                        image = background
                    else:
                        image = image.convert("RGB")

                    output_path = OUTPUT_DIR / target_name
                    image.save(
                        output_path,
                        format="JPEG",
                        quality=95,
                        subsampling=0,
                        optimize=True,
                        progressive=True,
                    )
                    with Image.open(output_path) as check:
                        if check.format != "JPEG" or min(check.size) != TARGET_SHORT_EDGE:
                            raise SystemExit(f"Output validation failed for {target_name}: {check.format} {check.size}")
                    written.add(target_name)
                    print(f"{original_name} -> {target_name}: {width}x{height} -> {new_size[0]}x{new_size[1]}")

        attribution = available.get("ATTRIBUTION.txt")
        if attribution:
            (OUTPUT_DIR / "ATTRIBUTION.txt").write_bytes(source_zip.read(attribution))

    if len(written) != EXPECTED_COUNT:
        raise SystemExit(f"Created {len(written)} JPEGs; expected {EXPECTED_COUNT}.")

    with zipfile.ZipFile(OUTPUT_ZIP, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(OUTPUT_DIR.iterdir()):
            if path.is_file():
                archive.write(path, arcname=path.name)

    print(f"Created {OUTPUT_ZIP} with {len(written)} JPEG images.")
    print(f"Archive size: {OUTPUT_ZIP.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
