"""Build the preimage package for one item.

Matches the sample preimage: 0000.jp2 ... NNNN.jp2 (unrotated) plus scandata.json at
the zip root. The metadata file and checksums sit next to the zip, not inside it.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.etree import ElementTree as ET

from PIL import Image


def convert_to_jp2(src: Path, dst: Path, ratio: float) -> None:
    """JPEG to JPEG 2000, 8-bit sRGB, full size, no rotation. Written under a temporary
    name and renamed, so a half-written file never counts as converted."""
    tmp = dst.with_name(dst.name + ".part")
    with Image.open(src) as im:
        im.convert("RGB").save(tmp, "JPEG2000", quality_mode="rates", quality_layers=[ratio], irreversible=True)
    os.replace(tmp, dst)


def jp2_is_fresh(src: Path, jp2: Path) -> bool:
    """True when the JP2 exists and was made from the current camera JPEG."""
    return jp2.exists() and src.exists() and jp2.stat().st_mtime >= src.stat().st_mtime


def build_scandata(leaves: list[dict], ppi: int, omit_first_name: bool) -> dict:
    """Preimage scandata: bookData.ppi and one entry per leaf, keyed by leaf number."""
    page_data = {}
    for leaf in leaves:
        entry = {"pageType": leaf["page_type"], "ppi": ppi, "rotateDegree": leaf["rotate_degree"]}
        if leaf["orig_file_name"] and not (omit_first_name and leaf["leaf_number"] == 0):
            entry["origFileName"] = leaf["orig_file_name"]
        entry["cameraTime"] = leaf["camera_time"]
        page_data[str(leaf["leaf_number"])] = entry
    return {"bookData": {"ppi": ppi}, "pageData": page_data}


def build_meta_xml(item: dict, cset: dict, settings, image_count: int, camera: str) -> bytes:
    """Item metadata. Book fields come from the book; scanner, scanning center and
    software come from the station settings at the time of packaging."""
    root = ET.Element("metadata")

    def add(tag: str, value: str) -> None:
        ET.SubElement(root, tag).text = value

    add("identifier", item["identifier"])
    add("camera", camera)
    for name in cset["collections"]:
        add("collection", name)
    add("contributor", cset["contributor"])
    if cset.get("sponsor") and cset["sponsor"] != "No Sponsor":
        add("sponsor", cset["sponsor"])
    if item["creator"]:
        add("creator", item["creator"])
    add("language", item["language"])
    add("mediatype", "texts")
    if cset.get("never_index"):
        add("noindex", "true")
    for tag in ("publisher", "date", "volume", "isbn"):
        if item.get(tag):
            add(tag, item[tag])
    add("operator", item["operator"])
    add("page-progression", item["page_progression"])
    add("scanner", settings.scanner)
    add("scanningcenter", settings.scanning_center)
    add("title", item["title"])
    add("scribe_software", settings.software)
    if "printdisabled" in cset["collections"]:
        add("access-restricted-item", "true")
    add("ppi", str(item.get("ppi") or settings.ppi))
    add("imagecount", str(image_count))
    add("scandate", time.strftime("%Y%m%d%H%M%S", time.gmtime()))
    ET.indent(root)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8") + b"\n"


def digests(path: Path) -> dict:
    md5, sha1, sha256, crc = hashlib.md5(), hashlib.sha1(), hashlib.sha256(), 0
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            md5.update(block)
            sha1.update(block)
            sha256.update(block)
            crc = zlib.crc32(block, crc)
    return {"size": path.stat().st_size, "md5": md5.hexdigest(), "sha1": sha1.hexdigest(),
            "crc32": f"{crc & 0xFFFFFFFF:08x}", "sha256": sha256.hexdigest()}


def build_package(*, item: dict, leaves: list[dict], cset: dict, settings, item_dir: Path, camera: str, log) -> dict:
    """Run the packaging steps and return a summary. `log(event)` records each status event."""
    pkg_dir = item_dir / "package"
    stack_dir = item_dir / "imagestack"
    for d in (pkg_dir, stack_dir):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)
    started = time.perf_counter()
    identifier = item["identifier"]

    log("create_image_stack")
    ppi = int(item.get("ppi") or settings.ppi)
    cache = item_dir / "jp2"  # filled in the background while the book is shot
    jobs, reused = [], 0
    for leaf in leaves:
        name = f"{leaf['leaf_number']:04d}"
        src, cached, dst = item_dir / "capture" / f"{name}.jpg", cache / f"{name}.jp2", stack_dir / f"{name}.jp2"
        if jp2_is_fresh(src, cached):
            os.replace(cached, dst)
            reused += 1
        else:
            jobs.append((src, dst))
    workers = settings.worker_count() if hasattr(settings, "worker_count") else (os.cpu_count() or 1)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda job: convert_to_jp2(job[0], job[1], settings.jp2_ratio), jobs))
    shutil.rmtree(cache, ignore_errors=True)
    log("image_stack_created")

    scandata_path = stack_dir / "scandata.json"
    scandata_path.write_text(json.dumps(
        build_scandata(leaves, ppi, settings.omit_orig_name_on_first_leaf), indent=1))

    log("create_preimage_zip")
    zip_path = pkg_dir / f"{identifier}_preimage.zip"
    members = [stack_dir / f"{leaf['leaf_number']:04d}.jp2" for leaf in leaves] + [scandata_path]
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as zf:  # JP2 does not compress further
        for member in members:
            zf.write(member, arcname=member.name)
    log("preimage_zip_created")

    meta_path = pkg_dir / f"{identifier}_meta.xml"
    meta_path.write_bytes(build_meta_xml(item, cset, settings, len(leaves), camera))

    checksums = {
        "identifier": identifier,
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files": {zip_path.name: digests(zip_path), meta_path.name: digests(meta_path)},
        "zip_members": {m.name: digests(m) for m in members},
    }
    (pkg_dir / f"{identifier}_checksums.json").write_text(json.dumps(checksums, indent=1))

    log("clean_imagestack")
    shutil.rmtree(stack_dir)
    log("imagestack_cleaned")

    return {
        "zip": str(zip_path),
        "meta": str(meta_path),
        "checksums": str(pkg_dir / f"{identifier}_checksums.json"),
        "zip_files": len(members),
        "zip_bytes": zip_path.stat().st_size,
        "jp2_reused": reused,
        "jp2_converted": len(jobs),
        "seconds": round(time.perf_counter() - started, 2),
    }
