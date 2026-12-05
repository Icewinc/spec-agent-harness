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

# Install the project with its platform extra so dependency versions live in
# pyproject.toml only, never duplicated here.
RUN pip install --no-cache-dir ".[platform]"

# The container must listen on all interfaces for the host to reach it through
# the compose port mapping. Loopback exposure is enforced by docker-compose.yml
# publishing 127.0.0.1:8000:8000, not by binding here.
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz').status==200 else 1)"

CMD ["uvicorn", "services.rd_gate.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
