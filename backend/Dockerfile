FROM python:3.12-slim

ARG INSTALL_DECISION_EXTRA=true
ARG TORCH_CPU_INDEX=https://download.pytorch.org/whl/cpu

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1 \
    HF_HOME=/home/nira/.cache/huggingface

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir uv

WORKDIR /app

COPY pyproject.toml uv.lock ./
# Reproducible install strictly from uv.lock:
# - decision=true installs locked pure-Python/Laya dependencies with --no-deps,
#   then installs CPU-only PyTorch wheel at the locked version (avoids multi-GB CUDA wheels).
# - decision=false (e.g. db-migrate) installs locked core dependencies with hash verification.
RUN if [ "$INSTALL_DECISION_EXTRA" = "true" ]; then \
        uv export --frozen --no-dev --extra decision --no-hashes --no-emit-project -o /tmp/requirements.lock.txt \
        && TORCH_SPEC="$(grep -E '^torch==' /tmp/requirements.lock.txt | cut -d';' -f1 | tr -d ' ')" \
        && grep -vE '^(torch|nvidia-|cuda-|triton)==' /tmp/requirements.lock.txt > /tmp/requirements.cpu.txt \
        && uv pip install --no-cache --no-deps -r /tmp/requirements.cpu.txt \
        && uv pip install --no-cache --no-deps --index-url "${TORCH_CPU_INDEX}" "${TORCH_SPEC:-torch}" \
        && rm -f /tmp/requirements.lock.txt /tmp/requirements.cpu.txt; \
    else \
        uv export --frozen --no-dev --no-emit-project -o /tmp/requirements.lock.txt \
        && uv pip install --no-cache --require-hashes -r /tmp/requirements.lock.txt \
        && rm -f /tmp/requirements.lock.txt; \
    fi

COPY alembic.ini ./
COPY alembic ./alembic
COPY config ./config
COPY app ./app

RUN useradd -m -u 10001 nira \
    && mkdir -p /home/nira/.cache/huggingface /app/catalog \
    && chown -R nira:nira /app /home/nira

USER nira

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/v1/system/live || exit 1

# Trust loopback reverse proxy headers by default; override --forwarded-allow-ips when behind edge-tls proxy container.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=127.0.0.1"]
