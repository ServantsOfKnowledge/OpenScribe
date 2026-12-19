# OpenScribe capture station
# Build & run (Linux USB DSLRs):
#   docker compose -f docker-compose.yml -f docker-compose.usb.yml up -d --build
# Build & run (mobile phone / HTTP / simulated cameras):
#   docker compose up -d --build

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
