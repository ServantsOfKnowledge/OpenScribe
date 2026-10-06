# OpenScribe Docker Image
# Build: docker build -t openscribe .
# Run: docker run -p 8000:8000 -v $(pwd)/data:/app/data -v $(pwd)/openscribe.json:/app/openscribe.json openscribe

FROM python:3.12-slim

# System dependencies for OpenCV, page_dewarp, gphoto2
RUN apt-get update && apt-get install -y --no-install-recommends \
    libglib2.0-0 \
    libsm6 \
    libxext6 \
    libxrender-dev \
    libgl1-mesa-glx \
    libgphoto2-6 \
    libgphoto2-port12 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Install processor dependencies (OpenCV, page_dewarp)
RUN pip install --no-cache-dir opencv-python page-dewarp

# Copy application code
COPY openscribe/ ./openscribe/
COPY openscribe.example.json ./

# Create data directory
RUN mkdir -p /app/data /app/data/items /app/data/outbox

# Expose port
EXPOSE 8000

# Environment variables
ENV OPENSCRIBE_CONFIG=/app/openscribe.json
ENV OPENSCRIBE_DATA=/app/data
ENV PYTHONUNBUFFERED=1

# Default command
CMD ["python", "-m", "openscribe"]