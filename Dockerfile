# RD gate platform API image.
# The console and the Core CLI are not shipped here; this image only carries
# the Platform service and its dependencies.
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first so source edits do not invalidate the layer.
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY services ./services

RUN pip install --no-cache-dir . \
    && pip install --no-cache-dir "fastapi>=0.115" "uvicorn>=0.32" \
       "psycopg[binary,pool]>=3.2"

# Bind to loopback inside the container; compose publishes the port.
ENV RD_GATE_DATABASE_URL=postgresql://rd_gate@db:5432/rd_gate

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz').status==200 else 1)"

CMD ["uvicorn", "services.rd_gate.api.app:app", "--host", "127.0.0.1", "--port", "8000"]
