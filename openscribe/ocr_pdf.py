"""Generate Internet Archive compatible searchable PDF and OCR derivatives on station.

Outputs per book:
  - <identifier>.pdf         Multi-page PDF with invisible searchable OCR text layer
  - <identifier>_hocr.html   Combined hOCR XHTML document (page & word bounding boxes)
  - <identifier>_hocr.html.gz Gzipped hOCR matching IA Archive derive conventions
  - <identifier>_djvu.txt    Form-feed separated plain text per page matching IA _djvu.txt
"""
from __future__ import annotations

import gzip
import html
import io
import os
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image
import segno


def _import_pymupdf():
    try:
        import pymupdf  # type: ignore
        return pymupdf
    except ImportError:
        import fitz  # type: ignore
        return fitz


def ocr_capabilities() -> dict:
    """Inspect whether local Tesseract and PyMuPDF are available along with installed languages."""
    tess = shutil.which("tesseract")
    langs: list[str] = []
    if tess:
        try:
            res = subprocess.run([tess, "--list-langs"], capture_output=True, text=True, timeout=5)
            for line in (res.stdout + "\n" + res.stderr).splitlines():
                val = line.strip()
                if val and not val.lower().startswith("list of available"):
                    langs.append(val)
        except Exception:
            pass
    has_pdf = False
    try:
        _import_pymupdf()
        has_pdf = True
    except ImportError:
        has_pdf = False
    return {
        "tesseract_available": bool(tess),
        "tesseract_path": tess or "",
        "pymupdf_available": has_pdf,
        "ready": bool(tess and has_pdf),
        "languages": sorted(set(langs)),
    }


def _ocr_is_fresh(src_jpg: Path, leaf_pdf: Path, leaf_hocr: Path, leaf_txt: Path) -> bool:
    if not (src_jpg.exists() and leaf_pdf.exists() and leaf_hocr.exists() and leaf_txt.exists()):
        return False
    mtime = src_jpg.stat().st_mtime
    return (
        leaf_pdf.stat().st_mtime >= mtime
        and leaf_hocr.stat().st_mtime >= mtime
        and leaf_txt.stat().st_mtime >= mtime
    )


def build_leaf_ocr(src_jpg: Path, rotate_degree: int, out_dir: Path, leaf_number: int,
                   lang: str = "eng", dpi: int = 300) -> dict:
    """Run Tesseract once on an upright leaf JPEG to cache per-leaf PDF, hOCR, and TXT."""
    tess = shutil.which("tesseract")
    if not tess:
        raise RuntimeError("tesseract binary not found on PATH")
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{leaf_number:04d}"
    leaf_pdf = out_dir / f"{stem}.pdf"
    leaf_hocr = out_dir / f"{stem}.hocr"
    leaf_txt = out_dir / f"{stem}.txt"
    if _ocr_is_fresh(src_jpg, leaf_pdf, leaf_hocr, leaf_txt):
        return {"pdf": leaf_pdf, "hocr": leaf_hocr, "txt": leaf_txt, "cached": True}

    rot = int(rotate_degree) % 360
    turn = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}
    with tempfile.TemporaryDirectory(prefix="os_ocr_") as td:
        tmp_img = Path(td) / "page.jpg"
        out_base = Path(td) / "out"
        with Image.open(src_jpg) as im:
            rgb = im.convert("RGB")
            if rot in turn:
                rgb = rgb.transpose(turn[rot])
            rgb.save(tmp_img, "JPEG", quality=92, dpi=(dpi, dpi))
        cmd = [tess, str(tmp_img), str(out_base), "-l", lang or "eng", "--dpi", str(max(72, int(dpi))), "pdf", "hocr", "txt"]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if res.returncode != 0:
            raise RuntimeError(f"Tesseract failed on leaf {leaf_number}: {(res.stderr or res.stdout).strip()}")
        for ext, dst in ((".pdf", leaf_pdf), (".hocr", leaf_hocr), (".txt", leaf_txt)):
            src_f = Path(str(out_base) + ext)
            part = dst.with_name(dst.name + ".part")
            shutil.copy2(src_f, part)
            os.replace(part, dst)
    return {"pdf": leaf_pdf, "hocr": leaf_hocr, "txt": leaf_txt, "cached": False}


def _extract_hocr_pages(raw_hocr: str, leaf_number: int) -> str:
    m = re.search(r"<body[^>]*>(.*)</body>", raw_hocr, flags=re.S | re.I)
    inner = (m.group(1) if m else raw_hocr).strip()
    inner = inner.replace("id='page_1'", f"id='page_{leaf_number + 1}'").replace('id="page_1"', f'id="page_{leaf_number + 1}"')
    return inner


def build_identifier_qr_png(payload: str, *, scale: int = 4) -> bytes:
    """Render a compact monochrome QR PNG with a transparent background."""
    qr = segno.make(str(payload or "").strip() or "openscribe", error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=scale, border=1, dark="#171717", light=None)
    return buf.getvalue()


def _qr_target_page_index(leaves: list[dict]) -> int:
    """Locate 1st page of Spread 2 (first page after Cover; fallback to page 2 if no Cover)."""
    if not leaves:
        return 0
    cover_idx = next((i for i, l in enumerate(leaves) if l.get("page_type") == "Cover"), None)
    if cover_idx is not None:
        if cover_idx + 1 < len(leaves):
            return cover_idx + 1
        return cover_idx
    return 1 if len(leaves) >= 2 else 0


def _stamp_identifier_qr(page, fitz_mod, identifier: str, payload: str) -> None:
    """Embed a compact identifier QR badge without background box in the bottom-right margin of a PDF page."""
    rect = page.rect
    short_side = max(120.0, min(float(rect.width), float(rect.height)))
    qr_size = max(38.0, min(58.0, short_side * 0.085))
    lbl_text = str(identifier or payload)
    card_w = max(qr_size + 10.0, min(148.0, len(lbl_text) * 3.6 + 12.0))
    lbl_h = 11.0
    card_h = qr_size + lbl_h + 6.0
    margin = 12.0
    x1 = float(rect.x1) - margin
    y1 = float(rect.y1) - margin
    x0 = max(float(rect.x0) + margin, x1 - card_w)
    y0 = max(float(rect.y0) + margin, y1 - card_h)
    qr_x0 = x0 + ((x1 - x0) - qr_size) / 2.0
    qr_rect = fitz_mod.Rect(qr_x0, y0 + 2.0, qr_x0 + qr_size, y0 + 2.0 + qr_size)
    lbl_rect = fitz_mod.Rect(x0 + 3.0, qr_rect.y1 + 1.0, x1 - 3.0, y1 - 2.0)

    qr_png = build_identifier_qr_png(payload, scale=4)
    page.insert_image(qr_rect, stream=qr_png, keep_proportion=True, overlay=True)
    page.insert_textbox(
        lbl_rect,
        lbl_text,
        fontname="cour",
        fontsize=5.5,
        color=(0.12, 0.12, 0.12),
        align=fitz_mod.TEXT_ALIGN_CENTER,
        overlay=True,
    )


def assemble_book_ocr_pdf(
    *,
    identifier: str,
    item: dict,
    leaves: list[dict],
    item_dir: Path,
    dest_dirs: list[Path],
    lang: str = "eng",
    workers: int = 0,
    qr_enabled: bool = True,
    qr_url_prefix: str = "",
) -> dict:
    """Ensure all leaves have OCR artifacts, then build <id>.pdf, _hocr.html[.gz], and _djvu.txt."""
    caps = ocr_capabilities()
    if not caps["ready"]:
        missing = []
        if not caps["tesseract_available"]:
            missing.append("tesseract")
        if not caps["pymupdf_available"]:
            missing.append("pymupdf")
        raise RuntimeError(f"Local OCR/PDF generation requires {', '.join(missing)}")

    started = time.perf_counter()
    ocr_cache = item_dir / "ocr"
    ppi = max(72, min(1200, int(item.get("ppi") or 300)))
    pdf_leaves = [l for l in leaves if l.get("page_type") != "Color Card"]
    if not pdf_leaves:
        raise RuntimeError("No book pages (non-Color Card) available to generate PDF")

    def _job(leaf: dict):
        n = leaf["leaf_number"]
        src = item_dir / "capture" / f"{n:04d}.jpg"
        if not src.exists():
            raise RuntimeError(f"Missing capture image for leaf {n}")
        return n, build_leaf_ocr(src, leaf.get("rotate_degree", 0), ocr_cache, n, lang=lang, dpi=ppi)

    max_workers = max(1, workers or min(4, os.cpu_count() or 2))
    results: dict[int, dict] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for n, info in pool.map(_job, pdf_leaves):
            results[n] = info

    fitz = _import_pymupdf()
    raw_merged = fitz.open()
    hocr_parts: list[str] = []
    txt_parts: list[str] = []
    reused = 0
    for leaf in pdf_leaves:
        n = leaf["leaf_number"]
        info = results[n]
        if info.get("cached"):
            reused += 1
        with fitz.open(info["pdf"]) as pg_doc:
            raw_merged.insert_pdf(pg_doc)
        raw_hocr = info["hocr"].read_text(encoding="utf-8", errors="replace")
        hocr_parts.append(_extract_hocr_pages(raw_hocr, n))
        txt_parts.append(info["txt"].read_text(encoding="utf-8", errors="replace").rstrip())

    # Normalize standard facing book page dimensions so Left and Right pages match cleanly in PDF readers
    merged = raw_merged
    if len(raw_merged) > 1:
        widths = sorted(float(p.rect.width) for p in raw_merged)
        heights = sorted(float(p.rect.height) for p in raw_merged)
        ref_w = round(widths[len(widths) // 2], 1)
        ref_h = round(heights[len(heights) // 2], 1)
        if ref_w > 0 and ref_h > 0 and any(abs(float(p.rect.width) - ref_w) > 1.5 or abs(float(p.rect.height) - ref_h) > 1.5 for p in raw_merged):
            norm_doc = fitz.open()
            for idx, pg in enumerate(raw_merged):
                pw, ph = float(pg.rect.width), float(pg.rect.height)
                # Preserve oversized landscape/foldout inserts at native proportions; equalize standard pages
                is_foldout = (pw > ref_w * 1.35 or ph > ref_h * 1.35)
                if is_foldout or (abs(pw - ref_w) <= 1.5 and abs(ph - ref_h) <= 1.5):
                    norm_doc.insert_pdf(raw_merged, from_page=idx, to_page=idx)
                else:
                    np = norm_doc.new_page(width=ref_w, height=ref_h)
                    scale = min(ref_w / max(1.0, pw), ref_h / max(1.0, ph))
                    dw, dh = pw * scale, ph * scale
                    dx, dy = (ref_w - dw) * 0.5, (ref_h - dh) * 0.5
                    np.show_pdf_page(fitz.Rect(dx, dy, dx + dw, dy + dh), raw_merged, idx, keep_proportion=True)
            raw_merged.close()
            merged = norm_doc

    merged.set_metadata({
        "title": str(item.get("title") or identifier),
        "author": str(item.get("creator") or ""),
        "subject": str(item.get("collection_set") or ""),
        "creator": f"OpenScribe OCR ({lang})",
    })

    qr_info: dict = {"enabled": False}
    if qr_enabled and len(merged) > 0:
        qr_idx = _qr_target_page_index(pdf_leaves)
        prefix = str(qr_url_prefix or "").strip()
        qr_payload = f"{prefix}{identifier}" if prefix else identifier
        _stamp_identifier_qr(merged[qr_idx], fitz, identifier, qr_payload)
        qr_info = {
            "enabled": True,
            "payload": qr_payload,
            "page_number_1based": qr_idx + 1,
            "leaf_number": pdf_leaves[qr_idx]["leaf_number"],
        }

    hocr_doc = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" '
        '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">\n'
        '<head><meta http-equiv="content-type" content="text/html; charset=utf-8" />'
        f'<meta name="ocr-system" content="tesseract" /><title>{html.escape(str(item.get("title") or identifier))}</title></head>\n'
        '<body>\n' + "\n".join(hocr_parts) + "\n</body>\n</html>\n"
    )
    djvu_txt = "\n\x0c\n".join(txt_parts) + "\n"

    with tempfile.TemporaryDirectory(prefix="os_ocr_out_") as td:
        tdir = Path(td)
        pdf_tmp = tdir / f"{identifier}.pdf"
        hocr_tmp = tdir / f"{identifier}_hocr.html"
        hocr_gz_tmp = tdir / f"{identifier}_hocr.html.gz"
        txt_tmp = tdir / f"{identifier}_djvu.txt"

        merged.save(str(pdf_tmp), deflate=True, garbage=3)
        merged.close()
        hocr_tmp.write_text(hocr_doc, encoding="utf-8")
        with gzip.open(hocr_gz_tmp, "wb") as gz:
            gz.write(hocr_doc.encode("utf-8"))
        txt_tmp.write_text(djvu_txt, encoding="utf-8")

        out_summary: list[dict] = []
        primary_seen = False
        for ddir in dest_dirs:
            ddir.mkdir(parents=True, exist_ok=True)
            for kind, src_f in (("pdf", pdf_tmp), ("hocr", hocr_tmp), ("hocr_gz", hocr_gz_tmp), ("txt", txt_tmp)):
                dst = ddir / src_f.name
                part = dst.with_name(dst.name + ".part")
                shutil.copy2(src_f, part)
                os.replace(part, dst)
                if not primary_seen:
                    out_summary.append({"kind": kind, "name": dst.name, "size": dst.stat().st_size, "path": str(dst)})
            primary_seen = True

    return {
        "identifier": identifier,
        "pages": len(pdf_leaves),
        "excluded_color_cards": len(leaves) - len(pdf_leaves),
        "language": lang,
        "ocr_reused": reused,
        "ocr_generated": len(leaves) - reused,
        "identifier_qr": qr_info,
        "seconds": round(time.perf_counter() - started, 2),
        "files": out_summary,
    }
