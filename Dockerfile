FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PULSERELAY_DB_PATH=/data/pulserelay.db

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server ./server
COPY client ./client

# Run as a non-root user; /data holds the SQLite database.
RUN useradd --create-home --uid 1000 pulserelay && mkdir /data && chown pulserelay /data
USER pulserelay
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

# IMPORTANT: keep a single worker. Each worker process would run its own queue
# scheduler, and the delivery lock is per-process.
CMD ["uvicorn", "server.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
