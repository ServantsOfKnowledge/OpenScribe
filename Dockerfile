# OpenScribe capture station
# Build & run (Linux USB DSLRs):
#   docker compose -f docker-compose.yml -f docker-compose.usb.yml up -d --build
# Build & run (mobile phone / HTTP / simulated cameras):
#   docker compose up -d --build

FROM python:3.12-slim AS buildmeta
ARG BUILD_SHA=""
ARG BUILD_DATE=""
WORKDIR /ctx
COPY . .
RUN python3 - <<'PY'
import json, os, re
from pathlib import Path

ctx = Path("/ctx")
commit = os.environ.get("BUILD_SHA", "").strip()
full_commit = ""
branch = "main"
tag = ""
committed_at = os.environ.get("BUILD_DATE", "").strip()

head = ctx / ".git" / "HEAD"
if head.exists():
    raw = head.read_text(encoding="utf-8", errors="replace").strip()
    if raw.startswith("ref:"):
        ref = raw[4:].strip()
        if ref.startswith("refs/heads/"):
            branch = ref[len("refs/heads/"):]
        rp = ctx / ".git" / ref
        if rp.exists():
            full_commit = rp.read_text(encoding="utf-8", errors="replace").strip()
        else:
            packed = ctx / ".git" / "packed-refs"
            if packed.exists():
                for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
                    if not line or line.startswith(("#", "^")):
                        continue
                    parts = line.split(" ", 1)
                    if len(parts) == 2 and parts[1].strip() == ref:
                        full_commit = parts[0].strip()
                        break
    elif re.fullmatch(r"[0-9a-fA-F]{7,64}", raw):
        full_commit = raw
    if full_commit:
        commit = full_commit[:7]
        # Match any annotated/lightweight local tag pointing at this commit
        tags_dir = ctx / ".git" / "refs" / "tags"
        if tags_dir.exists():
            for tp in sorted(tags_dir.rglob("*")):
                if tp.is_file() and tp.read_text(encoding="utf-8", errors="replace").strip() == full_commit:
                    tag = tp.relative_to(tags_dir).as_posix()
                    break

info = {
    "commit": commit or full_commit[:7],
    "full_commit": full_commit or commit,
    "branch": branch,
    "tag": tag,
    "committed_at": committed_at,
    "source": "docker-build",
}
Path("/BUILD_INFO.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
PY

FROM python:3.12-slim

# gphoto2 drives USB DSLRs; tesseract-ocr enables metadata extraction & PDF/OCR;
# libopenjp2-7 ensures OpenJPEG / JPEG 2000 encoding;
# libgl1/libglib2.0-0 support OpenCV headless; openssl signs local LAN HTTPS for mobile cameras.
RUN apt-get update && apt-get install -y --no-install-recommends \
        gphoto2 \
        tesseract-ocr \
        tesseract-ocr-eng \
        libopenjp2-7 \
        libopenjp2-tools \
        libgl1 \
        libglib2.0-0 \
        openssl \
        usbutils \
        v4l-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY openscribe/ ./openscribe/
COPY openscribe.example.json ./
COPY --from=buildmeta /BUILD_INFO.json ./BUILD_INFO.json

RUN mkdir -p /app/data /app/scribe_books

ARG BUILD_SHA=""
ARG BUILD_DATE=""

EXPOSE 8001 8443
ENV OPENSCRIBE_DATA=/app/data \
    OPENSCRIBE_LOCAL_BOOKS=/app/scribe_books \
    OPENSCRIBE_HOST=0.0.0.0 \
    OPENSCRIBE_PORT=8001 \
    OPENSCRIBE_HTTPS_PORT=8443 \
    OPENSCRIBE_BUILD_SHA=${BUILD_SHA} \
    OPENSCRIBE_BUILD_DATE=${BUILD_DATE} \
    PYTHONUNBUFFERED=1

CMD ["python", "-m", "openscribe"]
