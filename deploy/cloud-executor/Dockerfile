# PrismQuant Headless Cloud Co-Region Executor (~<200MB slim image)
# Deploy in AWS Tokyo (ap-northeast-1) or Singapore (ap-southeast-1) for 1-5ms RTT to crypto perp venues.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PRISMQUANT_RUNTIME_DIR=/var/lib/prismquant \
    OMP_NUM_THREADS=2 \
    OPENBLAS_NUM_THREADS=2

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY quant_system ./quant_system
COPY prismquant ./prismquant

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir . \
    && useradd -r -u 10001 -m prismquant \
    && mkdir -p /var/lib/prismquant \
    && chown -R prismquant:prismquant /var/lib/prismquant /app

USER prismquant

# Headless paper/executor loop — NO public web port exposed; control plane syncs via WireGuard/SSH tunnel.
CMD ["python", "-m", "quant_system", "paper"]
