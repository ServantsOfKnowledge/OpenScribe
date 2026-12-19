"""Extract bibliographic book metadata from Title/Technical page OCR and external ISBN lookups.

Workflow:
1. Run or reuse Tesseract OCR text on leaves marked ``Title`` and ``Technical`` (plus note ``Index`` leaves).
2. Parse candidate Title, Creator, Publisher, Date, Language, Volume, and ISBN/ISSN from OCR text.
3. When a valid ISBN is found (in OCR or on the book), query public bibliographic APIs
   (Open Library and Google Books) without blocking offline stations.
4. Return structured field proposals with source attribution so staff can confirm before saving.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image

from .ocr_pdf import build_leaf_ocr, ocr_capabilities

FIELD_LABELS = {
    "title": "Title",
    "creator": "Creator / Author",
    "publisher": "Publisher",
    "date": "Publication Date",
    "language": "Language",
    "volume": "Volume",
    "isbn": "ISBN / ISSN",
}

_LANG_MAP = {
    "en": "Eng", "eng": "Eng", "english": "Eng",
    "kn": "Kan", "kan": "Kan", "kannada": "Kan",
    "hi": "Hin", "hin": "Hin", "hindi": "Hin",
    "ta": "Tam", "tam": "Tam", "tamil": "Tam",
    "te": "Tel", "tel": "Tel", "telugu": "Tel",
    "ml": "Mal", "mal": "Mal", "malayalam": "Mal",
    "mr": "Mar", "mar": "Mar", "marathi": "Mar",
    "bn": "Ben", "ben": "Ben", "bengali": "Ben",
    "gu": "Guj", "guj": "Guj", "gujarati": "Guj",
    "pa": "Pan", "pan": "Pan", "punjabi": "Pan",
    "sa": "San", "san": "San", "sanskrit": "San",
    "or": "Ori", "ori": "Ori", "odia": "Ori", "oriya": "Ori",
    "ur": "Urd", "urd": "Urd", "urdu": "Urd",
    "fr": "Fre", "fre": "Fre", "fra": "Fre", "french": "Fre",
    "de": "Ger", "ger": "Ger", "deu": "Ger", "german": "Ger",
    "es": "Spa", "spa": "Spa", "spanish": "Spa",
    "it": "Ita", "ita": "Ita", "italian": "Ita",
    "pt": "Por", "por": "Por", "portuguese": "Por",
    "ru": "Rus", "rus": "Rus", "russian": "Rus",
    "ar": "Ara", "ara": "Ara", "arabic": "Ara",
    "ja": "Jpn", "jpn": "Jpn", "japanese": "Jpn",
    "zh": "Chi", "chi": "Chi", "zho": "Chi", "chinese": "Chi",
}

_PUBLISHER_HINTS = re.compile(
    r"\b(press|publications?|publishers?|university\s+press|books|prakashana?|prakashan|"
    r"samsthe|trust|foundation|institute|academy|society|house|editions?|pvt\.?|ltd\.?)\b",
    re.I,
)
_IGNORE_TITLE_LINE = re.compile(
    r"^(\d{1,4}|isbn[\s:\-]|issn[\s:\-]|©|\(c\)|copyright\b|all\s+rights|first\s+(published|edition)|"
    r"reprinted\b|printed\s+(at|by|in)\b|published\s+by\b|edition\b|volume\b|vol\.?\b|price\b|rs\.?\b)",
    re.I,
)


def map_language_code(raw: str) -> str:
    val = str(raw or "").strip()
    if not val:
        return ""
    low = val.lower()
    if low in _LANG_MAP:
        return _LANG_MAP[low]
    if len(val) == 3 and val.isalpha():
        return val.title()
    return val[:16]


def _valid_isbn10(code: str) -> bool:
    if len(code) != 10 or not re.fullmatch(r"\d{9}[\dX]", code):
        return False
    total = sum((10 - i) * (10 if ch == "X" else int(ch)) for i, ch in enumerate(code))
    return total % 11 == 0


def _valid_isbn13(code: str) -> bool:
    if len(code) != 13 or not code.isdigit() or not code.startswith(("978", "979")):
        return False
    total = sum((1 if i % 2 == 0 else 3) * int(ch) for i, ch in enumerate(code))
    return total % 10 == 0


def normalize_isbn(raw: str) -> str:
    """Return canonical checksum-validated ISBN-13 or ISBN-10, or empty string if invalid."""
    cleaned = re.sub(r"[^0-9Xx]", "", str(raw or "")).upper()
    if _valid_isbn13(cleaned) or _valid_isbn10(cleaned):
        return cleaned
    return ""


def extract_isbns(text: str) -> list[str]:
    """Extract checksum-verified ISBN-13/ISBN-10 values (or labeled ISSN fallback) from text."""
    found: list[str] = []

    def push(val: str) -> None:
        norm = normalize_isbn(val)
        if norm and norm not in found:
            found.append(norm)

    for m in re.finditer(r"(?i)\bISBN(?:-?(?:13|10))?\s*[:#\-]?\s*([0-9][0-9\-\s]{8,22}[0-9Xx])", text or ""):
        push(m.group(1))
    for m in re.finditer(r"\b97[89][-\s]?(?:\d[-\s]?){9}\d\b", text or ""):
        push(m.group(0))
    if not found:
        for m in re.finditer(r"(?i)\bISSN\s*[:#\-]?\s*(\d{4}[-\s]?\d{3}[\dXx])\b", text or ""):
            raw_issn = re.sub(r"[^0-9Xx]", "", m.group(1)).upper()
            if len(raw_issn) == 8:
                formatted = f"{raw_issn[:4]}-{raw_issn[4:]}"
                if formatted not in found:
                    found.append(formatted)
    return found


def ocr_leaf_text(
    src_jpg: Path,
    rotate_degree: int,
    ocr_dir: Path,
    leaf_number: int,
    *,
    lang: str = "eng",
    dpi: int = 300,
) -> dict:
    """Read cached OCR text for one upright leaf, or run Tesseract on demand if installed."""
    ocr_dir.mkdir(parents=True, exist_ok=True)
    txt_path = ocr_dir / f"{leaf_number:04d}.txt"
    if src_jpg.exists() and txt_path.exists() and txt_path.stat().st_mtime >= src_jpg.stat().st_mtime:
        return {"text": txt_path.read_text(encoding="utf-8", errors="replace").strip(),
                "cached": True, "engine": "cached"}

    if not src_jpg.exists():
        return {"text": "", "cached": False, "engine": "missing_image"}

    caps = ocr_capabilities()
    if not caps["tesseract_available"]:
        return {"text": "", "cached": False, "engine": "unavailable"}

    use_lang = (lang or "eng").strip() or "eng"
    if caps["languages"]:
        parts = [p for p in use_lang.split("+") if p in caps["languages"]]
        use_lang = "+".join(parts) if parts else ("eng" if "eng" in caps["languages"] else caps["languages"][0])

    if caps["ready"]:
        try:
            info = build_leaf_ocr(src_jpg, rotate_degree, ocr_dir, leaf_number, lang=use_lang, dpi=dpi)
            text = info["txt"].read_text(encoding="utf-8", errors="replace").strip()
            return {"text": text, "cached": bool(info.get("cached")), "engine": "tesseract"}
        except Exception:
            pass

    # Fallback: run tesseract txt-only directly when pymupdf isn't present or pdf generation failed
    tess = shutil.which("tesseract")
    if not tess:
        return {"text": "", "cached": False, "engine": "unavailable"}
    rot = int(rotate_degree) % 360
    turn = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}
    try:
        with tempfile.TemporaryDirectory(prefix="os_metaocr_") as td:
            tmp_img = Path(td) / "page.jpg"
            out_base = Path(td) / "out"
            with Image.open(src_jpg) as im:
                rgb = im.convert("RGB")
                if rot in turn:
                    rgb = rgb.transpose(turn[rot])
                rgb.save(tmp_img, "JPEG", quality=92, dpi=(dpi, dpi))
            res = subprocess.run([tess, str(tmp_img), str(out_base), "-l", use_lang, "--dpi", str(max(72, int(dpi))), "txt"],
                                 capture_output=True, text=True, timeout=60)
            if res.returncode != 0 and use_lang != "eng":
                res = subprocess.run([tess, str(tmp_img), str(out_base), "-l", "eng", "--dpi", str(max(72, int(dpi))), "txt"],
                                     capture_output=True, text=True, timeout=60)
            out_txt = Path(f"{out_base}.txt")
            if res.returncode == 0 and out_txt.exists():
                text = out_txt.read_text(encoding="utf-8", errors="replace").strip()
                part = txt_path.with_name(txt_path.name + ".part")
                part.write_text(text, encoding="utf-8")
                os.replace(part, txt_path)
                return {"text": text, "cached": False, "engine": "tesseract"}
    except Exception:
        pass
    return {"text": "", "cached": False, "engine": "error"}


def _clean_lines(text: str) -> list[str]:
    lines = []
    for raw in (text or "").splitlines():
        line = re.sub(r"\s+", " ", raw).strip(" \t|-_•·")
        if len(line) >= 2:
            lines.append(line)
    return lines


def parse_title_and_technical_text(pages: list[dict]) -> dict:
    """Heuristically extract bibliographic metadata from Title and Technical page OCR text."""
    title_pages = [p for p in pages if p.get("page_type") == "Title"]
    tech_pages = [p for p in pages if p.get("page_type") == "Technical"]
    ordered = tech_pages + title_pages + [p for p in pages if p.get("page_type") not in ("Title", "Technical")]

    fields: dict[str, dict] = {}
    all_isbns: list[str] = []

    def set_field(key: str, value: str, leaf_number: int, page_type: str) -> None:
        val = re.sub(r"\s+", " ", str(value or "")).strip(" ,;.")
        if val and key not in fields:
            fields[key] = {
                "value": val,
                "leaf_number": leaf_number,
                "page_type": page_type,
                "source": f"{page_type} page OCR (Leaf {leaf_number})",
            }

    # 1. ISBN / ISSN (prefer Technical page first, then Title page)
    for p in ordered:
        for code in extract_isbns(p.get("text", "")):
            if code not in all_isbns:
                all_isbns.append(code)
            set_field("isbn", code, p["leaf_number"], p["page_type"])

    # 2. Publication / copyright year (prefer Technical page first)
    year_patterns = (
        r"(?i)(?:©|\(c\)|copyright(?:\s+by)?)\s*[:\-]?\s*((?:1[4-9]|20)\d{2})",
        r"(?i)(?:first\s+(?:published|edition|printed)|published(?:\s+in)?|edition|reprinted)\s*[:\-]?\s*(?:in\s+)?((?:1[4-9]|20)\d{2})",
    )
    for p in ordered:
        txt = p.get("text", "")
        for pat in year_patterns:
            m = re.search(pat, txt)
            if m:
                yr = int(m.group(1))
                if 1450 <= yr <= time.gmtime().tm_year + 2:
                    set_field("date", str(yr), p["leaf_number"], p["page_type"])
                    break
        if "date" in fields:
            break
    if "date" not in fields:
        for p in title_pages + tech_pages:
            yrs = [int(y) for y in re.findall(r"\b((?:18|19|20)\d{2})\b", p.get("text", ""))]
            yrs = [y for y in yrs if 1800 <= y <= time.gmtime().tm_year + 2]
            if yrs:
                set_field("date", str(yrs[-1]), p["leaf_number"], p["page_type"])
                break

    # 3. Publisher (prefer Technical page, then Title bottom imprint)
    for p in ordered:
        lines = _clean_lines(p.get("text", ""))
        for idx, line in enumerate(lines):
            m = re.match(r"(?i)^(?:published\s+by|publishers?|imprint)\s*[:\-]?\s*(.*)$", line)
            if m:
                cand = m.group(1).strip()
                if not cand and idx + 1 < len(lines):
                    cand = lines[idx + 1]
                if cand and not re.fullmatch(r"\d{4}", cand):
                    set_field("publisher", cand[:140], p["leaf_number"], p["page_type"])
                    break
        if "publisher" in fields:
            break
    if "publisher" not in fields:
        for p in tech_pages + title_pages:
            lines = _clean_lines(p.get("text", ""))
            for line in reversed(lines):
                if len(line) >= 4 and _PUBLISHER_HINTS.search(line) and not re.search(r"(?i)all\s+rights\s+reserved", line):
                    set_field("publisher", line[:140], p["leaf_number"], p["page_type"])
                    break
            if "publisher" in fields:
                break

    # 4. Creator / Author (Title page first, then Technical)
    creator_pats = (
        r"(?i)^(?:author|written\s+by|edited\s+by|compiled\s+by|translated\s+by|by)\s*[:\-]?\s+(.+)$",
    )
    for p in title_pages + tech_pages:
        lines = _clean_lines(p.get("text", ""))
        for idx, line in enumerate(lines):
            for pat in creator_pats:
                m = re.match(pat, line)
                if m:
                    cand = m.group(1).strip()
                    if 2 <= len(cand) <= 120 and not _IGNORE_TITLE_LINE.match(cand):
                        set_field("creator", cand, p["leaf_number"], p["page_type"])
                        break
            if "creator" in fields:
                break
            if re.fullmatch(r"(?i)by|edited\s+by|written\s+by", line) and idx + 1 < len(lines):
                nxt = lines[idx + 1]
                if 2 <= len(nxt) <= 120 and not _IGNORE_TITLE_LINE.match(nxt):
                    set_field("creator", nxt, p["leaf_number"], p["page_type"])
                    break
        if "creator" in fields:
            break
    if "creator" not in fields:
        for p in tech_pages:
            m = re.search(r"(?im)(?:©|\(c\)|copyright)\s*(?:1[4-9]|20)\d{2}\s+(?:by\s+)?([^\n,;]+)", p.get("text", ""))
            if m:
                cand = m.group(1).strip()
                if (2 <= len(cand) <= 100
                        and not _PUBLISHER_HINTS.search(cand)
                        and "all rights" not in cand.lower()):
                    set_field("creator", cand, p["leaf_number"], p["page_type"])
                    break

    # 5. Volume & Language
    for p in title_pages + tech_pages:
        m = re.search(r"(?i)\b(?:volume|vol\.?)\s*[:\-]?\s*([IVXLCDM]+|\d+)\b", p.get("text", ""))
        if m:
            set_field("volume", m.group(1).upper(), p["leaf_number"], p["page_type"])
            break
    for p in tech_pages + title_pages:
        m = re.search(r"(?im)^language\s*[:\-]\s*([A-Za-z]+)", p.get("text", ""))
        if m:
            lang_code = map_language_code(m.group(1))
            if lang_code:
                set_field("language", lang_code, p["leaf_number"], p["page_type"])
                break

    # 6. Title (from Title page prominent lines)
    creator_val = fields.get("creator", {}).get("value", "").lower()
    pub_val = fields.get("publisher", {}).get("value", "").lower()
    for p in title_pages:
        lines = _clean_lines(p.get("text", ""))
        explicit = next((re.sub(r"(?i)^title\s*[:\-]\s*", "", ln) for ln in lines if re.match(r"(?i)^title\s*[:\-]", ln)), "")
        if explicit:
            set_field("title", explicit[:180], p["leaf_number"], p["page_type"])
            break
        kept: list[str] = []
        for line in lines:
            low = line.lower()
            if _IGNORE_TITLE_LINE.match(line):
                continue
            if re.fullmatch(r"(?i)(by|edited\s+by|written\s+by|translated\s+by)\b.*", line):
                if kept:
                    break
                continue
            if creator_val and (low == creator_val or creator_val in low):
                if kept:
                    break
                continue
            if pub_val and (low == pub_val or pub_val in low or _PUBLISHER_HINTS.search(line)):
                continue
            if len(line) < 3 or sum(ch.isalnum() for ch in line) < 2:
                continue
            kept.append(line)
            if len(kept) >= 2:
                break
        if kept:
            set_field("title", ": ".join(kept) if len(kept) == 2 and len(kept[0]) <= 60 else " ".join(kept),
                      p["leaf_number"], p["page_type"])
            break

    return {
        "fields": fields,
        "isbns": all_isbns,
        "ocr_pages": [
            {
                "leaf_number": p["leaf_number"],
                "page_type": p["page_type"],
                "text": (p.get("text") or "").strip(),
                "chars": len((p.get("text") or "").strip()),
            }
            for p in pages
        ],
    }


def _default_fetch_json(url: str, timeout: float = 5.0) -> dict:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "OpenScribe/0.2 (+https://servantsofknowledge.in)", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _extract_year(raw: str) -> str:
    m = re.search(r"(1[4-9]\d{2}|20\d{2})", str(raw or ""))
    return m.group(1) if m else str(raw or "").strip()[:32]


def lookup_isbn_external(isbn: str, fetcher=None) -> dict:
    """Query Open Library and Google Books for bibliographic metadata matching an ISBN."""
    clean = normalize_isbn(isbn)
    if not clean:
        return {"isbn": str(isbn or "").strip(), "valid": False, "sources": {}, "fields": {}}

    fetch = fetcher or _default_fetch_json
    sources: dict[str, dict] = {}
    records: list[tuple[str, dict[str, str]]] = []

    # 1. Open Library Books API
    ol_url = f"https://openlibrary.org/api/books?bibkeys=ISBN:{clean}&format=json&jscmd=data"
    try:
        data = fetch(ol_url, 5.0) or {}
        entry = data.get(f"ISBN:{clean}") if isinstance(data, dict) else None
        if isinstance(entry, dict) and entry.get("title"):
            title = str(entry.get("title") or "").strip()
            sub = str(entry.get("subtitle") or "").strip()
            full_title = f"{title}: {sub}" if sub and sub.lower() not in title.lower() else title
            authors = [str(a.get("name") or "").strip() for a in (entry.get("authors") or []) if isinstance(a, dict) and a.get("name")]
            pubs = [str(p.get("name") or "").strip() for p in (entry.get("publishers") or []) if isinstance(p, dict) and p.get("name")]
            rec = {
                "title": full_title,
                "creator": ", ".join(authors),
                "publisher": ", ".join(pubs[:2]),
                "date": _extract_year(entry.get("publish_date") or ""),
                "isbn": clean,
            }
            rec = {k: v for k, v in rec.items() if v}
            sources["openlibrary"] = {"status": "found", "label": "Open Library", "fields": rec}
            records.append((f"Open Library (ISBN {clean})", rec))
        else:
            sources["openlibrary"] = {"status": "not_found", "label": "Open Library", "fields": {}}
    except Exception as exc:
        sources["openlibrary"] = {"status": "error", "label": "Open Library", "error": str(exc)[:140], "fields": {}}

    # 2. Google Books Volumes API
    gb_url = f"https://www.googleapis.com/books/v1/volumes?q=isbn:{clean}"
    try:
        data = fetch(gb_url, 5.0) or {}
        items = data.get("items") if isinstance(data, dict) else None
        vol = (items[0].get("volumeInfo") or {}) if isinstance(items, list) and items and isinstance(items[0], dict) else {}
        if vol.get("title"):
            title = str(vol.get("title") or "").strip()
            sub = str(vol.get("subtitle") or "").strip()
            full_title = f"{title}: {sub}" if sub and sub.lower() not in title.lower() else title
            authors = [str(a).strip() for a in (vol.get("authors") or []) if str(a).strip()]
            rec = {
                "title": full_title,
                "creator": ", ".join(authors),
                "publisher": str(vol.get("publisher") or "").strip(),
                "date": _extract_year(vol.get("publishedDate") or ""),
                "language": map_language_code(vol.get("language") or ""),
                "isbn": clean,
            }
            rec = {k: v for k, v in rec.items() if v}
            sources["google_books"] = {"status": "found", "label": "Google Books", "fields": rec}
            records.append((f"Google Books (ISBN {clean})", rec))
        else:
            sources["google_books"] = {"status": "not_found", "label": "Google Books", "fields": {}}
    except Exception as exc:
        sources["google_books"] = {"status": "error", "label": "Google Books", "error": str(exc)[:140], "fields": {}}

    merged: dict[str, dict] = {}
    for src_label, rec in records:
        for key, val in rec.items():
            if not val:
                continue
            if key not in merged:
                merged[key] = {"value": val, "source": src_label, "alternatives": []}
            elif val != merged[key]["value"]:
                merged[key]["alternatives"].append({"value": val, "source": src_label})

    return {"isbn": clean, "valid": True, "sources": sources, "fields": merged}


def suggestion_signature(leaves: list[dict], isbn: str = "") -> str:
    """Stable digest of Title/Technical leaf state and ISBN to detect new changes since confirmation."""
    relevant = [
        (l["leaf_number"], l["page_type"], int(l.get("retakes") or 0), int(l.get("width") or 0), int(l.get("height") or 0))
        for l in leaves
        if l.get("page_type") in ("Title", "Technical")
    ]
    payload = json.dumps({"pages": relevant, "isbn": normalize_isbn(isbn) or str(isbn or "").strip()}, sort_keys=True)
    return hashlib.sha1(payload.encode()).hexdigest()[:16]


def infer_rights_hint(pages: list[dict], parsed_fields: dict, ext_fields: dict | None = None) -> dict:
    """Inspect Technical/Title OCR text and dates to suggest Public Domain, Permission, In Copyright, or Not Sure."""
    tech_text = "\n".join(p.get("text", "") for p in pages if p.get("page_type") == "Technical").strip()
    all_text = tech_text or "\n".join(p.get("text", "") for p in pages).strip()
    ext_fields = ext_fields or {}
    date_str = str((ext_fields.get("date") or parsed_fields.get("date") or {}).get("value") or "").strip()
    yr_m = re.search(r"(1[4-9]\d{2}|20\d{2})", date_str)
    year = int(yr_m.group(1)) if yr_m else None

    evidence: list[str] = []
    for line in (all_text or "").splitlines():
        clean_ln = re.sub(r"\s+", " ", line).strip()
        if clean_ln and re.search(r"(?i)(copyright|©|\(c\)|all rights|public domain|creative commons|cc[- ]by|cc0|permission|open access|published|isbn)", clean_ln):
            evidence.append(clean_ln[:140])
            if len(evidence) >= 4:
                break

    if re.search(r"(?i)\b(creative\s+commons|cc[- ]?by\b|open\s+access|permission\s+(?:is\s+)?granted|reproduced\s+(?:by|with)\s+permission)\b", all_text):
        return {
            "suggested_status": "permission",
            "reason": "Technical page contains Creative Commons / open-permission wording — verify permission scope.",
            "year": year,
            "evidence": evidence,
        }
    if re.search(r"(?i)\b(public\s+domain|not\s+in\s+copyright|no\s+copyright|out\s+of\s+copyright|cc0)\b", all_text):
        return {
            "suggested_status": "public_domain",
            "reason": "Technical page explicitly indicates Public Domain / no copyright restriction.",
            "year": year,
            "evidence": evidence,
        }
    if year is not None and year <= 1928:
        return {
            "suggested_status": "public_domain",
            "reason": f"Publication date {year} is historical (>95 years old) — verify Public Domain rules for jurisdiction.",
            "year": year,
            "evidence": evidence,
        }
    if re.search(r"(?i)(©|\(c\)|copyright\b|all\s+rights\s+reserved|no\s+part\s+of\s+this\s+(?:book|publication)\s+may\s+be\s+reproduced)", all_text):
        yr_lbl = f" ({year})" if year else ""
        return {
            "suggested_status": "in_copyright",
            "reason": f"Technical page includes copyright notice{yr_lbl} — choose In Copyright (noindex & printdisabled) unless you hold publishing permission.",
            "year": year,
            "evidence": evidence,
        }
    if year is not None and year >= 1966:
        return {
            "suggested_status": "in_copyright",
            "reason": f"Recent publication date ({year}) without explicit release — treat as In Copyright or Not Sure (noindex & printdisabled).",
            "year": year,
            "evidence": evidence,
        }
    return {
        "suggested_status": "unsure",
        "reason": "No conclusive copyright or permission notice detected — if unsure, select Not Sure to mark noindex & printdisabled.",
        "year": year,
        "evidence": evidence,
    }


def build_metadata_suggestion(
    *,
    item: dict,
    leaves: list[dict],
    item_dir: Path,
    lang: str = "eng",
    lookup_isbn: bool = True,
    isbn_override: str = "",
    leaf_numbers: list[int] | None = None,
    run_ocr: bool = True,
    fetcher=None,
) -> dict:
    """Run Title/Technical OCR + optional external ISBN lookup and assemble staff confirmation proposals."""
    ppi = max(72, min(1200, int(item.get("ppi") or 300)))
    ocr_dir = item_dir / "ocr"

    if leaf_numbers is not None:
        wanted = set(leaf_numbers)
        target_leaves = [l for l in leaves if l["leaf_number"] in wanted]
    else:
        target_leaves = [l for l in leaves if l.get("page_type") in ("Title", "Technical")]

    ocr_pages: list[dict] = []
    engines: set[str] = set()
    for leaf in target_leaves:
        n = leaf["leaf_number"]
        src = item_dir / "capture" / f"{n:04d}.jpg"
        if run_ocr:
            res = ocr_leaf_text(src, leaf.get("rotate_degree", 0), ocr_dir, n, lang=lang, dpi=ppi)
        else:
            txt_p = ocr_dir / f"{n:04d}.txt"
            res = {
                "text": txt_p.read_text(encoding="utf-8", errors="replace").strip() if txt_p.exists() else "",
                "cached": txt_p.exists(),
                "engine": "cached" if txt_p.exists() else "skipped",
            }
        engines.add(res["engine"])
        ocr_pages.append({"leaf_number": n, "page_type": leaf["page_type"], "text": res["text"], "engine": res["engine"]})

    parsed = parse_title_and_technical_text(ocr_pages)
    override_clean = normalize_isbn(isbn_override) or str(isbn_override or "").strip()
    ocr_isbns = parsed["isbns"]
    existing_isbn = str(item.get("isbn") or "").strip()
    chosen_isbn = override_clean or (ocr_isbns[0] if ocr_isbns else existing_isbn)

    ext = lookup_isbn_external(chosen_isbn, fetcher=fetcher) if (lookup_isbn and chosen_isbn) else {
        "isbn": chosen_isbn,
        "valid": bool(normalize_isbn(chosen_isbn)),
        "sources": {},
        "fields": {},
    }

    proposals: dict[str, dict] = {}
    for key, label in FIELD_LABELS.items():
        current = str(item.get(key) or "").strip()
        ext_entry = ext["fields"].get(key)
        ocr_entry = parsed["fields"].get(key)

        alts: list[dict] = []
        if ext_entry and ocr_entry:
            chosen = ext_entry
            if ocr_entry["value"].lower() != ext_entry["value"].lower():
                alts.append({"value": ocr_entry["value"], "source": ocr_entry["source"]})
            alts.extend(ext_entry.get("alternatives") or [])
        elif ext_entry:
            chosen = ext_entry
            alts.extend(ext_entry.get("alternatives") or [])
        elif ocr_entry:
            chosen = ocr_entry
        else:
            continue

        proposed = str(chosen["value"]).strip()
        if not proposed:
            continue
        different = proposed != current
        # Recommend applying when current field is blank OR external ISBN / explicit extraction improves it
        recommended = different and (not current or key in ("isbn", "creator", "publisher", "date") or ext_entry is not None)
        proposals[key] = {
            "field": key,
            "label": label,
            "current": current,
            "proposed": proposed,
            "source": chosen["source"],
            "alternatives": alts,
            "different": different,
            "recommended": recommended,
        }

    has_changes = any(p["different"] for p in proposals.values())
    index_leaves = [l["leaf_number"] for l in leaves if l.get("page_type") == "Index"]
    technical_leaves = [l["leaf_number"] for l in leaves if l.get("page_type") == "Technical"]
    rights_hint = infer_rights_hint(ocr_pages, parsed["fields"], ext.get("fields"))
    return {
        "status": "pending" if has_changes else ("up_to_date" if proposals else "no_data"),
        "signature": suggestion_signature(leaves, chosen_isbn),
        "extracted_at": round(time.time(), 2),
        "ocr_engines": sorted(engines),
        "source_leaves": [{"leaf_number": l["leaf_number"], "page_type": l["page_type"]} for l in target_leaves],
        "technical_leaves": technical_leaves,
        "index_leaves": index_leaves,
        "isbns": ocr_isbns,
        "chosen_isbn": ext.get("isbn") or chosen_isbn,
        "external_sources": ext.get("sources") or {},
        "proposals": proposals,
        "rights_hint": rights_hint,
        "ocr_pages": parsed["ocr_pages"],
    }
