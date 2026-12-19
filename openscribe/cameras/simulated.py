"""Simulated cameras: draw a page (or color card) on dark felt and return it as JPEG."""
from __future__ import annotations

import io
import itertools
import random
import time

from PIL import Image, ImageDraw, ImageFont

from .base import Camera, Shot

_CARD = [  # 24 patches of a color checker, row by row
    (115, 82, 68), (194, 150, 130), (98, 122, 157), (87, 108, 67), (133, 128, 177), (103, 189, 170),
    (214, 126, 44), (80, 91, 166), (193, 90, 99), (94, 60, 108), (157, 188, 64), (224, 163, 46),
    (56, 61, 150), (70, 148, 73), (175, 54, 60), (231, 199, 31), (187, 86, 149), (8, 133, 161),
    (243, 243, 242), (200, 200, 200), (160, 160, 160), (122, 122, 121), (85, 85, 85), (52, 52, 52),
]
_counter = itertools.count(1)


class SimulatedCamera(Camera):
    def __init__(self, role: str, size: tuple[int, int] = (1500, 1000), delay: float = 0.02):
        super().__init__(role)
        self.size = size
        self.delay = delay

    def status(self) -> dict:
        return {"role": self.role, "model": "Simulated camera", "port": "sim", "backend": "simulated", "ok": True, "simulated": True, "detail": "No physical camera connected (Simulated)"}

    def capture(self, scene: str | None = None) -> Shot:
        start = time.perf_counter()
        time.sleep(self.delay)
        number = next(_counter)
        img = self._draw(scene, number)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=88)
        return Shot(self.role, buf.getvalue(), time.perf_counter() - start, f"SIM{number:05d}.JPG")

    def _draw(self, scene: str | None, number: int) -> Image.Image:
        """A color card is shot as is. A page is drawn upright and rotated to match
        the camera's physical orientation (left: -90, right/insert: +90)."""
        w, h = self.size
        if scene == "color_card":
            return self._felt((w, h), scene, number)
        # Draw upright on portrait canvas, then rotate to camera orientation
        upright = self._felt((h, w), scene, number)
        if self.role == "left":
            return upright.transpose(Image.ROTATE_270)  # -90 degrees
        else:
            return upright.transpose(Image.ROTATE_90)   # +90 degrees (right, insert)

    def _felt(self, size: tuple[int, int], scene: str | None, number: int) -> Image.Image:
        w, h = size
        rng = random.Random(number)
        img = Image.new("RGB", size, (52, 40, 46))  # dark felt
        d = ImageDraw.Draw(img)
        for _ in range(w // 6):  # felt speckle
            x, y = rng.randrange(w), rng.randrange(h)
            d.point((x, y), fill=(90, 74, 80))
        font = ImageFont.load_default(size=max(14, min(w, h) // 22))
        if scene == "color_card":
            cw, ch = int(w * 0.36), int(h * 0.34)
            x0, y0 = (w - cw) // 2, int(h * 0.24)
            d.rectangle((x0 - 10, y0 - 10, x0 + cw + 10, y0 + ch + 10), fill=(20, 20, 20))
            pw, ph = cw // 6, ch // 4
            for i, color in enumerate(_CARD):
                r, c = divmod(i, 6)
                d.rectangle((x0 + c * pw + 3, y0 + r * ph + 3, x0 + (c + 1) * pw - 3, y0 + (r + 1) * ph - 3), fill=color)
            # Draw an archival metric scale bar (calibrated to ColorChecker 280 mm width) directly below the card
            bar_y = y0 + ch + 22
            bar_h = max(18, h // 32)
            cm_total = 28
            px_per_cm = cw / cm_total
            d.rectangle((x0 - 10, bar_y - 6, x0 + cw + 10, bar_y + bar_h + 26), fill=(246, 246, 244))
            sm_font = ImageFont.load_default(size=max(10, min(w, h) // 55))
            for cm in range(cm_total + 1):
                tx = int(round(x0 + cm * px_per_cm))
                if cm < cm_total:
                    nx = int(round(x0 + (cm + 1) * px_per_cm))
                    d.rectangle((tx, bar_y, nx, bar_y + bar_h // 2), fill=(22, 22, 22) if cm % 2 == 0 else (246, 246, 244), outline=(22, 22, 22))
                d.line((tx, bar_y, tx, bar_y + bar_h), fill=(22, 22, 22), width=2 if cm % 5 == 0 else 1)
                if cm % 5 == 0 or cm == cm_total:
                    d.text((tx + 2, bar_y + bar_h + 2), f"{cm}{' cm' if cm == cm_total else ''}", fill=(22, 22, 22), font=sm_font)
        else:
            margin = int(w * 0.10)
            tone = (233, 224, 196) if scene != "cover" else (200, 190, 160)
            d.rectangle((margin, int(h * 0.05), w - margin, h - int(h * 0.05)), fill=tone)
            if scene == "title":
                title_font = ImageFont.load_default(size=max(18, min(w, h) // 32))
                sub_font = ImageFont.load_default(size=max(14, min(w, h) // 42))
                d.text((margin + 36, int(h * 0.14)), "THE ART OF ARCHIVAL", fill=(20, 20, 20), font=title_font)
                d.text((margin + 36, int(h * 0.21)), "DIGITAL PRESERVATION", fill=(20, 20, 20), font=title_font)
                d.text((margin + 36, int(h * 0.34)), "by R. K. Narayan", fill=(25, 25, 25), font=sub_font)
                d.text((margin + 36, int(h * 0.78)), "Servants of Knowledge Press", fill=(25, 25, 25), font=sub_font)
                d.text((margin + 36, int(h * 0.84)), "Bengaluru 2021", fill=(40, 38, 35), font=sub_font)
            elif scene == "technical":
                body_font = ImageFont.load_default(size=max(14, min(w, h) // 44))
                lines = [
                    "First Published 2021",
                    "Copyright (c) 2021 R. K. Narayan",
                    "Published by Servants of Knowledge Press",
                    "Language: English",
                    "Volume 1",
                    "ISBN 978-0-14-032872-1",
                    "All rights reserved.",
                ]
                for idx, txt in enumerate(lines):
                    d.text((margin + 32, int(h * 0.16) + idx * int(h * 0.08)), txt, fill=(20, 20, 20), font=body_font)
            elif scene == "index":
                title_font = ImageFont.load_default(size=max(18, min(w, h) // 32))
                body_font = ImageFont.load_default(size=max(14, min(w, h) // 46))
                d.text((margin + 36, int(h * 0.12)), "INDEX", fill=(20, 20, 20), font=title_font)
                for idx, txt in enumerate(["Archival standards .......... 12", "Color checker ............. 28", "Copyright verso ........... 44", "Dublin Core XML ........... 61"]):
                    d.text((margin + 36, int(h * 0.24) + idx * int(h * 0.07)), txt, fill=(25, 25, 25), font=body_font)
            else:
                label = {"cover": "Simulated cover"}.get(scene, "Simulated page")
                d.text((margin + 20, int(h * 0.09)), f"{label}, shot {number}", fill=(40, 35, 30), font=font)
                for i in range(14):
                    y = int(h * 0.16) + i * int(h * 0.055)
                    d.line((margin + 20, y, w - margin - 20, y), fill=(120, 110, 95), width=2)
        return img
