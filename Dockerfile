# Single-site deployment image. Data lives in the /data volume; back it up with
# `manufac backup`. Serve behind an HTTPS reverse proxy when used beyond one computer.
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-vie libgl1 libxrender1 \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 manufac
WORKDIR /app
COPY pyproject.toml README.md LICENSE.md NOTICE THIRD_PARTY_NOTICES.md ./
COPY src ./src
COPY schemas ./schemas
COPY registry ./registry
RUN pip install --no-cache-dir ".[app,geometry,ocr]"

USER manufac
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"
CMD ["manufac", "serve", "--data", "/data", "--host", "0.0.0.0", "--port", "8000"]
