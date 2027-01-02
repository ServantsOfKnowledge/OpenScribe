"""Printed page-number extraction (fast header/footer OCR) and sequence gap analysis.

Designed to run continuously in the background after spreads are captured so operators
are warned immediately (without interrupting capture flow) if in-between pages are missed.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageOps

from . import ocr_pdf

_BODY_PAGE_TYPES = {"Normal", "Index"}
_NON_PAGINATED_TYPES = {"Color Card", "Delete"}
_YEAR_MIN, _YEAR_MAX = 1800, 2099
_MAX_PAGE_NUM = 4000

_EXPLICIT_PAGE_RE = re.compile(r"\b(?:page|p\.?|folio)\s*[:#-]?\s*(\d{1,4})\b", re.IGNORECASE)
_BRACKET_NUM_RE = re.compile(r"^[\[\(\-–—•·\s]*([1-9]\d{0,3})[\]\)\-–—•·\s]*$")
_EDGE_NUM_RE = re.compile(r"(?:^([1-9]\d{0,3})(?:\s{1,}.*)?$|^.*?\s{1,}([1-9]\d{0,3})$)")
_NON_PAGE_PREFIX_RE = re.compile(r"\b(?:simulated|shot|vol(?:ume)?|part|edition|ed\.|fig(?:ure)?|table)\s+\d{1,4}$", re.IGNORECASE)


def parse_page_number_lines(lines: list[str]) -> list[tuple[int, int]]:
    """Return scored `(candidate_number, score)` pairs from header/footer lines."""
    if any("simulated" in str(raw or "").lower() for raw in lines):
        return []
    scored: list[tuple[int, int]] = []
    for raw in lines:
        line = " ".join(str(raw or "").strip().split())
        if not line or "simulated" in line.lower():
            continue
        m_br = _BRACKET_NUM_RE.match(line)
        if m_br:
            n = int(m_br.group(1))
            if 1 <= n <= _MAX_PAGE_NUM:
                scored.append((n, 95 if not (_YEAR_MIN <= n <= _YEAR_MAX) else 35))
            continue
        m_exp = _EXPLICIT_PAGE_RE.search(line)
        if m_exp:
            n = int(m_exp.group(1))
            if 1 <= n <= _MAX_PAGE_NUM:
                scored.append((n, 90))
            continue
        m_edge = _EDGE_NUM_RE.match(line)
        if m_edge:
            if m_edge.group(2) and _NON_PAGE_PREFIX_RE.search(line):
                continue
            grp = m_edge.group(1) or m_edge.group(2)
            if grp:
                n = int(grp)
                # Reject standalone years in running footers/titles unless very small or explicitly formatted
                if 1 <= n <= _MAX_PAGE_NUM and not (_YEAR_MIN <= n <= _YEAR_MAX):
                    scored.append((n, 70))
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored


def parse_printed_page_from_text(text: str) -> tuple[int | None, list[int]]:
    """Inspect top & bottom 3 non-empty lines of full OCR text for printed page number."""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    if not lines:
        return None, []
    margin_lines = lines[:3] + (lines[-3:] if len(lines) > 3 else [])
    scored = parse_page_number_lines(margin_lines)
    if not scored:
        return None, []
    seen = []
    for n, _ in scored:
        if n not in seen:
            seen.append(n)
    return scored[0][0], seen


def _ocr_margin_band(band: Image.Image, lang: str = "eng") -> str:
    tess = shutil.which("tesseract")
    if not tess:
        return ""
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        tmp = Path(tf.name)
    try:
        band.save(tmp, format="PNG")
        env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
        res = subprocess.run(
            [tess, str(tmp), "stdout", "-l", lang or "eng", "--psm", "6"],
            capture_output=True, text=True, timeout=15, env=env,
        )
        return res.stdout or ""
    except Exception:
        return ""
    finally:
        tmp.unlink(missing_ok=True)


def extract_printed_page_number(
    image_path: Path,
    rotate_degree: int = 0,
    ocr_txt_path: Path | None = None,
    *,
    lang: str = "eng",
    custom_reader=None,
) -> dict:
    """Fast margin OCR on top/bottom 18% bands (or cached OCR txt) to observe printed page number."""
    if custom_reader is not None:
        raw_txt = str(custom_reader(image_path, rotate_degree) or "")
        num, cands = parse_printed_page_from_text(raw_txt)
        return {"printed_page": num, "candidates": cands, "source": "custom_reader", "text": raw_txt[:300]}

    if ocr_txt_path and ocr_txt_path.exists():
        try:
            txt = ocr_txt_path.read_text(encoding="utf-8", errors="replace")
            num, cands = parse_printed_page_from_text(txt)
            if num is not None:
                return {"printed_page": num, "candidates": cands, "source": "cached_ocr", "text": txt[:300]}
        except OSError:
            pass

    if not image_path.exists() or not ocr_pdf.ocr_capabilities().get("tesseract_available"):
        return {"printed_page": None, "candidates": [], "source": "unavailable", "text": ""}

    try:
        with Image.open(image_path) as im:
            im.draft("L", (1600, 1600))
            if max(im.size) > 1600:
                im.thumbnail((1600, 1600), Image.Resampling.BILINEAR)
            rot = int(rotate_degree) % 360
            work = im.rotate(-rot, expand=True) if rot in (90, 180, 270) else im
            gray = work.convert("L")
            w, h = gray.size
            band_h = max(24, int(h * 0.18))
            top_band = gray.crop((0, 0, w, band_h))
            bot_band = gray.crop((0, max(0, h - band_h), w, h))
            # Stack top and bottom margin bands with a white separator so one Tesseract pass reads both
            gap = 16
            combo = Image.new("L", (w, band_h * 2 + gap), 255)
            combo.paste(top_band, (0, 0))
            combo.paste(bot_band, (0, band_h + gap))
            combined_txt = _ocr_margin_band(combo, lang=lang)
            combined_lines = [ln for ln in combined_txt.splitlines() if ln.strip()]
            scored = parse_page_number_lines(combined_lines)
            cands = []
            for n, _ in scored:
                if n not in cands:
                    cands.append(n)
            return {
                "printed_page": scored[0][0] if scored else None,
                "candidates": cands,
                "source": "ocr_margin",
                "text": "\n".join(combined_lines)[:300],
            }
    except Exception:
        return {"printed_page": None, "candidates": [], "source": "error", "text": ""}


def _is_sequence_leaf(leaf: dict) -> bool:
    pt = str(leaf.get("page_type") or "")
    if pt in _NON_PAGINATED_TYPES:
        return False
    if pt in _BODY_PAGE_TYPES:
        return True
    raw_pn = leaf.get("printed_page")
    try:
        return raw_pn is not None and str(raw_pn).strip() != "" and int(raw_pn) > 0
    except (TypeError, ValueError):
        return False


def _closing_cover_leaf_number(leaves: list[dict]) -> int | None:
    """Return closing back-Cover leaf_number when the final tail holds a closing Cover + Color Card."""
    if len(leaves) < 4:
        return None
    tail = leaves[-2:]
    if any(l.get("page_type") == "Color Card" for l in tail):
        for l in tail:
            if l.get("page_type") == "Cover" and int(l.get("leaf_number") or 0) >= 2:
                return int(l["leaf_number"])
    return None


def propagate_page_numbers(
    leaves: list[dict],
    anchor_leaf_number: int,
    start_page: int,
    *,
    overwrite: bool = True,
) -> list[tuple[int, int]]:
    """Compute sequential `(leaf_number, printed_page)` assignments forward from an anchor leaf."""
    if start_page < 1:
        return []
    ordered = sorted(leaves, key=lambda l: int(l.get("leaf_number") or 0))
    closing_cover = _closing_cover_leaf_number(ordered)
    updates: list[tuple[int, int]] = []
    started = False
    next_num = int(start_page)
    for leaf in ordered:
        ln = int(leaf["leaf_number"])
        pt = str(leaf.get("page_type") or "")
        if ln < anchor_leaf_number:
            continue
        if ln == anchor_leaf_number:
            if pt in _NON_PAGINATED_TYPES:
                return []
            started = True
            next_num = int(start_page) + 1
            continue
        if not started:
            continue
        if pt in _NON_PAGINATED_TYPES:
            continue
        if closing_cover is not None and ln == closing_cover:
            continue
        if pt in ("Cover", "Bookplate") and ln >= (len(ordered) - 2):
            continue
        if not overwrite and leaf.get("printed_page") is not None:
            try:
                cur_val = int(leaf.get("printed_page"))
                if cur_val > 0:
                    next_num = cur_val + 1
                    continue
            except (TypeError, ValueError):
                pass
        if next_num <= 9999:
            updates.append((ln, next_num))
            next_num += 1
    return updates


def _sequence_leaves(leaves: list[dict]) -> list[dict]:
    """Return paginated leaves in leaf order excluding Color Cards, Delete, and closing back covers."""
    ordered = sorted(leaves, key=lambda l: int(l.get("leaf_number") or 0))
    closing_cover = _closing_cover_leaf_number(ordered)
    seq: list[dict] = []
    for idx_o, leaf in enumerate(ordered):
        ln = int(leaf["leaf_number"])
        pt = str(leaf.get("page_type") or "")
        if pt in _NON_PAGINATED_TYPES:
            continue
        if closing_cover is not None and ln == closing_cover:
            continue
        if pt in ("Cover", "Bookplate") and idx_o >= len(ordered) - 2 and len(ordered) >= 4:
            continue
        seq.append(leaf)
    return seq


def infer_page_number_plan(
    leaves: list[dict],
    *,
    anchor_leaf: int | None = None,
    start_page: int | None = None,
    fallback_start_first: bool = False,
    min_consensus: int = 2,
    strong_only: bool = False,
) -> dict | None:
    """Infer or build a clean sequential page-number repair plan for an existing book."""
    seq = _sequence_leaves(leaves)
    if not seq:
        return None

    observed_pos: list[tuple[int, int, int]] = []
    votes: dict[int, list[int]] = {}
    for pos, leaf in enumerate(seq):
        raw_pn = leaf.get("printed_page")
        try:
            pn = int(raw_pn) if raw_pn is not None and str(raw_pn).strip() != "" else None
        except (TypeError, ValueError):
            pn = None
        if pn is not None and pn > 0:
            off = pn - pos
            observed_pos.append((pos, int(leaf["leaf_number"]), pn))
            votes.setdefault(off, []).append(int(leaf["leaf_number"]))

    target_pos: int | None = None
    target_start: int | None = None
    best_votes = 0
    reason = ""

    if anchor_leaf is not None and start_page is not None and int(start_page) >= 1:
        for pos, leaf in enumerate(seq):
            if int(leaf["leaf_number"]) == int(anchor_leaf):
                target_pos = pos
                target_start = int(start_page)
                reason = "manual_anchor"
                break
        if target_pos is None:
            return None
    else:
        if votes:
            # Prefer offsets that start cleanly near the beginning of the book (Cover / first body leaves)
            # over spurious deep-middle offsets unless the middle offset clearly dominates with >=3 matching leaves.
            ranked = sorted(
                votes.items(),
                key=lambda kv: (
                    0 if (len(kv[1]) >= 3 or kv[0] >= -3) else 1,
                    -len(kv[1]),
                    kv[0] < 0,
                    abs(kv[0]),
                ),
            )
            best_off, best_lns = ranked[0]
            best_votes = len(best_lns)
            second_votes = len(ranked[1][1]) if len(ranked) > 1 else 0
            strong = (best_votes >= 3 and best_votes >= second_votes * 2) or (best_votes >= 2 and second_votes == 0)
            passes = strong if strong_only else (best_votes >= min_consensus)
            if passes:
                for pos, leaf in enumerate(seq):
                    cand = pos + best_off
                    if cand >= 1:
                        target_pos = pos
                        target_start = cand
                        reason = "consensus"
                        break
        if target_pos is None and fallback_start_first:
            first_body = next((pos for pos, l in enumerate(seq) if str(l.get("page_type") or "") in _BODY_PAGE_TYPES), 0)
            target_pos = first_body
            target_start = 1
            reason = "fallback_first_page"

    if target_pos is None or target_start is None:
        return None

    updates: list[tuple[int, int | None]] = []
    next_pg = int(target_start)
    for pos, leaf in enumerate(seq):
        ln = int(leaf["leaf_number"])
        raw_cur = leaf.get("printed_page")
        try:
            cur_val = int(raw_cur) if raw_cur is not None and str(raw_cur).strip() != "" else None
        except (TypeError, ValueError):
            cur_val = None
        if pos < target_pos:
            if cur_val is not None:
                updates.append((ln, None))
            continue
        if next_pg <= 9999:
            if cur_val != next_pg:
                updates.append((ln, next_pg))
            next_pg += 1

    return {
        "anchor_leaf": int(seq[target_pos]["leaf_number"]),
        "start_page": int(target_start),
        "consensus_votes": best_votes,
        "observed_count": len(observed_pos),
        "reason": reason,
        "updates": updates,
    }


def analyze_page_sequence(leaves: list[dict], page_progression: str = "lr") -> dict:
    """Analyze observed printed page numbers across sequential leaves (and explicitly tagged Covers) for gaps or out-of-order pages."""
    body_leaves = [
        l for l in leaves
        if _is_sequence_leaf(l)
    ]
    observed_all: list[dict] = []
    for idx, leaf in enumerate(body_leaves):
        raw_pn = leaf.get("printed_page")
        try:
            pn = int(raw_pn) if raw_pn is not None and str(raw_pn).strip() != "" else None
        except (TypeError, ValueError):
            pn = None
        if pn is not None and pn > 0:
            observed_all.append({
                "body_idx": idx,
                "leaf_number": int(leaf["leaf_number"]),
                "side": leaf.get("side", ""),
                "page_type": leaf.get("page_type", "Normal"),
                "printed_page": pn,
            })

    # Suppress isolated single-leaf OCR spikes when bracketed closely by consistent neighbors
    # e.g. [14 (idx 4), 942 (idx 5), 16 (idx 6)] -> 16 - 14 == 6 - 4 == 2, so 942 was noisy OCR.
    filtered: list[dict] = []
    outliers: list[dict] = []
    for k, cur in enumerate(observed_all):
        if 0 < k < len(observed_all) - 1:
            prev, nxt = observed_all[k - 1], observed_all[k + 1]
            span = nxt["body_idx"] - prev["body_idx"]
            diff = nxt["printed_page"] - prev["printed_page"]
            if 1 <= diff <= span + 1 and (cur["printed_page"] < prev["printed_page"] or cur["printed_page"] > nxt["printed_page"]):
                outliers.append(cur)
                continue
        filtered.append(cur)

    gaps: list[dict] = []
    for k in range(len(filtered) - 1):
        a, b = filtered[k], filtered[k + 1]
        leaf_step = b["body_idx"] - a["body_idx"]
        page_diff = b["printed_page"] - a["printed_page"]
        if page_diff > leaf_step:
            missing_n = page_diff - leaf_step
            first_miss = a["printed_page"] + 1
            last_miss = b["printed_page"] - 1
            if leaf_step == 1 and first_miss <= last_miss:
                hint = f"{first_miss}" if first_miss == last_miss else f"{first_miss}–{last_miss}"
                msg = (
                    f"Missing ~{missing_n} in-between page{'s' if missing_n != 1 else ''} "
                    f"(p. {hint}) between Leaf {a['leaf_number']} (p. {a['printed_page']}) "
                    f"and Leaf {b['leaf_number']} (p. {b['printed_page']})"
                )
            else:
                msg = (
                    f"Missing ~{missing_n} page{'s' if missing_n != 1 else ''} between "
                    f"Leaf {a['leaf_number']} (p. {a['printed_page']}) and Leaf {b['leaf_number']} (p. {b['printed_page']})"
                )
            gaps.append({
                "kind": "missing_pages",
                "after_leaf": a["leaf_number"],
                "before_leaf": b["leaf_number"],
                "from_page": a["printed_page"],
                "to_page": b["printed_page"],
                "missing_count": missing_n,
                "missing_hint": f"{first_miss}–{last_miss}" if leaf_step == 1 and first_miss < last_miss else str(first_miss),
                "message": msg,
            })
        elif page_diff <= 0:
            kind = "duplicate_page" if page_diff == 0 else "out_of_order"
            msg = (
                f"Page number {b['printed_page']} on Leaf {b['leaf_number']} "
                f"{'repeats' if page_diff == 0 else 'precedes'} p. {a['printed_page']} on Leaf {a['leaf_number']}"
            )
            gaps.append({
                "kind": kind,
                "after_leaf": a["leaf_number"],
                "before_leaf": b["leaf_number"],
                "from_page": a["printed_page"],
                "to_page": b["printed_page"],
                "missing_count": 0,
                "missing_hint": "",
                "message": msg,
            })

    status = "gap" if gaps else ("ok" if filtered else "unobserved")
    return {
        "status": status,
        "page_progression": page_progression,
        "observed_count": len(filtered),
        "total_body_leaves": len(body_leaves),
        "observed": filtered,
        "outliers": outliers,
        "gaps": gaps,
        "last_observed": filtered[-1] if filtered else None,
    }
