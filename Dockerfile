# OpenScribe capture station
# Build: docker build -t openscribe .
# Run:   docker run -p 8000:8000 -v $(pwd)/data:/app/data openscribe
# Station settings are saved to /app/data/station.json, so keep /app/data on a volume.

FROM python:3.12-slim

# gphoto2 (the command line tool, not only the library) drives the cameras.
RUN apt-get update && apt-get install -y --no-install-recommends gphoto2 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY openscribe/ ./openscribe/
COPY openscribe.example.json ./

RUN mkdir -p /app/data

EXPOSE 8000
ENV OPENSCRIBE_DATA=/app/data \
    OPENSCRIBE_HOST=0.0.0.0 \
    PYTHONUNBUFFERED=1

CMD ["python", "-m", "openscribe"]
