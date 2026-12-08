# PDF accessibility remediation pilot: one container with the web app, the worker, Tesseract OCR,
# and Chromium for the automated accessibility checks.
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    DATA_DIR=/data CHROME=/usr/bin/chromium OMP_THREAD_LIMIT=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-eng \
        chromium fonts-dejavu fonts-liberation fonts-noto-core \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libharfbuzz-subset0 \
        nodejs npm \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 app && mkdir -p /data && chown app /data
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY tools/package.json tools/
RUN cd tools && npm install --omit=dev --no-audit --no-fund

COPY pdfa11y pdfa11y
COPY webapp webapp
COPY tools/axe_check.js tools/
COPY samples samples

USER app
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz')"
CMD ["uvicorn", "webapp.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
