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
RUN if [ "$INSTALL_DECISION_EXTRA" = "true" ]; then \
        uv pip install --no-cache \
            --extra-index-url "${TORCH_CPU_INDEX}" \
            --index-strategy unsafe-best-match \
            -r pyproject.toml --extra decision; \
    else \
        uv pip install --no-cache -r pyproject.toml; \
    fi

COPY alembic.ini ./
COPY alembic ./alembic
COPY config ./config
COPY app ./app

RUN useradd -m -u 10001 nira \
    && mkdir -p /home/nira/.cache/huggingface \
    && chown -R nira:nira /app /home/nira

USER nira

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/v1/system/live || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
