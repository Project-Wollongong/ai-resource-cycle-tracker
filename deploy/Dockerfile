# Backend image. Build from the repo root:
#   docker build -f deploy/Dockerfile -t tracker-backend .
# Data (SQLite + evidence PDFs) and backups live on mounted volumes, never in the image.
FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# sqlite3 for manual inspection/restore; rclone for the optional off-site backup copy.
RUN apt-get update \
    && apt-get install -y --no-install-recommends sqlite3 rclone ca-certificates tzdata \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt

COPY backend backend
COPY scripts scripts

RUN useradd --create-home --uid 1000 tracker \
    && mkdir -p data backups \
    && chown -R tracker:tracker /app
USER tracker

WORKDIR /app/backend
EXPOSE 8000

HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=8)"

# One worker on purpose: the scheduler runs inside the process and SQLite has a single writer.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
