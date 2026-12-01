# PrismQuant Self-Hosted Container Image
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PRISMQUANT_RUNTIME_DIR=/app/.runtime

WORKDIR /app

# Create non-privileged runtime user
RUN groupadd --gid 10001 prism \
    && useradd --uid 10001 --gid prism --create-home --shell /bin/bash prism

# Copy packaging metadata and source packages
COPY pyproject.toml README.md README_EN.md LICENSE ./
COPY prismquant ./prismquant
COPY quant_system ./quant_system
COPY research ./research

# Install PrismQuant and dependencies without cache
RUN pip install --no-cache-dir . \
    && mkdir -p /app/.runtime \
    && chown -R prism:prism /app

USER prism

EXPOSE 8770

# Healthcheck against the local dashboard status endpoint (zero external curl dependency)
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8770/api/status', timeout=3); assert r.status == 200" || exit 1

CMD ["pquant", "dashboard", "--host", "0.0.0.0"]
