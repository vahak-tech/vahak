FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VAHAK_DATA_DIR=/data

RUN groupadd --system vahak \
    && useradd --system --gid vahak --create-home --home-dir /home/vahak vahak \
    && mkdir -p /data \
    && chown -R vahak:vahak /data

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

# Prebuilt dashboard static assets under src/vahak/dashboard/static/ are packaged in the wheel.
RUN pip install --no-cache-dir ".[postgres,turso]" \
    && chown -R vahak:vahak /app

USER vahak
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"

ENTRYPOINT ["sh", "-ec", "vahak migrate && exec vahak serve --host 0.0.0.0 --port 8000 \"$@\"", "--"]
