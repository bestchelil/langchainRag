FROM python:3.11-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ARG UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_DEFAULT_INDEX=${UV_DEFAULT_INDEX} \
    UV_HTTP_TIMEOUT=180 \
    UV_CONCURRENT_DOWNLOADS=4 \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

RUN env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY \
    pip install --no-cache-dir --timeout 120 -i ${PIP_INDEX_URL} uv

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY \
    sh -c "uv venv /opt/venv && \
           uv export --frozen --no-dev --no-hashes --no-emit-project --no-annotate -o /tmp/requirements.txt && \
           uv pip install --python /opt/venv/bin/python --default-index ${UV_DEFAULT_INDEX} -r /tmp/requirements.txt && \
           rm -f /tmp/requirements.txt"

COPY alembic.ini main.py ./
COPY migrations ./migrations
COPY backend ./backend

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
