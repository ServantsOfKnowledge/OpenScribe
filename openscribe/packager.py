"""Build the preimage package for one item.

Matches the sample preimage: 0000.jp2 ... NNNN.jp2 (unrotated) plus scandata.json at
the zip root. The metadata file and checksums sit next to the zip, not inside it.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import time
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.etree import ElementTree as ET

from PIL import Image


def convert_to_jp2(src: Path, dst: Path, ratio: float, *, threads: int | None = None) -> None:
    """JPEG to JPEG 2000, 8-bit sRGB, full size, no rotation. Written under a temporary
    name and renamed, so a half-written file never counts as converted.

    Uses ``opj_compress`` when installed (2.5x-6x faster than Pillow's OpenJPEG binding),
    falling back transparently to Pillow if unavailable or on error."""
    encoder = os.environ.get("OPENSCRIBE_JP2_ENCODER", "auto").strip().lower()
    opj = shutil.which("opj_compress") if encoder in ("auto", "opj_compress") else None
    if opj:
        tmp_ppm = dst.with_name(f".{dst.stem}.part.ppm")
        tmp_jp2 = dst.with_name(f".{dst.stem}.part.jp2")
        try:
            with Image.open(src) as im:
                im.convert("RGB").save(tmp_ppm, "PPM")
            cmd = [opj, "-i", str(tmp_ppm), "-o", str(tmp_jp2), "-r", f"{float(ratio):g}", "-I"]
            n_threads = threads if threads is not None else max(1, min(4, (os.cpu_count() or 2) // 2))
            if n_threads > 1:
                cmd.extend(["-threads", str(n_threads)])
            run = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if run.returncode == 0 and tmp_jp2.exists() and tmp_jp2.stat().st_size > 0:
                os.replace(tmp_jp2, dst)
                return
        except Exception:
            pass
        finally:
            tmp_ppm.unlink(missing_ok=True)
            tmp_jp2.unlink(missing_ok=True)

    tmp = dst.with_name(dst.name + ".part")
    with Image.open(src) as im:
        im.convert("RGB").save(tmp, "JPEG2000", quality_mode="rates", quality_layers=[ratio], irreversible=True)
    os.replace(tmp, dst)


def jp2_is_fresh(src: Path, jp2: Path) -> bool:
    """True when the JP2 exists and was made from the current camera JPEG."""
    return jp2.exists() and src.exists() and jp2.stat().st_mtime >= src.stat().st_mtime


STANDARD_BOOK_SIZES = (
    ("A6", 105.0, 148.0),
    ("Pocket Octavo", 111.0, 178.0),
    ("B6", 125.0, 176.0),
    ("Crown Octavo", 127.0, 190.5),
    ("Half-Letter / Digest", 139.7, 215.9),
    ("Demi Octavo", 140.0, 216.0),
    ("A5", 148.0, 210.0),
    ("6×9 Octavo", 152.4, 228.6),
    ("Royal Octavo", 156.0, 234.0),
    ("B5", 176.0, 250.0),
    ("Crown Quarto", 189.0, 246.0),
    ("A4", 210.0, 297.0),
    ("US Letter", 215.9, 279.4),
    ("Quarto", 240.0, 305.0),
    ("B4", 250.0, 353.0),
    ("A3", 297.0, 420.0),
    ("Folio", 305.0, 480.0),
)


def classify_book_size(width_mm: float, height_mm: float, source: str = "") -> dict | None:
    """Match dimensions to standard bibliographic/ISO book size and build structured size metadata."""
    bw, bh = float(width_mm or 0), float(height_mm or 0)
    if bw <= 0 or bh <= 0:
        return None
    short_s, long_s = min(bw, bh), max(bw, bh)
    fmt = ""
    best_err = 999.0
    for name, sw, lh in STANDARD_BOOK_SIZES:
        err = max(abs(short_s - sw), abs(long_s - lh))
        if err <= 12.0 and err < best_err:
            best_err = err
            fmt = name
    w_cm, h_cm = round(bw / 10.0, 1), round(bh / 10.0, 1)
    w_in, h_in = round(bw / 25.4, 2), round(bh / 25.4, 2)
    size_str = f"{w_cm:.1f} × {h_cm:.1f} cm ({w_in:.2f} × {h_in:.2f} in)"
    label = f"{fmt} · {size_str}" if fmt else size_str
    return {
        "width_mm": round(bw, 1), "height_mm": round(bh, 1),
        "width_cm": w_cm, "height_cm": h_cm,
        "width_in": w_in, "height_in": h_in,
        "format": fmt, "source": source or "detected", "label": label,
    }


def build_scandata(leaves: list[dict], ppi: int, omit_first_name: bool, *, item: dict | None = None) -> dict:
    """Preimage scandata: bookData.ppi (plus calibrated dimensions / scan condition notes) and pageData."""
    page_data = {}
    condition_notes: list[dict] = []
    for leaf in leaves:
        entry = {"pageType": leaf["page_type"], "ppi": ppi, "rotateDegree": leaf["rotate_degree"]}
        if leaf["orig_file_name"] and not (omit_first_name and leaf["leaf_number"] == 0):
            entry["origFileName"] = leaf["orig_file_name"]
        entry["cameraTime"] = leaf["camera_time"]
        if leaf.get("printed_page") is not None:
            entry["pageNumber"] = str(leaf["printed_page"])
        if leaf.get("skew_angle") is not None and abs(float(leaf["skew_angle"])) > 0.15:
            entry["skewAngle"] = round(float(leaf["skew_angle"]), 2)
        raw_notes = leaf.get("qa_notes")
        if isinstance(raw_notes, str):
            try:
                raw_notes = json.loads(raw_notes)
            except ValueError:
                raw_notes = []
        if isinstance(raw_notes, list) and raw_notes:
            op_or_cond = [
                n for n in raw_notes
                if isinstance(n, dict) and (
                    n.get("source") == "operator"
                    or n.get("code") in ("torn_page", "damaged_page", "missing_page", "tight_gutter", "foxing_stain")
                )
            ]
            if op_or_cond:
                entry["qaNotes"] = op_or_cond
                for n in op_or_cond:
                    condition_notes.append({
                        "leaf": leaf["leaf_number"],
                        "side": leaf.get("side", ""),
                        "code": n.get("code", "manual"),
                        "note": n.get("note", ""),
                        "author": n.get("author", ""),
                    })
        page_data[str(leaf["leaf_number"])] = entry
    book_data: dict = {"ppi": ppi}
    if item:
        bsize = classify_book_size(
            float(item.get("book_width_mm") or 0),
            float(item.get("book_height_mm") or 0),
            str(item.get("book_size_source") or ""),
        )
        if bsize:
            book_data["bookFormat"] = bsize["format"] or "Custom Size"
            book_data["bookSize"] = bsize["label"]
            book_data["bookWidthMm"] = bsize["width_mm"]
            book_data["bookHeightMm"] = bsize["height_mm"]
            book_data["bookWidthCm"] = bsize["width_cm"]
            book_data["bookHeightCm"] = bsize["height_cm"]
            book_data["bookWidthIn"] = bsize["width_in"]
            book_data["bookHeightIn"] = bsize["height_in"]
            if float(item.get("scale_ppi") or 0) > 0:
                book_data["calibratedPpi"] = round(float(item["scale_ppi"]), 2)
    if condition_notes:
        book_data["conditionNotes"] = condition_notes
    return {"bookData": book_data, "pageData": page_data}


def build_meta_xml(item: dict, cset: dict, settings, image_count: int, camera: str) -> bytes:
    """Item metadata. Book fields come from the book; scanner, scanning center and
    software come from the station settings at the time of packaging."""
    root = ET.Element("metadata")

    def add(tag: str, value: str) -> None:
        ET.SubElement(root, tag).text = value

    r_status = str(item.get("rights_status") or "").strip()
    r_note = str(item.get("rights_note") or "").strip()
    lic_url = str(item.get("license_url") or "").strip()
    r_stmt = str(item.get("rights_statement") or "").strip()
    collections = list(cset["collections"])
    use_noindex = bool(cset.get("never_index"))
    if r_status in ("in_copyright", "unsure"):
        use_noindex = True
        if "printdisabled" not in collections:
            collections = ["printdisabled", *collections]
    elif r_status in ("public_domain", "permission"):
        use_noindex = bool(item.get("rights_noindex"))
        if item.get("rights_printdisabled"):
            if "printdisabled" not in collections:
                collections = ["printdisabled", *collections]
        else:
            collections = [c for c in collections if c != "printdisabled"]
    elif item.get("rights_noindex") or item.get("rights_printdisabled"):
        if item.get("rights_noindex"):
            use_noindex = True
        if item.get("rights_printdisabled") and "printdisabled" not in collections:
            collections = ["printdisabled", *collections]

    add("identifier", item["identifier"])
    add("camera", camera)
    for name in collections:
        add("collection", name)
    add("contributor", cset["contributor"])
    if cset.get("sponsor") and cset["sponsor"] != "No Sponsor":
        add("sponsor", cset["sponsor"])
    if item["creator"]:
        add("creator", item["creator"])
    add("language", item["language"])
    add("mediatype", "texts")
    if use_noindex:
        add("noindex", "true")
    for tag in ("publisher", "date", "volume", "isbn"):
        if item.get(tag):
            add(tag, item[tag])
    if lic_url:
        add("licenseurl", lic_url)
    if r_stmt:
        add("rights", r_stmt)
    if r_status:
        add("rights_status", r_status)
        if r_status == "public_domain":
            add("possible-copyright-status", "NOT_IN_COPYRIGHT")
        elif r_status == "in_copyright":
            add("possible-copyright-status", "IN_COPYRIGHT")
        if r_note:
            add("rights_note", r_note)
    add("operator", item["operator"])
    add("page-progression", item["page_progression"])
    add("scanner", settings.scanner)
    add("scanningcenter", settings.scanning_center)
    add("title", item["title"])
    add("scribe_software", settings.software)
    if "printdisabled" in collections:
        add("access-restricted-item", "true")
    add("ppi", str(item.get("ppi") or settings.ppi))
    bsize = classify_book_size(
        float(item.get("book_width_mm") or 0),
        float(item.get("book_height_mm") or 0),
        str(item.get("book_size_source") or ""),
    )
    if bsize:
        add("book_format", bsize["format"] or "Custom Size")
        add("book_size", bsize["label"])
        add("dimensions", f"{bsize['width_cm']:.1f} x {bsize['height_cm']:.1f} cm")
        add("dimensions_in", f"{bsize['width_in']:.2f} x {bsize['height_in']:.2f} in")
        add("dimensions_mm", f"{bsize['width_mm']:.1f} x {bsize['height_mm']:.1f} mm")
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


def build_package(*, item: dict, leaves: list[dict], cset: dict, settings, item_dir: Path, camera: str, log,
                  max_workers: int | None = None, yield_fn=None) -> dict:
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
    workers = max(1, int(max_workers)) if max_workers is not None else (
        settings.worker_count() if hasattr(settings, "worker_count") else (os.cpu_count() or 1)
    )
    jp2_threads = max(1, (os.cpu_count() or 2) // max(1, workers))

    def _jp2_job(job):
        if yield_fn:
            yield_fn()
        return convert_to_jp2(job[0], job[1], settings.jp2_ratio, threads=jp2_threads)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(_jp2_job, jobs))
        shutil.rmtree(cache, ignore_errors=True)
        log("image_stack_created")

        archive_format = str(getattr(settings, "archive_format", "ia_jp2") or "ia_jp2").strip().lower()
        if archive_format not in ("ia_jp2", "legacy_zip"):
            archive_format = "ia_jp2"

        scandata_path = stack_dir / "scandata.json"
        scandata_path.write_text(json.dumps(
            build_scandata(leaves, ppi, settings.omit_orig_name_on_first_leaf, item=item), indent=1))

        log("create_preimage_zip")
        if archive_format == "ia_jp2":
            zip_path = pkg_dir / f"{identifier}_jp2.zip"
            member_entries = [
                (stack_dir / f"{leaf['leaf_number']:04d}.jp2", f"{identifier}_jp2/{leaf['leaf_number']:04d}.jp2")
                for leaf in leaves
            ] + [(scandata_path, "scandata.json")]
        else:
            zip_path = pkg_dir / f"{identifier}_preimage.zip"
            member_entries = [
                (stack_dir / f"{leaf['leaf_number']:04d}.jp2", f"{leaf['leaf_number']:04d}.jp2")
                for leaf in leaves
            ] + [(scandata_path, "scandata.json")]
        members = [m for m, _ in member_entries]
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as zf:  # JP2 does not compress further
            for member, arcname in member_entries:
                if yield_fn:
                    yield_fn()
                zf.write(member, arcname=arcname)
        log("preimage_zip_created")

        meta_path = pkg_dir / f"{identifier}_meta.xml"
        meta_path.write_bytes(build_meta_xml(item, cset, settings, len(leaves), camera))

        f_zip = pool.submit(digests, zip_path)
        f_meta = pool.submit(digests, meta_path)
        member_hashes = list(pool.map(digests, members))
        files_map = {zip_path.name: f_zip.result(), meta_path.name: f_meta.result()}

        orig_zip_path: Path | None = None
        orig_tar_path: Path | None = None
        orig_raw_files: list[Path] = []
        orig_jp2_entries: list[tuple[Path, str]] = []
        orig_hashes: list[dict] = []
        raw_dir = item_dir / "raw"
        orig_dir = item_dir / "originals"
        if getattr(settings, "include_orig_raw_zip", True):
            raw_by_name: dict[str, Path] = {}
            if orig_dir.is_dir():
                for p in orig_dir.iterdir():
                    if p.is_file() and not p.name.startswith("."):
                        raw_by_name[p.name] = p
            if raw_dir.is_dir():
                for p in raw_dir.iterdir():
                    if p.is_file() and not p.name.startswith("."):
                        raw_by_name[p.name] = p
            orig_raw_files = [raw_by_name[nm] for nm in sorted(raw_by_name)]
        orig_stack_dir = item_dir / "orig_imagestack"
        if orig_raw_files and archive_format == "ia_jp2":
            shutil.rmtree(orig_stack_dir, ignore_errors=True)
            orig_stack_dir.mkdir(parents=True, exist_ok=True)
            try:
                seen_orig_names: set[str] = set()
                orig_jobs: list[tuple[Path, Path]] = []
                for idx, rf in enumerate(orig_raw_files):
                    base_name = f"{identifier}_orig_{rf.stem}.jp2"
                    if base_name in seen_orig_names:
                        base_name = f"{identifier}_orig_{rf.stem}_{idx}.jp2"
                    seen_orig_names.add(base_name)
                    dst_jp2 = orig_stack_dir / base_name
                    orig_jp2_entries.append((dst_jp2, f"{identifier}_orig_jp2/{base_name}"))
                    orig_jobs.append((rf, dst_jp2))

                def _orig_jp2_job(job: tuple[Path, Path]) -> None:
                    src_f, dst_f = job
                    if yield_fn:
                        yield_fn()
                    if src_f.suffix.lower() == ".jp2":
                        shutil.copy2(src_f, dst_f)
                    else:
                        convert_to_jp2(src_f, dst_f, settings.jp2_ratio, threads=jp2_threads)

                list(pool.map(_orig_jp2_job, orig_jobs))
                orig_tar_path = pkg_dir / f"{identifier}_orig_jp2.tar"
                with tarfile.open(orig_tar_path, "w") as tf:
                    for jp2_p, arcname in orig_jp2_entries:
                        if yield_fn:
                            yield_fn()
                        tf.add(jp2_p, arcname=arcname)
                files_map[orig_tar_path.name] = digests(orig_tar_path)
                orig_hashes = list(pool.map(digests, [p for p, _ in orig_jp2_entries]))
            finally:
                shutil.rmtree(orig_stack_dir, ignore_errors=True)
        elif orig_raw_files:
            orig_zip_path = pkg_dir / f"{identifier}_orig_raw.zip"
            with zipfile.ZipFile(orig_zip_path, "w", zipfile.ZIP_STORED) as zf:  # untouched masters stored verbatim
                for rf in orig_raw_files:
                    if yield_fn:
                        yield_fn()
                    zf.write(rf, arcname=rf.name)
            files_map[orig_zip_path.name] = digests(orig_zip_path)
            orig_hashes = list(pool.map(digests, orig_raw_files))

        cropped_zip_path: Path | None = None
        cropped_members: list[Path] = []
        cap_dir = item_dir / "capture"
        if archive_format == "legacy_zip" and getattr(settings, "include_cropped_zip", True) and cap_dir.is_dir():
            leaf_jpegs = [cap_dir / f"{leaf['leaf_number']:04d}.jpg" for leaf in leaves]
            cropped_jpegs = [p for p in leaf_jpegs if p.is_file()]
            if cropped_jpegs:
                cropped_members = cropped_jpegs + [scandata_path]
                cropped_zip_path = pkg_dir / f"{identifier}_cropped.zip"
                with zipfile.ZipFile(cropped_zip_path, "w", zipfile.ZIP_STORED) as zf:
                    for cf in cropped_members:
                        if yield_fn:
                            yield_fn()
                        zf.write(cf, arcname=cf.name)
                files_map[cropped_zip_path.name] = digests(cropped_zip_path)
                cropped_hashes = list(pool.map(digests, cropped_members))
            else:
                cropped_hashes = []
        else:
            cropped_hashes = []

        hist_log = item_dir / "status_history.log"
        if hist_log.is_file():
            pkg_hist = pkg_dir / f"{identifier}_status_history.log"
            shutil.copy2(hist_log, pkg_hist)
            files_map[pkg_hist.name] = digests(pkg_hist)

        checksums = {
            "identifier": identifier,
            "archive_format": archive_format,
            "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "files": files_map,
            "zip_members": {arc: h for (_, arc), h in zip(member_entries, member_hashes)},
        }
        if orig_tar_path and orig_jp2_entries:
            checksums["orig_jp2_members"] = {arc: h for (_, arc), h in zip(orig_jp2_entries, orig_hashes)}
        elif orig_zip_path and orig_raw_files:
            checksums["orig_raw_members"] = {rf.name: h for rf, h in zip(orig_raw_files, orig_hashes)}
        if cropped_zip_path and cropped_members:
            checksums["cropped_members"] = {cf.name: h for cf, h in zip(cropped_members, cropped_hashes)}
    (pkg_dir / f"{identifier}_checksums.json").write_text(json.dumps(checksums, indent=1))

    log("clean_imagestack")
    shutil.rmtree(stack_dir)
    log("imagestack_cleaned")

    out = {
        "zip": str(zip_path),
        "archive_format": archive_format,
        "meta": str(meta_path),
        "checksums": str(pkg_dir / f"{identifier}_checksums.json"),
        "zip_files": len(members),
        "zip_bytes": zip_path.stat().st_size,
        "jp2_reused": reused,
        "jp2_converted": len(jobs),
        "seconds": round(time.perf_counter() - started, 2),
    }
    if orig_tar_path and orig_tar_path.is_file():
        out["orig_jp2_tar"] = str(orig_tar_path)
        out["orig_jp2_files"] = len(orig_jp2_entries)
        out["orig_jp2_bytes"] = orig_tar_path.stat().st_size
    if orig_zip_path and orig_zip_path.is_file():
        out["orig_raw_zip"] = str(orig_zip_path)
        out["orig_raw_files"] = len(orig_raw_files)
        out["orig_raw_bytes"] = orig_zip_path.stat().st_size
    if cropped_zip_path and cropped_zip_path.is_file():
        out["cropped_zip"] = str(cropped_zip_path)
        out["cropped_files"] = len(cropped_members)
        out["cropped_bytes"] = cropped_zip_path.stat().st_size
    return out
