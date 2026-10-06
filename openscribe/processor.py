"""Image processing pipeline (vendored from servantsofknowledge/repub/imgfuncs).

Functions: crop, deskew, dewarp, threshold.
All functions accept numpy arrays (BGR from OpenCV) and return numpy arrays.
"""
from __future__ import annotations

import logging
import math
import statistics
import tempfile
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

try:
    from page_dewarp.options import Config
    from page_dewarp.image import WarpedImage
    PAGE_DEWARP_AVAILABLE = True
except ImportError:
    PAGE_DEWARP_AVAILABLE = False

logger = logging.getLogger("openscribe.processor")


# ---------- utils (from repub/imgfuncs/utils.py) ----------

def threshold_gray(img: np.ndarray, threshold: int = 100) -> np.ndarray:
    """Convert to grayscale and threshold."""
    if len(img.shape) == 3:
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    else:
        gray = img
    _, thresh = cv2.threshold(gray, threshold, 255, cv2.THRESH_BINARY)
    return thresh


def find_contour(img: np.ndarray, min_gray: int = 100) -> list[np.ndarray]:
    """Find contours in image."""
    thresh = threshold_gray(img, min_gray)
    contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    # Sort by area descending
    contours = sorted(contours, key=cv2.contourArea, reverse=True)
    return contours


def get_hvlines(contours: list[np.ndarray], xmax: int, ymax: int, shape: tuple, logger=None) -> tuple[list, list]:
    """Extract horizontal and vertical lines from contours."""
    if logger is None:
        logger = logging.getLogger("openscribe.processor")
    hlines = []
    vlines = []
    height, width = shape[:2]
    for cnt in contours:
        if len(cnt) < 2:
            continue
        [vx, vy, x, y] = cv2.fitLine(np.array(cnt), cv2.DIST_L2, 0, 0.01, 0.01)
        vx, vy, x, y = float(vx), float(vy), float(x), float(y)
        # Horizontal lines: vy close to 0
        if abs(vy) < abs(vx) and abs(vy) * width < xmax:
            hlines.append(cnt)
        # Vertical lines: vx close to 0
        elif abs(vx) < abs(vy) and abs(vx) * height < ymax:
            vlines.append(cnt)
    logger.debug(f"Found {len(hlines)} horizontal, {len(vlines)} vertical lines")
    return hlines, vlines


# ---------- deskew (from repub/imgfuncs/deskew.py) ----------

def get_angle(line: np.ndarray, logger=None) -> float:
    if logger is None:
        logger = logging.getLogger("openscribe.processor")
    [vx, vy, x, y] = cv2.fitLine(np.array(line), cv2.DIST_L2, 0, 0.01, 0.01)
    x_axis = np.array([1, 0])
    your_line = np.array([vx, vy])
    dot_product = np.dot(x_axis, your_line)
    angle_2_x = np.arccos(np.clip(dot_product, -1, 1))
    ang = float(angle_2_x)
    if vy < 0:
        ang = -1 * ang
    return math.degrees(ang)


def get_hlines_angle(lines: list, logger=None) -> Optional[float]:
    if logger is None:
        logger = logging.getLogger("openscribe.processor")
    if not lines:
        return None
    angles = []
    for line in lines:
        deg = get_angle(line, logger)
        angles.append(deg)
    return sum(angles) / len(angles) if angles else None


def get_vlines_angle(lines: list, logger=None) -> Optional[float]:
    if logger is None:
        logger = logging.getLogger("openscribe.processor")
    if not lines:
        return None
    angles = []
    for line in lines:
        deg = get_angle(line, logger)
        if deg < 0:
            deg = 90 + deg
        else:
            deg = -90 + deg
        angles.append(deg)
    return sum(angles) / len(angles) if angles else None


def merge_angles(hangle: Optional[float], vangle: Optional[float], rotate_type: str) -> Optional[float]:
    if rotate_type == "horizontal" and hangle and abs(hangle) > 0:
        return hangle
    if rotate_type == "vertical" and vangle and abs(vangle) > 0:
        return vangle
    if rotate_type == "overall":
        avg = 0.0
        num = 0
        if vangle and abs(vangle) > 0:
            avg += vangle
            num += 1
        if hangle and abs(hangle) > 0:
            avg += hangle
            num += 1
        if num > 0:
            return avg / num
    return None


def rotate_image(img: np.ndarray, angle_deg: float) -> np.ndarray:
    height, width = img.shape[:2]
    M = cv2.getRotationMatrix2D((width / 2, height / 2), angle_deg, 1)
    return cv2.warpAffine(img, M, (width, height), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def deskew(img: np.ndarray,
           xmax: int = 30,
           ymax: int = 60,
           max_contours: int = 5,
           rotate_type: str = "vertical",
           min_gray: int = 100,
           logger=None) -> tuple[np.ndarray, Optional[float]]:
    """Detect and correct skew. Returns (corrected_image, angle_applied)."""
    if logger is None:
        logger = logging.getLogger("openscribe.processor")
    contours = find_contour(img, min_gray)
    contours = contours[:max_contours]
    hlines, vlines = get_hvlines(contours, xmax, ymax, img.shape, logger)
    hangle = get_hlines_angle(hlines, logger)
    vangle = get_vlines_angle(vlines, logger)
    logger.debug(f"Hangle: {hangle}, Vangle: {vangle}")
    angle = merge_angles(hangle, vangle, rotate_type)
    if angle and abs(angle) > 0.1:
        logger.info(f"Deskewing by {angle:.2f} degrees")
        img = rotate_image(img, angle)
    return img, angle


# ---------- crop (from repub/imgfuncs/cropping.py) ----------

def _minmax_x(line: np.ndarray) -> tuple[float, float]:
    xs = line[:, 0, 0] if len(line.shape) == 3 else line[:, 0]
    return float(xs.min()), float(xs.max())


def _minmax_y(line: np.ndarray) -> tuple[float, float]:
    ys = line[:, 0, 1] if len(line.shape) == 3 else line[:, 1]
    return float(ys.min()), float(ys.max())


def get_min_max_x(vline0: np.ndarray, vline1: np.ndarray, width: int, logger=None) -> tuple[int, int]:
    if logger is None:
        logger = logging.getLogger("openscribe.processor")
    minx1, maxx1 = _minmax_x(vline0)
    minx2, maxx2 = _minmax_x(vline1)
    if minx1 < minx2:
        if minx1 > width - minx2:
            minx, maxx = int(maxx1), int(maxx2)
        else:
            minx, maxx = int(minx1), int(minx2)
    else:
        if minx2 > width - minx1:
            minx, maxx = int(maxx2), int(maxx1)
        else:
            minx, maxx = int(minx2), int(minx1)
    return minx, maxx


def get_min_max_y(hline0: np.ndarray, hline1: np.ndarray) -> tuple[int, int]:
    miny1, maxy1 = _minmax_y(hline0)
    miny2, maxy2 = _minmax_y(hline1)
    if miny1 < miny2:
        miny, maxy = int(maxy1), int(miny2)
    else:
        miny, maxy = int(maxy2), int(miny1)
    return miny, maxy


def get_crop_box(img: np.ndarray,
                 xmax: int = 30,
                 ymax: int = 60,
                 max_contours: int = 5,
                 min_gray: int = 100,
                 logger=None) -> list[Optional[int]]:
    """Find crop box [minx, miny, maxx, maxy, page_type] from image."""
    if logger is None:
        logger = logging.getLogger("openscribe.processor")
    contours = find_contour(img, min_gray)
    contours = contours[:max_contours]
    hlines, vlines = get_hvlines(contours, xmax, ymax, img.shape, logger)
    minx = maxx = miny = maxy = None
    if len(vlines) >= 2:
        minx, maxx = get_min_max_x(vlines[0], vlines[1], img.shape[1], logger)
    if len(hlines) >= 2:
        miny, maxy = get_min_max_y(hlines[0], hlines[1])
    # page_type placeholder (0=unknown)
    return [minx, miny, maxx, maxy, 0]


def fix_wrong_boxes(boxes: dict[int, list], max_diff: int = 50, max_first: int = 100, logger=None) -> dict:
    """Smooth crop boxes across pages using median of even/odd pages."""
    if logger is None:
        logger = logging.getLogger("openscribe.processor")
    pagenums = sorted(boxes.keys())
    even = [[], [], [], [], []]
    odd = [[], [], [], [], []]
    for pagenum in pagenums:
        stats = even if pagenum % 2 == 0 else odd
        box = boxes[pagenum]
        for i in range(5):
            if box[i] is not None:
                stats[i].append(box[i])
    for stats in [even, odd]:
        for i in range(5):
            if stats[i]:
                stats[i] = int(statistics.median(stats[i]))
    preveven = prevodd = None
    xwidth = even[2] - even[0] if even[0] is not None and even[2] is not None else 0
    ywidth = even[3] - even[1] if even[1] is not None and even[3] is not None else 0
    for pagenum in pagenums:
        box = boxes[pagenum]
        stats = even if pagenum % 2 == 0 else odd
        prevbox = preveven if pagenum % 2 == 0 else prevodd
        if prevbox is not None:
            change = False
            for i in range(4):
                if box[i] is None:
                    box[i] = prevbox[i]
                    change = True
            if box[0] is not None and abs(box[0] - stats[0]) > max_diff and abs(box[2] - box[0] - xwidth) > 100:
                box[0] = prevbox[0]
                change = True
            if box[2] is not None and abs(box[2] - stats[2]) > max_diff and abs(box[2] - box[0] - xwidth) > 100:
                box[2] = prevbox[2]
                change = True
            if box[1] is not None and abs(box[1] - stats[1]) > max_diff and abs(box[3] - box[1] - ywidth) > 100:
                box[1] = prevbox[1]
                change = True
            if box[3] is not None and abs(box[3] - stats[3]) > max_diff and abs(box[3] - box[1] - ywidth) > 100:
                box[3] = prevbox[3]
                change = True
            if change:
                box[4] = stats[4]
        else:
            change = False
            for i in range(4):
                if box[i] is None or abs(box[i] - stats[i]) > max_first:
                    box[i] = stats[i]
                    change = True
            if change:
                box[4] = stats[4]
        if pagenum % 2 == 0:
            preveven = box
        else:
            prevodd = box
    return boxes


def crop_image(img: np.ndarray, box: list) -> np.ndarray:
    """Crop image to box [minx, miny, maxx, maxy]."""
    minx, miny, maxx, maxy = box[:4]
    if None in (minx, miny, maxx, maxy):
        return img
    minx = max(0, minx)
    miny = max(0, miny)
    maxx = min(img.shape[1], maxx)
    maxy = min(img.shape[0], maxy)
    if maxx <= minx or maxy <= miny:
        return img
    return img[miny:maxy, minx:maxx]


# ---------- dewarp (from repub/imgfuncs/dewarp.py) ----------

def dewarp_image(img: np.ndarray,
                 no_binary: bool = True,
                 shrink: int = 1,
                 x_margin: int = 0,
                 y_margin: int = 0,
                 debug_level: int = 0,
                 logger=None) -> Optional[np.ndarray]:
    """Dewarp a document image using page_dewarp library."""
    if not PAGE_DEWARP_AVAILABLE:
        logger.warning("page_dewarp not available, skipping dewarp")
        return None
    if logger is None:
        logger = logging.getLogger("openscribe.processor")
    config = Config(
        NO_BINARY=1 if no_binary else 0,
        REMAP_DECIMATE=shrink,
        PAGE_MARGIN_X=x_margin,
        PAGE_MARGIN_Y=y_margin,
        DEBUG_LEVEL=debug_level,
        DEBUG_OUTPUT="file"
    )
    temp_file = None
    try:
        temp_file = tempfile.NamedTemporaryFile(suffix='.png', delete=False)
        cv2.imwrite(temp_file.name, img)
        temp_file.close()
        warped_img = WarpedImage(temp_file.name, config=config)
        if not warped_img.written:
            return None
        output_img = cv2.imread(warped_img.outfile)
        Path(warped_img.outfile).unlink(missing_ok=True)
        return output_img
    except Exception as e:
        logger.exception(f"Unable to dewarp: {e}")
        return None
    finally:
        if temp_file and Path(temp_file.name).exists():
            Path(temp_file.name).unlink(missing_ok=True)


# ---------- main pipeline ----------

def process_image(img: np.ndarray,
                  rotate_deg: int = 0,
                  do_crop: bool = True,
                  do_deskew: bool = True,
                  do_dewarp: bool = False,
                  deskew_rotate_type: str = "vertical",
                  logger=None) -> np.ndarray:
    """Full processing pipeline: rotate -> crop -> deskew -> dewarp."""
    if logger is None:
        logger = logging.getLogger("openscribe.processor")

    # 1. Rotate if needed (e.g., camera mounted sideways)
    if rotate_deg != 0:
        img = rotate_image(img, rotate_deg)
        logger.debug(f"Rotated by {rotate_deg} degrees")

    # 2. Crop to page boundaries
    if do_crop:
        box = get_crop_box(img)
        img = crop_image(img, box)
        logger.debug(f"Cropped to {box[:4]}")

    # 3. Deskew
    if do_deskew:
        img, angle = deskew(img, rotate_type=deskew_rotate_type)
        if angle:
            logger.info(f"Deskewed by {angle:.2f} degrees")

    # 4. Dewarp (optional, slower)
    if do_dewarp:
        result = dewarp_image(img)
        if result is not None:
            img = result
            logger.info("Dewarped")
        else:
            logger.warning("Dewarp failed, keeping previous result")

    return img